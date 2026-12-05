from unittest.mock import patch

from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from partner_programs.services.organizers import revision
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import create_partner_program, create_user


@override_settings(NEXTGEN_SURFACE_ENABLED=False)
class OrganizerAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        group, _ = Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)
        group.permissions.add(Permission.objects.get(codename="change_partnerprogram"))
        cls.manager = create_user(is_staff=True, is_active=True)
        cls.manager.groups.add(group)
        cls.outside = create_user(is_staff=True, is_active=True)
        cls.outside.groups.add(group)
        cls.colleague = create_user(is_active=True)
        cls.program = create_partner_program(pk=22, draft=True)
        cls.program.managers.add(cls.manager)
        cls.other = create_partner_program(pk=23)
        cls.other.managers.add(cls.outside)

    def setUp(self):
        self.client.force_login(self.manager)
        self.url = reverse("admin:program_organizers", args=[self.program.pk])
        self.api = APIClient()

    def post(self, action, **data):
        return self.client.post(
            self.url, {"action": action, "revision": revision(self.program), **data}
        )

    @patch("partner_programs.tasks.send_organizer_invitation.apply_async")
    def test_invite_resend_revoke_and_accept_share_the_api_state(self, send):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(
                self.post("invite", email=self.colleague.email), self.url
            )
        invite = self.program.organizer_invitations.get()
        first_token = send.call_args.args[0][1]
        self.assertNotContains(self.client.get(self.url), first_token)
        filtered = self.client.get(
            self.url, {"q": self.colleague.email, "status": "pending"}
        )
        self.assertContains(filtered, self.colleague.email)
        self.assertNotContains(filtered, self.manager.email)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(self.post("resend", target_id=invite.pk), self.url)
        token = send.call_args.args[0][1]
        self.assertNotEqual(first_token, token)
        self.assertEqual(
            self.api.get(f"/programs/organizer-invitations/{first_token}/").status_code,
            404,
        )
        self.api.force_authenticate(self.colleague)
        accepted = self.api.post(f"/programs/organizer-invitations/{token}/accept/")
        self.assertEqual(accepted.status_code, 200)
        self.assertTrue(accepted.json()["draft"])
        self.assertTrue(self.program.is_manager(self.colleague))
        removed = self.post("remove", target_id=self.colleague.pk)
        self.assertRedirects(removed, self.url)
        self.assertFalse(self.program.is_manager(self.colleague))
        self.assertFalse(self.program.is_manager(self.outside))
        self.assertEqual(
            self.api.get(f"/programs/organizer-invitations/{token}/").status_code, 410
        )

        with self.captureOnCommitCallbacks(execute=True):
            self.assertRedirects(
                self.post("invite", email=self.colleague.email), self.url
            )
        pending = self.program.organizer_invitations.get(status="pending")
        latest_token = send.call_args.args[0][1]
        self.assertRedirects(self.post("revoke", target_id=pending.pk), self.url)
        self.assertEqual(
            self.api.get(f"/programs/organizer-invitations/{latest_token}/").status_code,
            410,
        )

    def test_scoped_staff_csrf_revision_and_last_active_organizer(self):
        program = reverse(
            "admin:partner_programs_partnerprogram_change", args=[self.program.pk]
        )
        page = self.client.get(program)
        self.assertContains(page, self.url)
        self.assertNotContains(page, 'name="managers"')
        denied = self.client.get(
            reverse("admin:program_organizers", args=[self.other.pk])
        )
        self.assertEqual(denied.status_code, 403)
        self.assertNotContains(denied, self.outside.email, status_code=403)
        form = Client(enforce_csrf_checks=True)
        form.force_login(self.manager)
        self.assertEqual(form.post(self.url, {"action": "remove"}).status_code, 403)
        self.assertContains(
            self.post("remove", target_id=self.manager.pk, revision="a" * 64),
            "Состав организаторов изменился",
            status_code=409,
        )
        self.assertContains(
            self.post("remove", target_id=self.manager.pk),
            "Нельзя убрать последнего организатора",
            status_code=409,
        )
        self.assertTrue(self.program.is_manager(self.manager))
        self.assertIn("no-store", self.client.get(self.url)["Cache-Control"])

    def test_admin_self_exit_stops_showing_private_roster(self):
        self.program.managers.add(self.colleague)
        response = self.post("remove", target_id=self.manager.pk)
        self.assertRedirects(
            response,
            reverse("admin:partner_programs_partnerprogram_changelist"),
            fetch_redirect_response=False,
        )
        self.assertNotContains(
            self.client.get(self.url), self.colleague.email, status_code=403
        )

    def test_https_admin_removal_without_origin_uses_same_origin_referer(self):
        self.program.managers.add(self.colleague)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.manager)
        page = browser.get(self.url, secure=True)
        self.assertContains(page, self.colleague.email)
        self.assertEqual(page["Referrer-Policy"], "same-origin")
        data = {
            "action": "remove",
            "target_id": self.colleague.pk,
            "revision": page.context["snapshot"]["revision"],
            "csrfmiddlewaretoken": browser.cookies["csrftoken"].value,
        }
        origin = "https://testserver"
        for headers in ({}, {"HTTP_REFERER": "https://other.example/"}):
            with self.subTest(headers=headers):
                denied = browser.post(self.url, data, secure=True, **headers)
                self.assertEqual(denied.status_code, 403)
                self.assertTrue(self.program.is_manager(self.colleague))

        result = browser.post(
            self.url, data, secure=True, HTTP_REFERER=origin + self.url, follow=True
        )
        self.assertRedirects(result, self.url)
        self.assertContains(result, "Доступ организатора снят.")
        self.assertNotContains(result, self.colleague.email)
        self.assertFalse(self.program.is_manager(self.colleague))
        self.assertTrue(self.program.is_manager(self.manager))
