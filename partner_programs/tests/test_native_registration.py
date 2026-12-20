import copy
import io
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APIClient

from partner_programs.models import (
    PartnerProgram,
    PartnerProgramUserProfile,
    ProgramRegistration,
    PendingProgramRegistration,
)
from partner_programs.services.native_registration import confirmation_token
from partner_programs.services.participant_export_jobs import participant_export_rows
from partner_programs.services.participants_excel import export_participant_workbook
from partner_programs.tests.helpers import create_program_member, create_user
from users.models import CustomUser


TEST_REGISTRATION_SETTINGS = {
    "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
    "EMAIL_USER": "no-reply@example.test",
    "CELERY_TASK_ALWAYS_EAGER": True,
    "CELERY_TASK_EAGER_PROPAGATES": True,
    "CELERY_BROKER_URL": "memory://",
    "CELERY_RESULT_BACKEND": "cache+memory://",
    "PASSWORD_HASHERS": ["django.contrib.auth.hashers.MD5PasswordHasher"],
}


@override_settings(**TEST_REGISTRATION_SETTINGS)
class NativeRegistrationTests(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.client = APIClient()
        self.manager = CustomUser.objects.create_user(
            email="manager@example.test",
            password="manager-password",
            first_name="Иван",
            last_name="Иванов",
            birthday="2000-01-01",
            is_active=True,
        )
        self.participant = CustomUser.objects.create_user(
            email="member@example.test",
            password="member-password",
            first_name="Анна",
            last_name="Иванова",
            birthday="2000-01-01",
            is_active=True,
        )
        now = timezone.now()
        self.program = PartnerProgram.objects.create(
            name="Тестовая программа",
            city="Москва",
            tag="тест",
            draft=False,
            datetime_started=now,
            datetime_finished=now + timedelta(days=30),
            datetime_registration_ends=now + timedelta(days=10),
        )
        self.program.managers.add(self.manager)
        self.field = {
            "id": "f" + "a" * 32,
            "label": "Вуз",
            "type": "select",
            "help_text": "",
            "required": True,
            "source": "own",
            "options": ["Первый вуз", "Второй вуз"],
            "allow_other": False,
        }
        self.schema = {"mode": "native", "fields": [self.field]}
        self.config = ProgramRegistration.objects.create(
            program=self.program,
            draft=self.schema,
            published=self.schema,
            published_version=1,
        )
        self.root = f"/programs/{self.program.pk}"

    def data(self):
        return {"version": 1, "answers": {self.field["id"]: "Первый вуз"}}

    def signup(self):
        return {
            **self.data(),
            "first_name": "Мария",
            "last_name": "Иванова",
            "email": "new@example.test",
            "birthday": "2000-01-01",
            "password": "good-secure-pass-2030",
            "repeat_password": "good-secure-pass-2030",
            "accept_policy": True,
            "accept_age": True,
        }

    def post(self, path, data):
        return self.client.post(self.root + path, data, format="json")

    def test_registration_managed_tracks_publication_on_list_and_details(self):
        public = APIClient()
        self.client.force_authenticate(self.manager)

        def verify(expected):
            card = next(
                row
                for row in public.get("/programs/").data["results"]
                if row["id"] == self.program.pk
            )
            self.assertIs(card["registration_managed"], expected)
            for client in (public, self.client):
                detail = client.get(self.root + "/").data
                self.assertIs(detail["registration_managed"], expected)

        verify(True)
        self.config.published = {"mode": "external", "fields": []}
        self.config.save(update_fields=["published"])
        verify(True)
        self.config.published = None
        self.config.save(update_fields=["published"])
        verify(False)
        self.config.delete()
        verify(False)

    def test_public_form_hides_drafts(self):
        self.assertEqual(self.client.get(self.root + "/registration/").status_code, 200)
        self.config.published = None
        self.config.save()
        self.assertEqual(self.client.get(self.root + "/registration/").status_code, 400)
        self.program.draft = True
        self.program.save()
        self.assertEqual(self.client.get(self.root + "/registration/").status_code, 404)

    def test_organizer_permissions_and_stale_draft(self):
        self.client.force_authenticate(self.participant)
        self.assertEqual(
            self.client.get(self.root + "/management/registration/").status_code, 403
        )
        self.client.force_authenticate(self.manager)
        data = {"revision": 0, "draft": self.schema}
        self.assertEqual(
            self.client.put(
                self.root + "/management/registration/", data, format="json"
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.put(
                self.root + "/management/registration/", data, format="json"
            ).status_code,
            409,
        )

    def test_draft_missing_options_can_save_but_not_publish(self):
        self.client.force_authenticate(self.manager)
        schema = copy.deepcopy(self.schema)
        schema["fields"][0]["options"] = []
        self.assertEqual(
            self.client.put(
                self.root + "/management/registration/",
                {"revision": 0, "draft": schema},
                format="json",
            ).status_code,
            200,
        )
        self.assertEqual(
            self.post(
                "/management/registration/publish/", {"revision": 1, "draft": schema}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.get(self.root + "/registration/").data["fields"][0]["options"],
            self.field["options"],
        )

    def test_public_submit_needs_authenticated_owner(self):
        self.assertEqual(self.post("/registration/", self.data()).status_code, 403)
        self.assertFalse(PartnerProgramUserProfile.objects.exists())
        self.client.force_authenticate(self.participant)
        self.assertEqual(self.post("/registration/", self.data()).status_code, 200)
        self.assertEqual(PartnerProgramUserProfile.objects.get().user, self.participant)

    def test_existing_email_requires_login_and_never_changes_profile(self):
        data = self.signup()
        data["email"] = self.participant.email.upper()
        self.assertEqual(self.post("/registration/signup/", data).status_code, 409)
        self.participant.refresh_from_db()
        self.assertEqual(self.participant.first_name, "Анна")
        self.assertFalse(PartnerProgramUserProfile.objects.exists())

    def test_signup_pending_confirm_single_use(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post("/registration/signup/", self.signup())
        self.assertEqual(response.status_code, 201, response.data)
        self.assertNotIn("access", response.data)
        self.assertFalse(PartnerProgramUserProfile.objects.exists())
        pending = PendingProgramRegistration.objects.get()
        self.assertFalse(pending.user.is_active)
        self.assertIsNone(pending.user.verification_date)
        self.assertIsNone(pending.user.onboarding_stage)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(
            f"/program-registration/{self.program.pk}#confirmation=", mail.outbox[0].body
        )
        result = self.post(
            "/registration/confirm/", {"token": confirmation_token(pending)}
        )
        self.assertEqual(result.status_code, 200, result.data)
        self.assertIn("access", result.data)
        profile = PartnerProgramUserProfile.objects.get()
        self.assertEqual(profile.partner_program_data, self.data()["answers"])
        self.assertEqual(profile.registration_schema, self.schema)
        repeat = self.post(
            "/registration/confirm/", {"token": confirmation_token(pending)}
        )
        self.assertEqual(repeat.status_code, 409)
        self.assertEqual(repeat.data["code"], "confirmation_used")
        self.assertNotIn("access", repeat.data)
        self.assertEqual(PartnerProgramUserProfile.objects.count(), 1)

    def test_link_open_only_confirms_with_matching_signup_browser_proof(self):
        signup = self.post("/registration/signup/", self.signup())
        other_signup = self.post(
            "/registration/signup/", {**self.signup(), "email": "other@example.test"}
        )
        self.assertEqual(signup.status_code, 201)
        self.assertEqual(other_signup.status_code, 201)
        pending = PendingProgramRegistration.objects.get(
            user__email=self.signup()["email"]
        )
        link = {"token": confirmation_token(pending), "link_opened": True}

        for extra in (
            {},
            {"browser_proof": signup.data["receipt"]},
            {"browser_proof": other_signup.data["browser_proof"]},
        ):
            result = self.post("/registration/confirm/", {**link, **extra})
            self.assertEqual(result.data, {"confirmation_required": True})
        self.client.force_authenticate(self.participant)
        result = self.post(
            "/registration/confirm/",
            {**link, "browser_proof": signup.data["browser_proof"]},
        )
        self.assertEqual(result.data, {"confirmation_required": True})
        self.client.force_authenticate(None)

        pending.refresh_from_db()
        self.assertIsNone(pending.confirmed_at)
        self.assertFalse(pending.user.is_active)
        self.assertFalse(PartnerProgramUserProfile.objects.exists())
        result = self.post(
            "/registration/confirm/",
            {**link, "browser_proof": signup.data["browser_proof"]},
        )
        self.assertTrue(result.data["enrolled"])
        self.assertIn("refresh", result.data)
        profile = PartnerProgramUserProfile.objects.get()
        self.assertEqual(profile.user_id, pending.user_id)
        self.assertEqual(profile.partner_program_data, self.data()["answers"])

    def test_invalid_values_and_stale_publication(self):
        self.client.force_authenticate(self.participant)
        for answers in ({}, {self.field["id"]: "Невалидный вуз"}, {"unknown": "value"}):
            self.assertEqual(
                self.post(
                    "/registration/", {"version": 1, "answers": answers}
                ).status_code,
                400,
            )
        self.assertEqual(
            self.post("/registration/", {**self.data(), "version": 2}).status_code, 409
        )
        self.assertFalse(PartnerProgramUserProfile.objects.exists())

    def test_closed_new_enrollment_blocked_existing_idempotent(self):
        self.client.force_authenticate(self.participant)
        self.assertEqual(self.post("/registration/", self.data()).status_code, 200)
        self.program.datetime_registration_ends = timezone.now() - timedelta(seconds=1)
        self.program.save()
        self.assertEqual(self.post("/registration/", self.data()).status_code, 200)
        self.client.force_authenticate(None)
        self.assertEqual(
            self.post("/registration/signup/", self.signup()).status_code, 409
        )
        self.assertEqual(PartnerProgramUserProfile.objects.count(), 1)

    def test_import_preview_duplicates_blanks_and_errors_does_not_save(self):
        self.client.force_authenticate(self.manager)
        result = self.client.post(
            self.root + "/management/registration/import/",
            {
                "file": SimpleUploadedFile(
                    "list.csv", "Первый\n\nПервый\nВторой\n".encode()
                )
            },
            format="multipart",
        )
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(
            result.data, {"options": ["Первый", "Второй"], "duplicates": 1, "blanks": 1}
        )
        for filename, content in (
            ("list.xlsx", b"broken"),
            ("list.csv", b"one,two\n"),
            ("list.exe", b"bad"),
        ):
            result = self.client.post(
                self.root + "/management/registration/import/",
                {"file": SimpleUploadedFile(filename, content)},
                format="multipart",
            )
            self.assertEqual(result.status_code, 400)
        self.config.refresh_from_db()
        self.assertEqual(self.config.draft, self.schema)

    def test_legacy_registration_cannot_bypass_published_native_schema(self):
        self.client.force_authenticate(self.participant)
        self.assertEqual(self.post("/register/", {}).status_code, 400)
        self.client.force_authenticate(None)
        self.assertEqual(self.post("/register_new/", self.signup()).status_code, 400)

    def test_new_required_fields_before_confirmation_require_review(self):
        retired_field = {**self.field, "id": "f" + "c" * 32, "label": "Факультет"}
        self.config.published = {
            **self.schema,
            "fields": [self.field, retired_field],
        }
        self.config.save()
        original_answers = {
            **self.data()["answers"],
            retired_field["id"]: "Второй вуз",
        }
        self.post("/registration/signup/", {**self.signup(), "answers": original_answers})
        pending = PendingProgramRegistration.objects.get()
        newer = copy.deepcopy(self.schema)
        newer["fields"].append({**self.field, "id": "f" + "b" * 32, "label": "Курс"})
        self.config.published = newer
        self.config.published_version = 2
        self.config.save()
        result = self.post(
            "/registration/confirm/", {"token": confirmation_token(pending)}
        )
        self.assertEqual(result.status_code, 200, result.data)
        self.assertTrue(result.data["review_required"])
        self.assertFalse(result.data["enrolled"])
        self.assertEqual(result.data["answers"], original_answers)
        self.assertFalse(PartnerProgramUserProfile.objects.exists())

        self.assertNotIn("resume", self.client.get(self.root + "/registration/").data)
        self.client.force_authenticate(self.participant)
        self.assertNotIn("resume", self.client.get(self.root + "/registration/").data)
        pending.refresh_from_db()
        self.client.force_authenticate(pending.user)
        form = self.client.get(self.root + "/registration/")
        self.assertEqual(form.data["version"], 2)
        self.assertEqual(
            form.data["resume"],
            {"draft_id": str(pending.pk), "answers": self.data()["answers"]},
        )

    def test_draft_publication_archive_and_existing_external_registration(self):
        self.config.delete()
        external_url = "https://registration.example.org/original"
        self.program.registration_link = external_url
        self.program.data_schema = {"city": {"name": "Город"}}
        self.program.save(update_fields=["registration_link", "data_schema"])
        legacy = create_program_member(self.program, data={"city": "Москва"})
        public = APIClient()
        self.client.force_authenticate(self.manager)
        route = self.root + "/management/registration/"
        saved = self.client.put(
            route, {"revision": 0, "draft": self.schema}, format="json"
        )
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data["link"], external_url)
        self.assertEqual(
            public.get(self.root + "/").data["registration_link"], external_url
        )
        self.assertEqual(public.get(self.root + "/registration/").status_code, 400)
        published = self.post(
            "/management/registration/publish/",
            {
                "revision": saved.data["revision"],
                "draft": self.schema,
            },
        )
        self.assertEqual(published.status_code, 200, published.data)
        native_url = published.data["link"]
        self.assertTrue(native_url.endswith(f"/program-registration/{self.program.pk}"))
        self.assertEqual(
            public.get(self.root + "/").data["registration_link"], native_url
        )
        card = next(
            row
            for row in public.get("/programs/").data["results"]
            if row["id"] == self.program.pk
        )
        self.assertEqual(card["registration_link"], native_url)

        # A participant can answer after the organizer removed a field in the draft.
        changed = {"mode": "native", "fields": []}
        saved = self.client.put(
            route,
            {"revision": published.data["revision"], "draft": changed},
            format="json",
        )
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(
            public.get(self.root + "/registration/").data["fields"], self.schema["fields"]
        )
        self.client.force_authenticate(self.participant)
        self.assertEqual(self.post("/registration/", self.data()).status_code, 200)
        profile = PartnerProgramUserProfile.objects.get(
            user=self.participant, partner_program=self.program
        )

        self.client.force_authenticate(self.manager)
        publication = {"revision": saved.data["revision"], "draft": changed}
        needs_confirmation = self.post("/management/registration/publish/", publication)
        self.assertEqual(needs_confirmation.status_code, 400, needs_confirmation.data)
        self.assertIn("confirm_archive", needs_confirmation.data)
        archived = self.post(
            "/management/registration/publish/", {**publication, "confirm_archive": True}
        )
        self.assertEqual(archived.status_code, 200, archived.data)
        self.assertEqual(public.get(self.root + "/registration/").data["fields"], [])
        profile.refresh_from_db()
        legacy.refresh_from_db()
        self.assertEqual(profile.partner_program_data, self.data()["answers"])
        self.assertEqual(profile.registration_schema, self.schema)
        self.assertEqual(legacy.partner_program_data, {"city": "Москва"})
        rows = participant_export_rows(self.program.pk)
        sheet = load_workbook(io.BytesIO(export_participant_workbook(rows)))["Анкеты"]
        self.assertEqual(
            {row[-2:] for row in list(sheet.values)[1:]},
            {("Город", "Москва"), ("Вуз", "Первый вуз")},
        )

        new_external_url = "https://registration.example.org/updated"
        self.program.registration_link = new_external_url
        self.program.save(update_fields=["registration_link"])
        self.assertEqual(
            public.get(self.root + "/").data["registration_link"], native_url
        )
        external = self.post(
            "/management/registration/publish/",
            {
                "revision": archived.data["revision"],
                "draft": {"mode": "external", "fields": []},
            },
        )
        self.assertEqual(external.status_code, 200, external.data)
        self.assertEqual(external.data["link"], new_external_url)
        self.assertEqual(
            public.get(self.root + "/").data["registration_link"], new_external_url
        )
        self.assertEqual(public.get(self.root + "/registration/").status_code, 400)
        self.client.force_authenticate(create_user(is_active=True))
        with patch("partner_programs.services.registration.send_email.delay"):
            old_route = self.post("/register/", {"city": "Казань"})
        self.assertEqual(old_route.status_code, 201, old_route.data)
        with patch("partner_programs.services.registration.send_email.delay"):
            webhook = public.post(
                self.root + "/register_new/",
                {
                    "email": "external-form@example.org",
                    "password": "example-form-password",
                    "city": "Казань",
                    "school": "Школа №42",
                },
                format="json",
            )
        self.assertEqual(webhook.status_code, 201, webhook.data)
        registration = PartnerProgramUserProfile.objects.get(
            partner_program=self.program, user__email="external-form@example.org"
        )
        self.assertEqual(registration.partner_program_data["school"], "Школа №42")
        self.assertEqual(registration.registration_schema, {})
        profile.refresh_from_db()
        self.assertEqual(profile.registration_schema, self.schema)

    def test_program_publish_recognizes_native_registration_without_external_url(self):
        self.config.delete()
        self.program.draft = True
        self.program.launch_managed = True
        self.program.program_format = "noncompetitive"
        self.program.description = "Описание"
        self.program.save()
        self.client.force_authenticate(self.manager)
        initial = self.client.get(self.root + "/management/launch/")
        self.assertEqual(initial.status_code, 200, initial.data)
        self.assertIn(
            "registration", {entry["code"] for entry in initial.data["blockers"]}
        )
        published = self.post(
            "/management/registration/publish/", {"revision": 0, "draft": self.schema}
        )
        self.assertEqual(published.status_code, 200, published.data)
        self.assertEqual(APIClient().get(self.root + "/registration/").status_code, 404)
        state = self.client.get(self.root + "/management/launch/").data
        self.assertNotEqual(initial.data["revision"], state["revision"])
        self.assertTrue(state["can_publish"], state)
        result = self.post("/management/publish/", {"revision": state["revision"]})
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(APIClient().get(self.root + "/registration/").status_code, 200)
