"""Production workflow from a private program draft to a submitted project."""

from datetime import timedelta
from uuid import uuid4

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from files.models import UserFile
from partner_programs.models import PartnerProgram, PartnerProgramProject
from partner_programs.tests.helpers import create_user, project_apply_payload


@override_settings(NEXTGEN_SURFACE_ENABLED=False, PROGRAM_SOLUTIONS_ENABLED=False)
class ProjectTeamLimitsLaunchTests(TestCase):
    def setUp(self):
        self.manager = create_user(is_active=True, is_staff=True, is_superuser=True)
        self.client.force_login(self.manager)
        self.organizer = APIClient()
        self.organizer.force_authenticate(self.manager)
        self.participant = APIClient()
        self.public = APIClient()
        self.leader = create_user(is_active=True)
        self.member = create_user(is_active=True)
        self.extra = create_user(is_active=True)

    def test_publish_register_invite_and_submit_existing_project_flow(self):
        created = self.organizer.post(
            "/programs/drafts/",
            {"name": "Проверка команды", "format": "case_championship", "idempotency_key": str(uuid4())},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        program = PartnerProgram.objects.get(pk=created.data["id"])
        self.assertIsNone(program.legacy_team_min_size)
        self.assertIsNone(program.legacy_team_max_size)
        self.assertTrue(program.fields.get(field_type="file").is_required)
        base = f"/programs/{program.pk}"
        settings = base + "/management/settings/"
        admin_launch = "admin:partner_programs_partnerprogram_launch"

        bad_range = self.organizer.patch(
            settings + "basic/",
            {
                "expected_updated_at": program.datetime_updated.isoformat(),
                "legacy_team_min_size": 5,
                "legacy_team_max_size": 2,
            },
            format="json",
        )
        self.assertEqual(bad_range.status_code, 400, bad_range.data)
        self.assertIn("legacy_team_max_size", bad_range.data)
        admin_basic = reverse(admin_launch + "_settings", args=[program.pk, "basic"])
        settings_body = {
            "expected_updated_at": program.datetime_updated.isoformat(),
            "name": program.name,
            "description": "Описание проекта для конкурсной программы",
            "legacy_team_min_size": 2,
            "legacy_team_max_size": 2,
        }
        self.assertContains(
            self.client.post(admin_basic, {**settings_body, "legacy_team_min_size": 3}),
            "Максимум участников не может быть меньше минимума.",
            status_code=400,
        )
        self.assertRedirects(
            self.client.post(admin_basic, settings_body),
            reverse(admin_launch, args=[program.pk]),
        )
        overview = self.organizer.get(base + "/management/")
        self.assertEqual(overview.data["legacy_team_min_size"], 2)
        self.assertEqual(overview.data["legacy_team_max_size"], 2)
        program.refresh_from_db()
        now = timezone.now()
        dates = self.organizer.patch(
            settings + "dates/",
            {
                "expected_updated_at": program.datetime_updated.isoformat(),
                "datetime_started": now.isoformat(),
                "datetime_registration_ends": (now + timedelta(days=1)).isoformat(),
                "datetime_finished": (now + timedelta(days=2)).isoformat(),
            },
            format="json",
        )
        self.assertEqual(dates.status_code, 200, dates.data)
        program.refresh_from_db()
        admin_cases = reverse(admin_launch + "_settings", args=[program.pk, "cases"])
        self.assertContains(
            self.client.get(reverse(admin_launch, args=[program.pk])), admin_cases + "#id_options"
        )
        self.assertRedirects(
            self.client.post(
                admin_cases,
                {
                    "options": "Первый кейс",
                    "expected_updated_at": program.datetime_updated.isoformat(),
                    "next": "materials",
                },
            ),
            reverse("admin:program_materials", args=[program.pk]),
        )
        self.assertEqual(self.public.get(base + "/registration/").status_code, 404)
        field_id = "f" + "1" * 32
        registration = self.organizer.post(
            base + "/management/registration/publish/",
            {
                "revision": 0,
                "draft": {"mode": "native", "fields": [{
                    "id": field_id, "label": "Город", "type": "text",
                    "required": True, "source": "own", "options": [],
                    "help_text": "", "allow_other": False,
                }]},
            },
            format="json",
        )
        self.assertEqual(registration.status_code, 200, registration.data)
        revision = self.organizer.get(base + "/management/launch/").data["revision"]
        publish = self.organizer.post(
            base + "/management/publish/", {"revision": revision}, format="json"
        )
        self.assertEqual(publish.status_code, 200, publish.data)
        self.assertEqual(self.public.get(base + "/registration/").status_code, 200)
        for user in (self.leader, self.member, self.extra):
            self.participant.force_authenticate(user)
            enrolled = self.participant.post(
                base + "/registration/",
                {"version": 1, "answers": {field_id: "Москва"}},
                format="json",
            )
            self.assertEqual(enrolled.status_code, 200, enrolled.data)

        self.participant.force_authenticate(self.leader)
        presentation = UserFile.objects.create(
            user=self.leader,
            link="https://files.example.test/presentation.pdf",
            name="Презентация",
            extension="pdf",
            mime_type="application/pdf",
        )
        field_values = {"case": "Первый кейс", "project_presentation": presentation.link}
        values = [
            {"field_id": field.pk, "value_text": field_values.get(field.name, "Проект")}
            for field in program.fields.filter(is_required=True)
        ]
        apply = self.participant.post(
            base + "/projects/apply/", project_apply_payload(program_field_values=values),
            format="json",
        )
        self.assertEqual(apply.status_code, 201, apply.data)
        link = PartnerProgramProject.objects.get(pk=apply.data["program_link_id"])
        self.assertTrue(link.project.draft)
        submit_url = f"/programs/partner-program-projects/{link.pk}/submit/"
        blocked = self.participant.post(submit_url)
        self.assertEqual(blocked.status_code, 400, blocked.data)
        self.assertIn("не меньше 2", blocked.data["detail"])
        link.refresh_from_db()
        self.assertFalse(link.submitted)

        invite = self.participant.post(
            "/invites/", {"project": link.project_id, "user": self.member.pk}, format="json"
        )
        self.assertEqual(invite.status_code, 201, invite.data)
        over_limit = self.participant.post(
            "/invites/", {"project": link.project_id, "user": self.extra.pk}, format="json"
        )
        self.assertEqual(over_limit.status_code, 400, over_limit.data)
        self.assertIn("не больше 2", str(over_limit.data["user"]))
        self.participant.force_authenticate(self.member)
        self.assertEqual(self.participant.post(f"/invites/{invite.data['id']}/accept/").status_code, 200)
        self.participant.force_authenticate(self.leader)

        self.assertEqual(self.participant.patch(
            f"/projects/{link.project_id}/", {"draft": False}, format="json"
        ).status_code, 200)
        program.refresh_from_db()
        preview_url = base + f"/management/projects/{link.pk}/submit/preview/"
        ready = self.organizer.get(preview_url)
        self.assertEqual(ready.status_code, 200, ready.data)
        self.assertEqual(ready.data["team_size"], 2)
        self.assertTrue(ready.data["team_eligible"], ready.data)
        submitted = self.participant.post(submit_url)
        self.assertEqual(submitted.status_code, 200, submitted.data)
        link.refresh_from_db()
        self.assertTrue(link.submitted)
        self.assertEqual(link.field_values.get(field__name="case").value_text, "Первый кейс")
