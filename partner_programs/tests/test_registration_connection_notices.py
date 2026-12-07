from django.contrib.auth.models import Group, Permission
from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from notifications.models import Notification
from notifications.selectors import get_visible_notifications
from partner_programs.models import (
    RegistrationConnectionEmail,
    RegistrationConnectionRequest,
)
from partner_programs.services.external_registration import request_connection
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.services.registration_connection_notices import (
    deliver_email,
    pending_email_ids,
)
from partner_programs.tests.helpers import create_partner_program, create_user


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    PROGRAM_REGISTRATION_REQUEST_EMAILS=[],
)
class RegistrationConnectionNoticeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organizer = create_user(is_active=True)
        cls.reviewer = create_user(
            is_active=True, is_staff=True, email="review@example.test"
        )
        cls.scoped = create_user(
            is_active=True, is_staff=True, email="scoped@example.test"
        )
        for user in (cls.reviewer, cls.scoped):
            user.user_permissions.add(
                *Permission.objects.filter(
                    codename__in=[
                        "change_registrationconnectionrequest",
                        "change_partnerprogram",
                    ]
                )
            )
        cls.scoped.groups.add(Group.objects.create(name=SCOPED_ADMIN_GROUP))
        cls.program = create_partner_program(launch_managed=True)
        cls.program.managers.add(cls.organizer)
        cls.url = f"/programs/{cls.program.pk}/management/registration/connection/"

    def test_api_deduplicates_and_does_not_notify_for_old_requests(self):
        RegistrationConnectionRequest.objects.create(
            program=self.program,
            website_url="https://old.example.test",
            status=RegistrationConnectionRequest.Status.SUPERSEDED,
        )
        client = APIClient()
        client.force_authenticate(self.organizer)
        for _ in range(2):
            response = client.post(
                self.url, {"url": "https://event.example.test"}, format="json"
            )
            self.assertEqual(response.status_code, 200, response.data)

        notice = Notification.objects.get()
        self.assertEqual(notice.recipient_id, self.reviewer.pk)
        self.assertEqual(
            notice.action_url,
            f"/admin/partner_programs/partnerprogram/{self.program.pk}/registration/connection/",
        )
        self.assertEqual(list(get_visible_notifications(self.reviewer)), [notice])
        self.assertFalse(get_visible_notifications(self.scoped).exists())
        [pending] = pending_email_ids()
        deliver_email(pending)
        deliver_email(pending)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["review@example.test"])
        self.assertIn(notice.action_url, mail.outbox[0].body)
        self.assertFalse(pending_email_ids())

    @override_settings(
        PROGRAM_REGISTRATION_REQUEST_EMAILS=["queue@example.test", "QUEUE@example.test"]
    )
    def test_configured_address_replaces_personal_email(self):
        request_connection(
            self.program.pk, self.organizer, url="https://event.example.test"
        )
        [pending] = pending_email_ids()
        self.assertIsNone(
            RegistrationConnectionEmail.objects.get(pk=pending).recipient_id
        )
        deliver_email(pending)
        self.assertEqual(mail.outbox[0].to, ["queue@example.test"])
        self.assertTrue(get_visible_notifications(self.reviewer).exists())

    def test_scope_and_revoked_permission_are_checked_again(self):
        self.program.managers.add(self.scoped)
        request_connection(
            self.program.pk, self.organizer, url="https://event.example.test"
        )
        self.assertTrue(get_visible_notifications(self.scoped).exists())
        self.program.managers.remove(self.scoped)
        self.scoped.user_permissions.clear()
        account = type(self.scoped).objects.get(pk=self.scoped.pk)
        self.assertFalse(get_visible_notifications(account).exists())
        deliver_email(RegistrationConnectionEmail.objects.get(recipient=account).pk)
        self.assertFalse(mail.outbox)
