from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgram, PartnerProgramFieldValue
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_member,
    create_program_project,
    create_user,
)


@override_settings(NEXTGEN_SURFACE_ENABLED=False, PROGRAM_SOLUTIONS_ENABLED=False)
class ProgramLaunchTests(TestCase):
    def setUp(self):
        self.manager = create_user(is_active=True)
        self.other = create_user(is_active=True)
        self.manager.user_permissions.add(
            Permission.objects.get(codename="add_partnerprogram")
        )
        self.client = APIClient()
        self.client.force_authenticate(self.manager)
        self.public = APIClient()

    def create_draft(self, program_format="noncompetitive"):
        response = self.client.post(
            "/programs/drafts/",
            {
                "name": "Тестовая программа",
                "format": program_format,
                "idempotency_key": str(uuid4()),
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        return PartnerProgram.objects.get(pk=response.data["id"])

    def patch_settings(self, program, section, **changes):
        return self.client.patch(
            f"/programs/{program.pk}/management/settings/{section}/",
            {
                "expected_updated_at": program.datetime_updated.isoformat(),
                **changes,
            },
            format="json",
        )

    def test_creation_permission_retry_and_private_draft(self):
        body = {
            "name": " Черновик ",
            "format": "hackathon",
            "idempotency_key": str(uuid4()),
        }
        self.public.force_authenticate(self.other)
        self.assertEqual(
            self.public.post("/programs/drafts/", body, format="json").status_code, 403
        )
        created = self.client.post("/programs/drafts/", body, format="json")
        self.assertEqual(created.status_code, 201)
        retry = self.client.post("/programs/drafts/", body, format="json")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.data["id"], created.data["id"])
        self.assertEqual(
            self.client.post(
                "/programs/drafts/", {**body, "name": "Другая"}, format="json"
            ).status_code,
            409,
        )
        program = PartnerProgram.objects.get(pk=created.data["id"])
        self.assertIsNone(program.datetime_started)
        self.assertTrue(program.is_manager(self.manager))
        self.assertFalse(program.users.exists())
        self.assertTrue(program.fields.filter(name="repository").exists())
        prefix = f"/programs/{program.pk}"
        for suffix in ("/", "/schema/", "/news/", "/analytics-widget/"):
            response = self.public.get(prefix + suffix)
            self.assertEqual(response.status_code, 404, suffix)
            self.assertIn("no-store", response["Cache-Control"])
        widget = self.client.get(prefix + "/analytics-widget/")
        self.assertEqual(widget.status_code, 200)
        self.assertIn("no-store", widget["Cache-Control"])
        self.assertEqual(
            self.public.get(prefix + "/management/preview/").status_code, 403
        )
        self.assertEqual(self.public.get("/programs/managed-launch/").data["count"], 0)
        self.assertEqual(
            self.client.get("/programs/managed-launch/").data["results"][0]["id"],
            program.pk,
        )
        with patch("partner_programs.views.add_view") as view:
            response = self.client.get(prefix + "/management/preview/")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.data["preview"])
            self.assertFalse(response.data["is_user_manager"])
            preview_widget = response.data["preview_widget"]
            self.assertEqual(preview_widget["storage_mode"], "legacy_project")
            self.assertEqual(preview_widget["role"], "participant")
            self.assertIsNone(preview_widget["participant"]["participant_project"])
            self.client.get(prefix + "/")
            view.assert_not_called()
        self.assertFalse(program.users.exists())

    def test_case_template_uses_link_fields_and_section_defaults(self):
        program = self.create_draft("case_championship")
        self.assertEqual(program.project_sections, dict.fromkeys(("partners", "achievements", "vacancies"), False))
        self.assertEqual(
            dict((name, (kind, required)) for name, kind, required in
                 program.fields.values_list("name", "field_type", "is_required")),
            {
                "project_description": ("textarea", False),
                "solution_description": ("textarea", True),
                "project_presentation": ("file", True),
                "prototype_url": ("url", False),
            },
        )

    @patch("partner_programs.services.registration.send_email.delay")
    def test_publish_return_and_republish_preserve_existing_records(self, email):
        program = self.create_draft("case_championship")
        base = f"/programs/{program.pk}/management/"
        get_state = lambda: self.client.get(base + "launch/").data  # noqa: E731
        initial = get_state()
        self.assertEqual(
            {row["code"] for row in initial["blockers"]},
            {"page", "dates", "registration", "cases"},
        )
        self.assertEqual(
            self.client.post(
                base + "publish/", {"revision": initial["revision"]}, format="json"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.patch_settings(program, "basic", draft=False).status_code, 400
        )
        self.assertEqual(
            self.patch_settings(
                program, "basic", registration_link="ftp://example.com/"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.patch_settings(
                program,
                "basic",
                description="Описание программы",
                registration_link="https://example.com/form",
            ).status_code,
            200,
        )
        self.assertEqual(
            self.patch_settings(program, "basic", name="Старая версия").status_code, 409
        )
        program.refresh_from_db()
        now = timezone.now()
        good_dates = dict(
            datetime_started=now,
            datetime_registration_ends=now + timedelta(days=1),
            datetime_finished=now + timedelta(days=2),
        )
        self.assertEqual(
            self.patch_settings(
                program,
                "dates",
                **{**good_dates, "datetime_finished": now - timedelta(days=1)},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.patch_settings(program, "dates", **good_dates).status_code, 200
        )
        program.refresh_from_db()
        self.assertEqual(
            self.patch_settings(
                program, "cases", options=["Первый", "Второй"]
            ).status_code,
            200,
        )
        self.assertTrue(get_state()["can_publish"])
        self.assertEqual(
            self.client.post(
                base + "publish/", {"revision": initial["revision"]}, format="json"
            ).status_code,
            409,
        )
        revision = get_state()["revision"]
        published = self.client.post(
            base + "publish/", {"revision": revision}, format="json"
        )
        self.assertEqual(published.status_code, 200, published.data)
        self.assertFalse(published.data["program"]["draft"])
        self.assertEqual(
            published.data["links"]["registration"], "https://example.com/form"
        )
        self.assertEqual(self.public.get(f"/programs/{program.pk}/").status_code, 200)
        program.refresh_from_db()
        timestamp = program.datetime_updated
        self.assertEqual(
            self.client.post(
                base + "publish/", {"revision": revision}, format="json"
            ).status_code,
            200,
        )
        program.refresh_from_db()
        self.assertEqual(program.datetime_updated, timestamp)
        member = create_program_member(program, data={"answer": "История"})
        link = create_program_project(program)
        case = program.fields.get(name="case")
        value = PartnerProgramFieldValue.objects.create(
            program_project=link, field=case, value_text="Первый"
        )
        link.submitted = True
        link.save(update_fields=["submitted"])
        self.assertEqual(
            self.patch_settings(program, "cases", options=["Второй"]).status_code, 400
        )
        returned = self.client.post(
            base + "return-to-draft/",
            {"expected_updated_at": timestamp.isoformat()},
            format="json",
        )
        self.assertEqual(returned.status_code, 200)
        self.assertTrue(returned.data["draft"])
        self.assertEqual(self.public.get(f"/programs/{program.pk}/").status_code, 404)
        self.assertEqual(
            self.client.post(
                f"/programs/{program.pk}/register/", {}, format="json"
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                base + "publish/", {"revision": get_state()["revision"]}, format="json"
            ).status_code,
            200,
        )
        member.refresh_from_db()
        value.refresh_from_db()
        self.assertEqual(member.partner_program_data, {"answer": "История"})
        self.assertEqual(value.value_text, "Первый")
        email.assert_not_called()

    def test_legacy_and_confirmation_for_reopened_registration(self):
        program = create_partner_program(
            datetime_registration_ends=timezone.now() - timedelta(days=1)
        )
        program.managers.add(self.manager)
        self.assertEqual(self.public.get(f"/programs/{program.id}/").status_code, 200)
        changes = {"datetime_registration_ends": timezone.now() + timedelta(days=1)}
        response = self.patch_settings(program, "dates", **changes)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "reopen_confirmation_required")
        self.assertEqual(
            self.patch_settings(
                program, "dates", **changes, confirm_reopen=True
            ).status_code,
            200,
        )

    def test_existing_program_can_display_custom_branding(self):
        program = create_partner_program()
        program.managers.add(self.manager)
        branding = {
            "mobile_cover_image_address": "https://example.com/cover.jpg",
            "landing_url": "https://example.com/program/",
            "image_framing": {
                key: {"x": 45, "y": 50, "zoom": 1}
                for key in ("cover", "mobile_cover", "logo")
            },
        }
        self.assertEqual(self.patch_settings(program, "basic", **branding).status_code, 200)
        detail = self.public.get(f"/programs/{program.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual({key: detail.data[key] for key in branding}, branding)


@override_settings(NEXTGEN_SURFACE_ENABLED=False, PROGRAM_SOLUTIONS_ENABLED=True)
class SolutionLaunchIntegrationTests(TestCase):
    def test_case_template_updates_launch_without_using_legacy_form(self):
        manager = create_user(is_active=True)
        manager.user_permissions.add(Permission.objects.get(codename="add_partnerprogram"))
        client = APIClient()
        client.force_authenticate(manager)
        created = client.post(
            "/programs/drafts/",
            {"name": "Проверка заявок", "format": "case_championship", "idempotency_key": str(uuid4())},
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["solution_storage_mode"], "solution")
        prefix = f"/programs/{created.data['id']}"
        self.assertEqual(client.get(prefix + "/").data["solution_storage_mode"], "solution")
        launch = prefix + "/management/launch/"
        legacy = prefix + "/management/project-form/"
        new = prefix + "/management/solution-form/"
        self.assertIn("cases", {row["code"] for row in client.get(launch).data["blockers"]})
        self.assertEqual(client.get(legacy).status_code, 409)
        self.assertEqual(client.get(new).status_code, 200)
        fields = [
            {
                "id": None, "purpose": "case", "type": "select", "label": "Кейс",
                "help_text": "", "position": 0, "required": True, "options": ["Город"],
                "validation": {
                    "min_length": None, "max_length": None, "minimum": None,
                    "maximum": None, "allowed_extensions": [], "max_file_size_bytes": None,
                },
            }
        ]
        saved = client.put(new, {
            "expected_revision": client.get(new).data["form"]["revision"],
            "template": "case_championship", "fields": fields,
        }, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertNotIn("cases", {row["code"] for row in client.get(launch).data["blockers"]})
        preview = client.get(prefix + "/management/preview/")
        self.assertEqual(preview.data["preview_widget"]["storage_mode"], "solution")
        self.assertIsNone(preview.data["preview_widget"]["participant"]["application"])
        outsider = APIClient()
        self.assertEqual(outsider.get(prefix + "/").status_code, 404)
        self.assertNotEqual(outsider.get(new).status_code, 200)
