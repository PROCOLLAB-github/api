from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from project_rates.criteria_policy import revision
from project_rates.models import ProjectExpertAssignment, ProjectScore
from project_rates.tests.helpers import (
    create_rate_program,
    create_rate_project,
    create_rate_user,
    link_project_to_program,
)
from project_rates.workspace import workspace_data


class ProductionEvaluationFlowTests(APITestCase):
    def setUp(self):
        self.organizer = create_rate_user(prefix="evaluation-organizer")
        self.organizer.is_staff = True
        self.organizer.save(update_fields=["is_staff"])
        self.expert = create_rate_user(prefix="evaluation-invitee")
        self.program = create_rate_program(is_competitive=True, max_project_rates=1)
        self.program.managers.add(self.organizer)
        self.project = create_rate_project(name="Проверочная работа")
        self.link = link_project_to_program(self.program, self.project)
        self.link.submitted = True
        self.link.datetime_submitted = timezone.now()
        self.link.save(update_fields=["submitted", "datetime_submitted"])
        self.admin_client = Client()
        self.admin_client.force_login(self.organizer)

    def program_url(self, name):
        return reverse(f"partner_programs:management-{name}", args=[self.program.pk])

    def admin_url(self, name):
        return reverse(f"admin:program_evaluation_{name}", args=[self.program.pk])

    @patch("project_rates.services.send_email.delay")
    @patch("project_rates.tasks.send_expert_invitation.delay")
    def test_shared_flow_preserves_zero_false_and_scored_assignment(
        self, invite_email, rated_email
    ):
        self.client.force_authenticate(self.organizer)
        definitions = self.client.get(self.program_url("criteria")).data
        criteria = [
            {"type": "int", "name": "Точность", "min_value": 0, "max_value": 10},
            {
                "type": "bool",
                "name": "Условие выполнено",
                "min_value": None,
                "max_value": None,
            },
        ]
        changed = self.client.put(
            self.program_url("criteria"),
            {
                "expected_updated_at": definitions["updated_at"],
                "expected_revision": definitions["revision"],
                "criteria": criteria,
            },
            format="json",
        )
        self.assertEqual(changed.status_code, 200, changed.data)
        self.assertContains(self.admin_client.get(self.admin_url("criteria")), "Точность")

        with self.captureOnCommitCallbacks(execute=True):
            response = self.admin_client.post(
                self.admin_url("experts"),
                {
                    "action": "invite",
                    "email": self.expert.email,
                },
            )
        self.assertEqual(response.status_code, 302)
        invite_email.assert_called_once()
        _invitation_id, token = invite_email.call_args.args
        self.client.force_authenticate(self.expert)
        accepted = self.client.post(
            f"/evaluation/invitations/{token}/accept/", format="json"
        )
        self.assertEqual(accepted.status_code, 200)
        profile = self.client.get("/auth/users/current/")
        self.assertTrue(profile.data["has_evaluation_access"])

        expert_id = self.expert.expert.pk
        assignment = self.admin_client.post(
            self.admin_url("experts"),
            {
                "action": "assign",
                "project_id": self.project.pk,
                "expert_id": [expert_id],
                "revision": workspace_data(self.program)["revision"],
            },
        )
        self.assertEqual(assignment.status_code, 302)
        self.assertTrue(
            ProjectExpertAssignment.objects.filter(
                project=self.project, expert_id=expert_id
            ).exists()
        )
        cabinet = self.client.get(
            "/evaluation/programs/?include=projects&status=pending"
        ).data
        self.assertEqual(cabinet["projects"]["results"][0]["project_id"], self.project.pk)

        rating_list = f"/rate-project/{self.program.pk}?assigned_only=1&project_id={self.project.pk}"
        detail = self.client.get(rating_list).data["results"][0]
        self.assertTrue(detail["can_rate"])
        self.assertEqual(detail["program_link_id"], self.link.pk)
        self.assertEqual(detail["criteria_revision"], revision(self.program))
        scores = [
            {"criterion_id": row["id"], "value": value}
            for row, value in zip(detail["criterias"], ("0", "False"))
        ]
        rated_email.side_effect = RuntimeError("Тестовый сбой очереди уведомлений")
        with self.captureOnCommitCallbacks(execute=True):
            rated = self.client.post(
                f"/rate-project/rate/{self.project.pk}",
                {"expected_revision": detail["criteria_revision"], "scores": scores},
                format="json",
            )
        rated_email.assert_called_once()
        self.assertEqual(rated.status_code, 201, rated.data)
        self.assertCountEqual(
            ProjectScore.objects.values_list("value", flat=True), ["0", "False"]
        )
        self.assertTrue(self.client.get(rating_list).data["results"][0]["scored"])
        self.program.refresh_from_db()
        self.assertIsNotNone(self.program.evaluation_criteria_locked_at)
        self.assertFalse(self.program.is_distributed_evaluation)

        protected = self.admin_client.post(
            self.admin_url("experts"),
            {
                "action": "assign",
                "project_id": self.project.pk,
                "revision": workspace_data(self.program)["revision"],
            },
        )
        self.assertContains(protected, "сохраненной оценкой", status_code=409)
        self.client.force_authenticate(self.organizer)
        results = self.client.get(self.program_url("results")).data
        result = results["groups"][0]["projects"][0]
        self.assertEqual(result["id"], self.link.pk)
        self.assertEqual(result["completed"], 1)
        self.assertEqual(result["score"], 0)
        self.assertContains(
            self.admin_client.get(self.admin_url("results")), self.project.name
        )
        self.assertCountEqual(
            ProjectScore.objects.values_list("value", flat=True), ["0", "False"]
        )
