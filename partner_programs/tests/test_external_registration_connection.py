from unittest.mock import patch

from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from notifications.models import Notification
from partner_programs.models import (
    PartnerProgramUserProfile,
    ProgramRegistration,
    RegistrationConnectionRequest,
)
from partner_programs.registration_connection_admin import CONNECTION_ADMIN_URL
from partner_programs.services.program_registrations import (
    SCOPED_ADMIN_GROUP,
    registration_answer_rows,
)
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
    create_user,
)


class ExternalConnectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organizer = create_user(is_active=True, is_staff=True)
        cls.reviewer = create_user(is_active=True, is_staff=True)
        for user in (cls.organizer, cls.reviewer):
            user.user_permissions.add(
                Permission.objects.get(codename="change_partnerprogram")
            )
        cls.reviewer.user_permissions.add(
            Permission.objects.get(codename="change_registrationconnectionrequest")
        )
        group, _ = Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)
        cls.organizer.groups.add(group)
        cls.reviewer.groups.add(group)
        cls.existing_url = "https://event.example.org/old-form"
        cls.new_url = "https://event.example.org/registration"
        cls.program = create_partner_program(
            launch_managed=True,
            registration_link=cls.existing_url,
            data_schema={"city": {"name": "Город"}},
        )
        cls.program.managers.add(cls.organizer, cls.reviewer)
        cls.foreign = create_partner_program(launch_managed=True)
        cls.old_profile = create_program_member(cls.program, data={"city": "Казань"})

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.organizer)
        self.public = APIClient()
        self.admin = Client(enforce_csrf_checks=True)
        self.admin.force_login(self.reviewer)
        self.prefix = f"/programs/{self.program.pk}"
        self.settings_url = self.prefix + "/management/registration/"
        self.request_url = self.settings_url + "connection/"
        self.admin_url = reverse(CONNECTION_ADMIN_URL, args=[self.program.pk])
        self.details = {
            "url": "https://event.example.org/",
            "comment": "Своя форма",
            "contact": "Тестовый контакт",
        }

    def approve(self, request_id, url=None):
        self.admin.get(self.admin_url, secure=True)
        return self.admin.post(
            self.admin_url,
            {
                "action": "approve",
                "request_id": request_id,
                "url": url or self.new_url,
                "csrfmiddlewaretoken": self.admin.cookies["csrftoken"].value,
            },
            secure=True,
            HTTP_REFERER="https://testserver" + self.admin_url,
        )

    @patch("partner_programs.services.registration.send_email.delay")
    def test_request_review_and_existing_external_registration(self, send_email):
        self.assertIsNone(self.api.get(self.settings_url).data["connection"])
        state = self.api.post(self.request_url, self.details, format="json")
        self.assertEqual(state.status_code, 200, state.data)
        self.assertEqual(state.data["connection"]["status"], "requested")
        self.assertEqual(state.data["revision"], 0)
        self.assertEqual(state.data["external_url"], self.existing_url)
        request_id = state.data["connection"]["id"]
        self.assertFalse(
            ProgramRegistration.objects.filter(program=self.program).exists()
        )
        self.assertEqual(
            self.public.get(self.prefix + "/").data["registration_link"],
            self.existing_url,
        )

        page = self.admin.get(self.admin_url, secure=True)
        self.assertEqual(page["Referrer-Policy"], "same-origin")
        self.assertContains(page, self.details["url"])
        self.assertContains(page, self.details["comment"])
        self.assertEqual(
            self.admin.post(
                self.admin_url,
                {"action": "approve", "request_id": request_id, "url": self.new_url},
                secure=True,
            ).status_code,
            403,
        )
        self.assertRedirects(
            self.approve(request_id), self.admin_url, fetch_redirect_response=False
        )
        updated = self.api.get(self.settings_url).data
        self.assertEqual(updated["connection"]["status"], "connected")
        self.assertEqual(updated["external_url"], self.new_url)
        self.assertEqual(
            self.public.get(self.prefix + "/").data["registration_link"], self.new_url
        )

        registered = self.public.post(
            self.prefix + "/register_new/",
            {
                "email": "external-fixture@example.org",
                "password": "test-form-password",
                "school": "Тестовый ответ",
            },
            format="json",
        )
        self.assertEqual(registered.status_code, 201, registered.data)
        profile = PartnerProgramUserProfile.objects.get(
            partner_program=self.program, user__email="external-fixture@example.org"
        )
        self.assertEqual(profile.partner_program_data["school"], "Тестовый ответ")
        self.old_profile.refresh_from_db()
        self.assertEqual(self.old_profile.partner_program_data, {"city": "Казань"})
        self.assertEqual(
            registration_answer_rows(self.old_profile),
            [{"key": "city", "label": "Город", "text": "Казань"}],
        )
        send_email.assert_called_once()

    def test_active_native_registration_stays_published_after_approval(self):
        native = {"mode": "native", "fields": []}
        config = ProgramRegistration.objects.create(
            program=self.program,
            draft=native,
            published=native,
            revision=2,
            published_version=1,
        )
        new_request = self.api.post(self.request_url, self.details, format="json")
        self.assertEqual(new_request.status_code, 200, new_request.data)
        self.assertRedirects(
            self.approve(new_request.data["connection"]["id"]),
            self.admin_url,
            fetch_redirect_response=False,
        )
        config.refresh_from_db()
        self.assertEqual(config.published, native)
        self.assertEqual(config.revision, 2)
        self.assertTrue(
            self.public.get(self.prefix + "/")
            .data["registration_link"]
            .endswith(f"/program-registration/{self.program.pk}")
        )

    def test_duplicate_permissions_and_stale_review(self):
        first = self.api.post(self.request_url, self.details, format="json").data[
            "connection"
        ]["id"]
        repeat = self.api.post(self.request_url, self.details, format="json").data[
            "connection"
        ]["id"]
        self.assertEqual(first, repeat)
        self.assertEqual(RegistrationConnectionRequest.objects.count(), 1)
        self.assertEqual(
            self.api.post(
                f"/programs/{self.foreign.pk}/management/registration/connection/",
                self.details,
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.admin.get(
                reverse(CONNECTION_ADMIN_URL, args=[self.foreign.pk])
            ).status_code,
            403,
        )
        self.admin.force_login(self.organizer)
        self.assertEqual(self.approve(first).status_code, 403)
        self.admin.force_login(self.reviewer)

        self.program.registration_link = "https://other.example.org/current"
        self.program.save(update_fields=["registration_link"])
        self.assertEqual(self.approve(first).status_code, 409)
        invalid = self.api.post(
            self.request_url,
            {**self.details, "url": "ftp://example.org/form"},
            format="json",
        )
        self.assertEqual(invalid.status_code, 400)
        replacement = self.api.post(self.request_url, self.details, format="json")
        self.assertNotEqual(first, replacement.data["connection"]["id"])
        self.assertEqual(
            RegistrationConnectionRequest.objects.get(pk=first).status, "superseded"
        )
        self.assertEqual(self.approve(first).status_code, 409)
        self.assertRedirects(
            self.approve(replacement.data["connection"]["id"]),
            self.admin_url,
            fetch_redirect_response=False,
        )

    def test_organizer_can_submit_from_django_and_read_in_cabinet(self):
        self.admin.force_login(self.organizer)
        page = self.admin.get(self.admin_url, secure=True)
        self.assertNotContains(page, "Подключить форму")
        sent = self.admin.post(
            self.admin_url,
            {
                **self.details,
                "action": "request",
                "csrfmiddlewaretoken": self.admin.cookies["csrftoken"].value,
            },
            secure=True,
            HTTP_REFERER="https://testserver" + self.admin_url,
        )
        self.assertRedirects(sent, self.admin_url, fetch_redirect_response=False)
        self.assertEqual(
            self.api.get(self.settings_url).data["connection"]["status"], "requested"
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.reviewer,
                type=Notification.Type.REGISTRATION_CONNECTION_REQUESTED,
                action_url=self.admin_url,
            ).exists()
        )

    def test_scoped_reviewer_can_find_only_own_program_requests_in_queue(self):
        own = self.api.post(self.request_url, self.details, format="json")
        self.assertEqual(own.status_code, 200, own.data)
        RegistrationConnectionRequest.objects.create(
            program=self.foreign, website_url=self.details["url"]
        )
        url = reverse("admin:partner_programs_registrationconnectionrequest_changelist")
        response = self.admin.get(url)
        self.assertContains(response, self.admin_url)
        self.assertNotContains(
            response, reverse(CONNECTION_ADMIN_URL, args=[self.foreign.pk])
        )
        self.admin.force_login(self.organizer)
        self.assertEqual(self.admin.get(url).status_code, 403)
