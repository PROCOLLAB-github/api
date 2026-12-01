from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from partner_programs.models import Application, Evaluation, EvaluationScore, Submission
from project_rates.models import ProjectScore
from project_rates.tests.helpers import (
    create_rate_criteria,
    create_rate_expert,
    create_rate_program,
    create_rate_project,
    create_rate_user,
    link_project_to_program,
)


class ManagementCriteriaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.program = create_rate_program()
        cls.manager = create_rate_user()
        cls.manager.is_staff = True
        cls.manager.save(update_fields=["is_staff"])
        cls.program.managers.add(cls.manager)
        cls.expert = create_rate_expert(program=cls.program)
        cls.project = create_rate_project()
        link_project_to_program(cls.program, cls.project)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.client.force_login(self.manager)
        self.url = reverse("partner_programs:management-criteria", args=[self.program.pk])
        self.admin_url = reverse(
            "admin:program_evaluation_criteria", args=[self.program.pk]
        )

    def payload(self):
        snapshot = self.api.get(self.url).data
        return {
            "expected_updated_at": snapshot["updated_at"],
            "expected_revision": snapshot["revision"],
            "criteria": snapshot["criteria"],
        }

    def admin_revision(self):
        page = self.client.get(self.admin_url)
        self.assertEqual(page.status_code, 200)
        return {
            name: page.context[name]
            for name in ("expected_updated_at", "expected_revision", "expected_version")
        }

    def criterion(self, **overrides):
        return {
            "name": "Качество решения",
            "description": "Обоснованность",
            "type": "int",
            "min_value": 0,
            "max_value": 10,
            **overrides,
        }

    def test_api_round_trip_preserves_legacy_float_and_rejects_stale_revision(self):
        legacy = create_rate_criteria(self.program, type="float", min_value=0.1)
        data = self.payload()
        data["criteria"].extend(
            [
                self.criterion(),
                self.criterion(type="bool", min_value=None, max_value=None),
                self.criterion(type="str", min_value=None, max_value=None),
            ]
        )
        response = self.api.put(self.url, data, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["locked"])
        self.assertTrue(any(row["id"] == legacy.pk for row in response.data["criteria"]))
        self.assertEqual(self.api.put(self.url, data, format="json").status_code, 409)
        legacy.refresh_from_db()
        self.assertEqual(legacy.min_value, 0.1)

    def test_validation_and_foreign_ids_leave_criteria_unchanged(self):
        foreign = create_rate_criteria(create_rate_program())
        initial = self.payload()
        for invalid in (
            self.criterion(name=" "),
            self.criterion(max_value=-1),
            self.criterion(min_value=0.5),
            self.criterion(max_value=None),
            self.criterion(type="float"),
            self.criterion(id=foreign.pk),
        ):
            with self.subTest(invalid=invalid):
                response = self.api.put(
                    self.url,
                    {**initial, "criteria": [self.criterion(), invalid]},
                    format="json",
                )
                self.assertEqual(response.status_code, 400, response.data)
                self.assertEqual(self.payload(), initial)

    def test_admin_add_edit_delete_and_stale_version(self):
        create = {**self.admin_revision(), "action": "save", **self.criterion()}
        response = self.client.post(self.admin_url, create)
        self.assertRedirects(response, self.admin_url)
        criterion = self.program.criterias.get(name=create["name"])
        edit = {
            **self.admin_revision(),
            "action": "save",
            "criterion_id": criterion.pk,
            **self.criterion(max_value=5),
        }
        response = self.client.post(
            self.admin_url, {**edit, "expected_version": create["expected_version"]}
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Настройки изменены", status_code=409)
        self.assertRedirects(self.client.post(self.admin_url, edit), self.admin_url)
        criterion.refresh_from_db()
        self.assertEqual(criterion.max_value, 5)
        remove = {
            **self.admin_revision(),
            "action": "delete",
            "criterion_id": criterion.pk,
        }
        self.assertRedirects(self.client.post(self.admin_url, remove), self.admin_url)
        self.assertFalse(self.program.criterias.filter(pk=criterion.pk).exists())

    def test_zero_score_freezes_api_and_admin_after_score_deletion(self):
        criterion = create_rate_criteria(self.program, min_value=0, max_value=10)
        old = self.admin_revision()
        score = ProjectScore.objects.create(
            criteria=criterion, project=self.project, user=self.expert, value="0"
        )
        score.delete()
        self.assertTrue(self.api.get(self.url).data["locked"])
        response = self.api.put(self.url, self.payload(), format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "criteria_locked")
        self.assertContains(self.client.get(self.admin_url), "только для просмотра")
        response = self.client.post(
            self.admin_url, {**old, "action": "delete", "criterion_id": criterion.pk}
        )
        self.assertEqual(response.status_code, 409)
        criterion.refresh_from_db()

    def test_nextgen_scores_protect_shared_criteria_from_removal(self):
        criterion = create_rate_criteria(self.program, min_value=0, max_value=10)
        application = Application.objects.create(
            program=self.program,
            user=self.manager,
            created_by=self.manager,
        )
        submission = Submission.objects.create(
            application=application,
            program=self.program,
            submitted_by=self.manager,
            title="Историческое решение",
        )
        evaluation = Evaluation.objects.create(
            submission=submission, expert=self.expert.expert
        )
        score = EvaluationScore.objects.create(
            evaluation=evaluation,
            criterion=criterion,
            value=Decimal("3"),
        )
        response = self.api.put(
            self.url, {**self.payload(), "criteria": []}, format="json"
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "criteria_locked")
        score.refresh_from_db()
        self.assertEqual(score.criterion_id, criterion.pk)
        self.assertContains(self.client.get(self.admin_url), "только для просмотра")
        score.delete()
        response = self.api.put(
            self.url, {**self.payload(), "criteria": []}, format="json"
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "criteria_locked")
        self.assertContains(self.client.get(self.admin_url), "только для просмотра")

    def test_other_program_staff_cannot_read_or_write(self):
        other = create_rate_user()
        other.is_staff = True
        other.save(update_fields=["is_staff"])
        self.client.force_login(other)
        self.api.force_authenticate(other)
        for client, url in ((self.client, self.admin_url), (self.api, self.url)):
            self.assertEqual(client.get(url).status_code, 403)
        self.assertEqual(self.client.post(self.admin_url).status_code, 403)
        self.assertEqual(self.api.put(self.url, {}, format="json").status_code, 403)
