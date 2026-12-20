from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from django_rest_passwordreset.models import ResetPasswordToken
from rest_framework.test import APIClient

from partner_programs.models import OrganizerInvitation, PartnerProgramUserProfile
from partner_programs.registration_models import ProgramRegistration
from partner_programs.services.organizers import digest
from partner_programs.tests.helpers import create_partner_program, create_user


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    EXPERT_WORKSPACE_FRONTEND_URL="https://frontend.example.test/",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class ProgramPasswordResetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_user(email="participant@example.test", is_active=True)
        cls.program = create_partner_program()
        cls.schema = {"mode": "native", "fields": []}
        cls.config = ProgramRegistration.objects.create(
            program=cls.program,
            draft=cls.schema,
            published=cls.schema,
            published_version=1,
        )

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client = APIClient()
        self.form_url = f"/programs/{self.program.pk}/registration/"

    def request_reset(self, *, email=None, **context):
        return self.client.post(
            "/auth/reset_password/",
            {"email": email or self.user.email, **context},
            format="json",
        )

    def reset_link(self):
        url = urlsplit(mail.outbox[-1].body.strip().splitlines()[-1])
        return url, parse_qs(url.query)

    def test_password_reset_returns_to_the_public_form(self):
        self.assertEqual(self.client.get(self.form_url).status_code, 200)
        response = self.request_reset(
            registration_program_id=self.program.pk, next="https://external.example.test/"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"status": "OK"})
        url, query = self.reset_link()
        self.assertEqual((url.scheme, url.netloc), ("https", "frontend.example.test"))
        self.assertEqual(url.path, "/program-password-reset/")
        token = ResetPasswordToken.objects.get(user=self.user).key
        self.assertEqual(
            query, {"token": [token], "registration_program": [str(self.program.pk)]}
        )

        new_password = "Different-Password-2030!"
        response = self.client.post(
            "/auth/reset_password/confirm/",
            {"token": token, "password": new_password},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(ResetPasswordToken.objects.filter(user=self.user).exists())
        self.assertFalse(
            PartnerProgramUserProfile.objects.filter(
                user=self.user, partner_program=self.program
            ).exists()
        )
        login = self.client.post(
            "/api/token/",
            {"email": self.user.email, "password": new_password},
            format="json",
        )
        self.assertEqual(login.status_code, 200, login.data)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        form = self.client.get(self.form_url)
        self.assertEqual(form.status_code, 200)
        self.assertTrue(form.data["authenticated"])
        submitted = self.client.post(
            self.form_url, {"version": 1, "answers": {}}, format="json"
        )
        self.assertEqual(submitted.status_code, 200, submitted.data)
        self.assertTrue(submitted.data["enrolled"])

    def test_closed_published_form_remains_a_return_destination(self):
        self.program.datetime_registration_ends = timezone.now() - timedelta(seconds=1)
        self.program.save(update_fields=["datetime_registration_ends"])
        self.assertEqual(
            self.request_reset(registration_program_id=self.program.pk).status_code, 200
        )
        url, query = self.reset_link()
        self.assertEqual(url.path, "/program-password-reset/")
        self.assertEqual(query["registration_program"], [str(self.program.pk)])
        self.client.force_authenticate(self.user)
        self.assertTrue(self.client.get(self.form_url).data["closed"])
        response = self.client.post(
            self.form_url, {"version": 1, "answers": {}}, format="json"
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "registration_closed")

    def test_unavailable_forms_and_malformed_context_use_standard_link(self):
        draft = create_partner_program(draft=True)
        external = create_partner_program()
        unpublished = create_partner_program()
        deleted = create_partner_program()
        deleted_id = deleted.pk
        deleted.delete()
        ProgramRegistration.objects.create(
            program=draft, draft=self.schema, published=self.schema
        )
        ProgramRegistration.objects.create(
            program=external,
            draft=self.schema,
            published={"mode": "external", "fields": []},
        )
        ProgramRegistration.objects.create(program=unpublished, draft=self.schema)
        for program_id in (
            None,
            draft.pk,
            external.pk,
            unpublished.pk,
            deleted_id,
            -1,
            99999999999,
            True,
            [self.program.pk],
            f"{self.program.pk}/../../login",
            "https://external.example.test/",
        ):
            with self.subTest(program_id=program_id):
                cache.clear()
                context = (
                    {} if program_id is None else {"registration_program_id": program_id}
                )
                self.assertEqual(self.request_reset(**context).status_code, 200)
                url, query = self.reset_link()
                self.assertEqual(
                    (url.netloc, url.path), ("app.procollab.ru", "/auth/reset_password/")
                )
                self.assertEqual(set(query), {"token"})

    def test_response_does_not_disclose_unknown_or_inactive_accounts(self):
        inactive = create_user(email="inactive@example.test", is_active=False)
        context = {"registration_program_id": self.program.pk}
        known = self.request_reset(**context)
        self.assertEqual(known.status_code, 200)
        for email in ("absent@example.test", inactive.email):
            with self.subTest(email=email):
                response = self.request_reset(email=email, **context)
                self.assertEqual(
                    (response.status_code, response.data), (known.status_code, known.data)
                )
        self.assertEqual(len(mail.outbox), 1)
        cache.clear()
        bad_email = self.request_reset(email="malformed", **context)
        self.assertEqual(bad_email.status_code, 400)
        self.assertIn("email", bad_email.data)

    def test_expired_and_incorrect_links_do_not_change_the_password(self):
        self.assertEqual(
            self.request_reset(registration_program_id=self.program.pk).status_code, 200
        )
        _, query = self.reset_link()
        token = query["token"][0]
        ResetPasswordToken.objects.filter(key=token).update(
            created_at=timezone.now() - timedelta(days=2)
        )
        original_password = self.user.password
        for supplied_token in (token, "unknown-reset-token"):
            with self.subTest(token=supplied_token):
                response = self.client.post(
                    "/auth/reset_password/confirm/",
                    {"token": supplied_token, "password": "Different-Password-2030!"},
                    format="json",
                )
                self.assertEqual(response.status_code, 404)
                self.user.refresh_from_db()
                self.assertEqual(self.user.password, original_password)

    def test_organizer_invitation_has_priority_over_the_program_form(self):
        invitation_token = "organizer-invitation-token-0123456789"
        OrganizerInvitation.objects.create(
            partner_program=self.program,
            email=self.user.email,
            invited_by=self.user,
            token_digest=digest(invitation_token),
            expires_at=timezone.now() + timedelta(days=1),
        )
        response = self.request_reset(
            registration_program_id=self.program.pk,
            organizer_invitation_token=invitation_token,
        )
        self.assertEqual(response.status_code, 200)
        url, query = self.reset_link()
        self.assertEqual(url.path, "/organizer-password-reset/")
        self.assertEqual(query["organizer_invitation"], [invitation_token])
        self.assertNotIn("registration_program", query)
