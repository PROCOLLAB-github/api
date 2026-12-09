from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_member,
    create_program_project,
    create_user,
)
from project_rates.models import ProjectExpertAssignment, ProjectScore
from project_rates.tests.helpers import create_rate_criteria, create_rate_expert


class ManualProjectSubmissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        cls.manager = create_user(is_staff=True, is_active=True)
        cls.outside = create_user(is_staff=True, is_active=True)
        cls.program = create_partner_program(
            is_competitive=True,
            datetime_project_submission_ends=now - timedelta(hours=1),
            datetime_registration_ends=now - timedelta(days=1),
            datetime_finished=now + timedelta(days=2),
        )
        cls.program.managers.add(cls.manager)
        cls.link = create_program_project(cls.program)
        cls.leader = cls.link.project.leader
        create_program_member(cls.program, user=cls.leader)
        cls.other_program = create_partner_program(is_competitive=True)
        cls.other_link = create_program_project(cls.other_program, project=cls.link.project)
        cls.field = create_program_field(cls.program, label="Описание проекта", is_required=True)
        cls.case = create_program_field(
            cls.program,
            name="case",
            field_type="select",
            is_required=True,
            show_filter=True,
            options=["Город"],
        )
        cls.answer = PartnerProgramFieldValue.objects.create(
            program_project=cls.link,
            field=cls.field,
            value_text="Готовый проект",
        )
        PartnerProgramFieldValue.objects.create(
            program_project=cls.link, field=cls.case, value_text="Город"
        )
        expert = create_rate_expert(program=cls.program)
        criterion = create_rate_criteria(cls.program, min_value=0, max_value=10)
        ProjectScore.objects.create(
            project=cls.link.project, user=expert, criteria=criterion, value="7"
        )
        ProjectExpertAssignment.objects.create(
            partner_program=cls.program, project=cls.link.project, expert=expert.expert
        )

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.url = f"/programs/{self.program.pk}/management/projects/{self.link.pk}/submit/"
        self.admin_url = reverse(
            "admin:program_project_manual_submission", args=[self.program.pk, self.link.pk]
        )

    def preview(self):
        response = self.api.get(self.url + "preview/")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def apply(self, token):
        return self.api.post(self.url + "apply/", {"preview_token": token}, format="json")

    def test_late_submit_preserves_answers_scores_assignments_and_other_program_and_is_idempotent(
        self,
    ):
        original_answers = list(self.link.field_values.order_by("pk").values())
        original_scores = list(ProjectScore.objects.order_by("pk").values())
        original_assignments = list(ProjectExpertAssignment.objects.order_by("pk").values())
        self.api.force_authenticate(self.leader)
        participant = self.api.post(f"/programs/partner-program-projects/{self.link.pk}/submit/")
        self.assertEqual(participant.status_code, 400, participant.data)
        self.api.force_authenticate(self.manager)
        preview = self.preview()
        self.assertTrue(preview["can_submit"])
        self.assertTrue(preview["after_deadline"])
        self.assertTrue(preview["team_eligible"])
        self.assertEqual(preview["team_size"], 1)
        self.assertEqual(preview["deadline"], self.program.datetime_project_submission_ends)
        self.assertEqual(
            preview["required_fields"],
            [
                {"label": "Описание проекта", "ready": True},
                {"label": self.case.label, "ready": True},
            ],
        )
        self.link.refresh_from_db()
        self.assertFalse(self.link.submitted)
        applied = self.apply(preview["preview_token"])
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertFalse(applied.data["already_submitted"])
        self.link.refresh_from_db()
        submitted_at = self.link.datetime_submitted
        self.assertIsNotNone(submitted_at)
        retry = self.apply(preview["preview_token"])
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertTrue(retry.data["already_submitted"])
        self.link.refresh_from_db()
        self.other_link.refresh_from_db()
        self.assertTrue(self.link.submitted)
        self.assertEqual(self.link.datetime_submitted, submitted_at)
        self.assertFalse(self.other_link.submitted)
        self.assertEqual(list(self.link.field_values.order_by("pk").values()), original_answers)
        self.assertEqual(list(ProjectScore.objects.order_by("pk").values()), original_scores)
        self.assertEqual(
            list(ProjectExpertAssignment.objects.order_by("pk").values()), original_assignments
        )

    def test_checks_missing_required_fields_and_membership_and_rejects_stale_preview(self):
        initial = self.preview()
        self.answer.value_text = "Уточнённые материалы"
        self.answer.save()
        self.assertEqual(self.apply(initial["preview_token"]).status_code, 409)
        self.link.refresh_from_db()
        self.assertFalse(self.link.submitted)
        self.answer.delete()
        self.program.users.remove(self.leader)
        preview = self.preview()
        self.assertFalse(preview["team_eligible"])
        self.assertFalse(preview["can_submit"])
        self.assertIsNone(preview["preview_token"])
        self.assertIn("Заполните поле «Описание проекта».", preview["errors"])
        self.assertTrue(any("зарегистрирован" in error for error in preview["errors"]))
        self.assertFalse(preview["required_fields"][0]["ready"])

    def test_another_team_blocks_submission_while_program_is_active(self):
        self.link.project.leader = self.outside
        self.link.project.save(update_fields=["leader"])
        create_program_member(self.program, user=self.outside)
        other = create_program_project(self.program)
        other.project.leader = self.outside
        other.project.save(update_fields=["leader"])
        preview = self.preview()
        self.assertFalse(preview["team_eligible"])
        self.assertFalse(preview["can_submit"])
        self.assertTrue(any("другой команде" in error for error in preview["errors"]))

    def test_scope_and_permissions_in_both_editors(self):
        foreign = (
            f"/programs/{self.program.pk}/management/projects/{self.other_link.pk}/submit/preview/"
        )
        self.assertEqual(self.api.get(foreign).status_code, 404)
        self.api.force_authenticate(self.outside)
        self.client.force_login(self.outside)
        self.assertEqual(self.api.get(self.url + "preview/").status_code, 403)
        self.assertEqual(self.client.get(self.admin_url).status_code, 403)

    def test_admin_requires_csrf_shows_expired_deadline_and_submits(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.manager)
        preview = client.get(self.admin_url)
        self.assertContains(preview, "Срок сдачи истёк")
        self.assertContains(preview, "Описание проекта — готово")
        self.assertContains(preview, "Состав подходит")
        token = preview.context["preview"]["preview_token"]
        self.assertEqual(client.post(self.admin_url, {"preview_token": token}).status_code, 403)
        applied = client.post(
            self.admin_url,
            {"preview_token": token, "csrfmiddlewaretoken": client.cookies["csrftoken"].value},
        )
        self.assertEqual(applied.status_code, 302)
        self.assertTrue(self.preview()["submitted"])
