from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from partner_programs.models import OrganizerGuideSeen
from partner_programs.program_guide_admin import GUIDES_ADMIN_URL
from partner_programs.services.program_guides import GUIDE_IDS
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import create_partner_program, create_user


class ProgramGuidesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = create_user(is_active=True, is_staff=True)
        cls.manager.user_permissions.add(
            Permission.objects.get(codename="change_partnerprogram"),
        )
        group, _ = Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)
        cls.manager.groups.add(group)
        cls.peer = create_user(is_active=True)
        cls.ordinary_user = create_user(is_active=True)
        cls.program = create_partner_program(draft=True)
        cls.other_managed_program = create_partner_program()
        cls.unmanaged_program = create_partner_program()
        cls.program.managers.add(cls.manager, cls.peer)
        cls.other_managed_program.managers.add(cls.manager)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.admin = Client(enforce_csrf_checks=True)
        self.admin.force_login(self.manager)

    def endpoint(self, program=None):
        target = program if program is not None else self.program
        return reverse("partner_programs:management-help-state", args=[target.pk])

    def admin_page(self, program=None):
        target = program if program is not None else self.program
        return reverse(GUIDES_ADMIN_URL, args=[target.pk])

    def test_api_guides_are_private_and_replayable_without_marking(self):
        for _ in range(2):
            response = self.api.get(self.endpoint())
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response["Cache-Control"], "no-store")
            self.assertEqual(
                tuple(guide["id"] for guide in response.data["guides"]), GUIDE_IDS
            )
            self.assertEqual(response.data["seen"], [])
        self.assertFalse(OrganizerGuideSeen.objects.exists())

    def test_seen_is_shared_between_programs_for_only_current_organizer(self):
        for _ in range(2):
            response = self.api.post(
                self.endpoint(), {"guide": "registration-v1"}, format="json"
            )
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data["seen"], ["registration-v1"])
        self.assertEqual(OrganizerGuideSeen.objects.count(), 1)
        self.assertEqual(
            self.api.get(self.endpoint(self.other_managed_program)).data["seen"],
            ["registration-v1"],
        )
        self.api.force_authenticate(self.peer)
        self.assertEqual(self.api.get(self.endpoint()).data["seen"], [])

    def test_context_guide_is_remembered_without_adding_a_menu_item(self):
        guide = "participant-empty-v1"
        response = self.api.post(self.endpoint(), {"guide": guide}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["seen"], [guide])
        self.assertNotIn(guide, [item["id"] for item in response.data["guides"]])

    def test_invalid_guides_and_cross_program_requests_do_not_write(self):
        invalid = self.api.post(self.endpoint(), {"guide": "unknown"}, format="json")
        self.assertEqual(invalid.status_code, 400, invalid.data)
        self.assertIn("guide", invalid.data)
        self.assertEqual(
            self.api.get(self.endpoint(self.unmanaged_program)).status_code, 403
        )
        self.assertEqual(
            self.admin.get(self.admin_page(self.unmanaged_program)).status_code, 403
        )
        self.api.force_authenticate(self.ordinary_user)
        denied = self.api.post(self.endpoint(), {"guide": "launch-v1"}, format="json")
        self.assertEqual(denied.status_code, 403, denied.data)
        self.assertFalse(OrganizerGuideSeen.objects.exists())

    def test_admin_and_api_share_seen_state_and_https_csrf(self):
        self.api.post(self.endpoint(), {"guide": "launch-v1"}, format="json")
        response = self.admin.get(self.admin_page(), secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Referrer-Policy"], "same-origin")
        self.assertContains(response, "Подготовка и публикация · Просмотрено")
        self.assertContains(response, "Регистрация и анкета")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(
            self.admin.post(
                self.admin_page(), {"guide": "certificates-v1"}, secure=True
            ).status_code,
            403,
        )
        token = self.admin.cookies["csrftoken"].value
        referer = "https://testserver" + self.admin_page()
        marked = self.admin.post(
            self.admin_page(),
            {"guide": "certificates-v1", "csrfmiddlewaretoken": token},
            secure=True,
            HTTP_REFERER=referer,
        )
        self.assertRedirects(marked, self.admin_page(), fetch_redirect_response=False)
        self.assertEqual(
            self.api.get(self.endpoint()).data["seen"], ["certificates-v1", "launch-v1"]
        )

    def test_admin_program_tools_link_requires_program_access(self):
        response = self.admin.get(
            reverse(
                "admin:partner_programs_partnerprogram_change", args=[self.program.pk]
            )
        )
        self.assertContains(response, self.admin_page())
