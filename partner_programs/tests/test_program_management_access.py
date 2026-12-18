from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
    create_user,
)


class ProgramManagementAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.legacy = create_partner_program(
            datetime_finished=timezone.now() - timezone.timedelta(days=1)
        )
        cls.launched = create_partner_program(launch_managed=True)
        cls.superuser = create_user(is_active=True, is_staff=True, is_superuser=True)
        cls.staff_with_change = create_user(is_active=True, is_staff=True)
        cls.staff_without_change = create_user(is_active=True, is_staff=True)
        cls.scoped_staff = create_user(is_active=True, is_staff=True)
        cls.inactive_manager = create_user(is_active=False)
        cls.manager = create_user(is_active=True)
        cls.foreign_manager = create_user(is_active=True)
        cls.participant = create_user(is_active=True)

        change_permission = Permission.objects.get(
            content_type__app_label="partner_programs", codename="change_partnerprogram"
        )
        cls.staff_with_change.user_permissions.add(change_permission)
        cls.scoped_staff.user_permissions.add(change_permission)
        cls.scoped_staff.groups.add(Group.objects.create(name=SCOPED_ADMIN_GROUP))
        foreign = create_partner_program()
        foreign.managers.add(cls.foreign_manager)
        cls.launched.managers.add(cls.scoped_staff)
        for program in (cls.legacy, cls.launched):
            program.managers.add(cls.manager, cls.inactive_manager)
            create_program_member(program, user=cls.participant)

    def test_management_entry_matches_existing_management_permission(self):
        roles = (
            (self.superuser, {self.legacy.pk, self.launched.pk}),
            (self.staff_with_change, {self.legacy.pk, self.launched.pk}),
            (self.staff_without_change, set()),
            (self.scoped_staff, {self.launched.pk}),
            (self.inactive_manager, set()),
            (self.manager, {self.legacy.pk, self.launched.pk}),
            (self.foreign_manager, set()),
            (self.participant, set()),
            (None, set()),
        )
        tested_program_ids = {self.legacy.pk, self.launched.pk}
        for user, manageable in roles:
            client = APIClient()
            if user is not None:
                client.force_authenticate(user)
            denied = 403 if user is not None else 401
            with self.subTest(user=user, endpoint="managed-launch"):
                listed = client.get("/programs/managed-launch/")
                self.assertEqual(listed.status_code, 200 if user else denied)
                if user:
                    ids = {row["id"] for row in listed.data["results"]}
                    self.assertEqual(ids & tested_program_ids, manageable)

            for program in (self.legacy, self.launched):
                with self.subTest(user=user, launch_managed=program.launch_managed):
                    allowed = program.pk in manageable
                    path = f"/programs/{program.pk}/"
                    overview = client.get(path + "management/")
                    self.assertEqual(overview.status_code, 200 if allowed else denied)

                    # This endpoint retains its historical staff read access.
                    analytics = client.get(path + "project-analytics/")
                    can_read_analytics = allowed or bool(
                        user and (user.is_staff or user is self.inactive_manager)
                    )
                    self.assertEqual(analytics.status_code, 200 if can_read_analytics else denied)
                    detail = client.get(path)
                    self.assertEqual(detail.status_code, 200)
                    self.assertIn("can_manage_program", detail.data)
                    self.assertIs(detail.data["can_manage_program"], allowed)

    def test_legacy_staff_management_capability_preserves_public_detail_and_news(self):
        client = APIClient()
        public = client.get(f"/programs/{self.legacy.pk}/")
        client.force_authenticate(self.staff_with_change)
        detail = client.get(f"/programs/{self.legacy.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertIs(detail.data["is_user_manager"], False)
        self.assertIs(detail.data["is_user_member"], False)
        management_fields = {
            "draft", "program_format", "is_competitive", "datetime_started", "datetime_finished",
        }
        self.assertEqual(set(detail.data), set(public.data) | management_fields)
        self.assertTrue(management_fields.isdisjoint(public.data))
        for field in ("description", "links", "welcome_acknowledged_at"):
            self.assertNotIn(field, detail.data)
        self.assertIs(detail.data.get("can_manage_program", False), True)
        news = client.post(f"/programs/{self.legacy.pk}/news/", {}, format="json")
        self.assertEqual(news.status_code, 403)

    def test_legacy_management_header_matches_settings_without_granting_news_access(self):
        client = APIClient()
        client.force_authenticate(self.staff_with_change)
        path = f"/programs/{self.legacy.pk}/"
        for draft in (True, False):
            with self.subTest(draft=draft):
                self.legacy.draft = draft
                self.legacy.save(update_fields=["draft"])
                detail = client.get(path)
                self.assertEqual(detail.status_code, 200)
                self.assertIs(detail.data["draft"], draft)
                self.assertEqual(detail.data["datetime_finished"], self.legacy.datetime_finished)
                self.assertEqual(detail.data["is_competitive"], self.legacy.is_competitive)
                self.assertIs(detail.data["is_user_manager"], False)
                self.assertIs(detail.data["can_manage_program"], True)

    def test_pending_expert_invitation_is_scoped_to_program_recipient_and_expiry(self):
        from project_rates.models import ExpertInvitation

        client = APIClient()
        invite = ExpertInvitation.objects.create(
            partner_program=self.legacy, email=self.participant.email,
            expires_at=timezone.now() + timezone.timedelta(days=1), token_digest="a" * 64,
        )
        key = "pending_expert_invitation_id"
        path = f"/programs/{self.legacy.pk}/"
        self.assertNotIn(key, client.get(path).data)
        client.force_authenticate(self.manager)
        self.assertNotIn(key, client.get(path).data)
        client.force_authenticate(self.participant)
        self.assertEqual(client.get(path).data[key], invite.pk)
        self.assertNotIn(key, client.get(f"/programs/{self.launched.pk}/").data)
        invite.expires_at = timezone.now() - timezone.timedelta(days=1)
        invite.save(update_fields=["expires_at"])
        self.assertNotIn(key, client.get(path).data)
