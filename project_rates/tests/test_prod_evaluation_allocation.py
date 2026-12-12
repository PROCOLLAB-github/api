from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from project_rates.criteria_policy import revision as criteria_revision
from project_rates.models import ProjectExpertAssignment, ProjectScore
from project_rates.tests.helpers import (
    create_rate_criteria,
    create_rate_expert,
    create_rate_program,
    create_rate_project,
    create_rate_user,
    link_project_to_program,
)


class ProductionEvaluationAllocationTests(TestCase):
    def setUp(self):
        self.program = create_rate_program(is_competitive=True, max_project_rates=2)
        self.manager = create_rate_user(prefix="allocation-manager")
        self.manager.is_staff = True
        self.manager.save(update_fields=["is_staff"])
        self.program.managers.add(self.manager)
        self.first = create_rate_expert(program=self.program)
        self.second = create_rate_expert(program=self.program)
        self.first_id = self.first.expert.pk
        self.second_id = self.second.expert.pk
        self.project = self.add_project()
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.management = f"/programs/{self.program.pk}/management/"

    def add_project(self, *, submitted=True, **details):
        project = create_rate_project(**details)
        link = link_project_to_program(self.program, project)
        if submitted:
            link.submitted = True
            link.save(update_fields=["submitted"])
        return project

    def preview(self, **payload):
        return self.api.post(
            self.management + "expert-allocation/",
            {"expert_ids": [self.first_id, self.second_id], **payload},
            format="json",
        )

    def apply(self, token):
        return self.api.post(
            self.management + "expert-allocation/apply/",
            {"plan_token": token},
            format="json",
        )

    def assign(self, expert):
        return ProjectExpertAssignment.objects.create(
            project=self.project, partner_program=self.program, expert=expert.expert
        )

    def test_preview_is_read_only_and_apply_preserves_existing_scores_and_mode(self):
        assignment = self.assign(self.first)
        criterion = create_rate_criteria(self.program)
        existing_score = ProjectScore.objects.create(
            criteria=criterion, project=self.project, user=self.first, value="7"
        )
        self.add_project(submitted=False)
        draft = self.add_project(draft=True)

        first = self.preview(seed=42)
        second = self.preview(seed=42)
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(second.status_code, 200, second.data)
        self.assertEqual(first.data["assignments"], second.data["assignments"])
        self.assertEqual(first.data["load"], second.data["load"])
        self.assertEqual(
            [row["project_id"] for row in first.data["unavailable_projects"]], [draft.pk]
        )
        self.assertEqual(
            [(row["project_id"], row["expert_id"]) for row in first.data["assignments"]],
            [(self.project.pk, self.second_id)],
        )
        self.assertEqual(
            list(self.program.project_expert_assignments.all()), [assignment]
        )
        token = first.data["plan_token"]
        applied = self.apply(token)
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(self.program.project_expert_assignments.count(), 2)
        self.assertTrue(
            self.program.project_expert_assignments.filter(pk=assignment.pk).exists()
        )
        self.assertEqual(ProjectScore.objects.get(pk=existing_score.pk).value, "7")
        self.program.refresh_from_db()
        self.assertFalse(self.program.is_distributed_evaluation)
        self.assertIsNone(self.program.required_evaluators)
        replay = self.apply(token)
        self.assertEqual(replay.status_code, 409, replay.data)
        self.assertEqual(replay.data["code"], "stale_assignments")
        self.assertEqual(self.program.project_expert_assignments.count(), 2)

    def test_new_score_invalidates_pending_allocation(self):
        assignment = self.assign(self.first)
        criterion = create_rate_criteria(self.program)
        preview = self.preview()
        self.assertEqual(preview.status_code, 200, preview.data)
        score = ProjectScore.objects.create(
            criteria=criterion, project=self.project, user=self.first, value="9"
        )
        stale = self.apply(preview.data["plan_token"])
        self.assertEqual(stale.status_code, 409, stale.data)
        self.assertEqual(stale.data["code"], "stale_assignments")
        self.assertEqual(
            list(self.program.project_expert_assignments.all()), [assignment]
        )
        self.assertEqual(ProjectScore.objects.get(pk=score.pk).value, "9")

    def test_foreign_manager_and_foreign_plan_cannot_apply(self):
        preview = self.preview()
        self.assertEqual(preview.status_code, 200, preview.data)
        token = preview.data["plan_token"]
        outsider = create_rate_user(prefix="allocation-outsider")
        self.api.force_authenticate(outsider)
        self.assertEqual(self.preview().status_code, 403)
        self.assertEqual(self.apply(token).status_code, 403)
        self.assertEqual(
            self.api.post(
                self.management + "evaluators/", {"required_evaluators": 1}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.api.put(
                self.management + "evaluators/",
                {"required_evaluators": 1, "revision": preview.data["revision"]},
                format="json",
            ).status_code,
            403,
        )
        self.api.force_authenticate(self.manager)
        foreign = create_rate_program()
        foreign.managers.add(self.manager)
        response = self.api.post(
            f"/programs/{foreign.pk}/management/expert-allocation/apply/",
            {"plan_token": token},
        )
        self.assertEqual(response.status_code, 400, response.data)
        stale = self.apply(token + "bad")
        self.assertEqual(stale.status_code, 409, stale.data)
        self.assertEqual(stale.data["code"], "stale_plan")
        self.assertFalse(ProjectExpertAssignment.objects.exists())

    def test_quota_preview_and_save_invalidate_plan_without_removing_surplus(self):
        assignment = self.assign(self.first)
        self.assign(self.second)
        criterion = create_rate_criteria(self.program)
        score = ProjectScore.objects.create(
            criteria=criterion, project=self.project, user=self.first, value="8"
        )
        pending = self.add_project()
        plan = self.preview(project_ids=[pending.pk])
        self.assertEqual(plan.status_code, 200, plan.data)
        url = self.management + "evaluators/"
        preview = self.api.post(url, {"required_evaluators": 1}, format="json")
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertNotIn("max_project_rates_after", preview.data)
        self.assertEqual(preview.data["submitted_projects"], 2)
        self.assertEqual(preview.data["surplus_assignments"], 1)
        self.assertEqual(preview.data["missing_assignments"], 1)
        self.assertEqual(preview.data["ready_before"], 0)
        self.assertEqual(preview.data["ready_after"], 1)
        self.program.refresh_from_db()
        self.assertIsNone(self.program.required_evaluators)
        data = {"required_evaluators": 1, "revision": preview.data["revision"]}
        saved = self.api.put(url, data, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data["required_evaluators"], 1)
        stale = self.apply(plan.data["plan_token"])
        self.assertEqual(stale.status_code, 409, stale.data)
        self.assertEqual(stale.data["code"], "stale_assignments")
        self.assertEqual(self.api.put(url, data, format="json").status_code, 409)
        self.assertEqual(self.program.project_expert_assignments.count(), 2)
        self.assertTrue(
            self.program.project_expert_assignments.filter(pk=assignment.pk).exists()
        )
        self.assertEqual(ProjectScore.objects.get(pk=score.pk).value, "8")
        next_plan = self.preview(project_ids=[pending.pk])
        self.assertEqual(len(next_plan.data["assignments"]), 1)
        self.assertEqual(self.apply(next_plan.data["plan_token"]).status_code, 200)
        self.program.refresh_from_db()
        self.assertFalse(self.program.is_distributed_evaluation)
        self.assertEqual(self.program.required_evaluators, 1)
        self.assertEqual(self.program.max_project_rates, 2)

    @patch("project_rates.services.send_email.delay")
    def test_raising_quota_raises_a_finite_scoring_cap_and_third_expert_can_score(
        self, _mail
    ):
        self.assign(self.first)
        self.assign(self.second)
        third = create_rate_expert(program=self.program)
        criterion = create_rate_criteria(self.program)
        for expert in [self.first, self.second]:
            ProjectScore.objects.create(
                criteria=criterion, project=self.project, user=expert, value="7"
            )

        url = self.management + "evaluators/"
        preview = self.api.post(url, {"required_evaluators": 3}, format="json")
        self.assertEqual(preview.data["max_project_rates_after"], 3)
        self.program.refresh_from_db()
        self.assertEqual(self.program.max_project_rates, 2)

        saved = self.api.put(
            url,
            {"required_evaluators": 3, "revision": preview.data["revision"]},
            format="json",
        )
        self.assertEqual(saved.status_code, 200, saved.data)
        self.program.refresh_from_db()
        self.assertEqual(self.program.max_project_rates, 3)
        self.assertFalse(self.program.is_distributed_evaluation)
        plan = self.preview(expert_ids=[self.first_id, self.second_id, third.expert.pk])
        self.assertEqual(self.apply(plan.data["plan_token"]).status_code, 200)

        self.api.force_authenticate(third)
        score = self.api.post(
            f"/rate-project/rate/{self.project.pk}",
            {
                "expected_revision": criteria_revision(self.program),
                "scores": [{"criterion_id": criterion.pk, "value": "9"}],
            },
            format="json",
        )
        self.assertEqual(score.status_code, 201, score.data)
        self.assertEqual(
            ProjectScore.objects.get(
                criteria=criterion, user=third, project=self.project
            ).value,
            "9",
        )

    def test_quota_preview_rejects_an_independently_changed_scoring_cap(self):
        url = self.management + "evaluators/"
        preview = self.api.post(url, {"required_evaluators": 3}, format="json")
        self.program.max_project_rates = 4
        self.program.save(update_fields=["max_project_rates"])
        stale = self.api.put(
            url,
            {"required_evaluators": 3, "revision": preview.data["revision"]},
            format="json",
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["code"], "stale_assignments")
        self.program.refresh_from_db()
        self.assertIsNone(self.program.required_evaluators)
        self.assertEqual(self.program.max_project_rates, 4)

    def test_quota_save_keeps_an_unlimited_scoring_cap(self):
        url = self.management + "evaluators/"
        for limit in [None, 0]:
            with self.subTest(limit=limit):
                self.program.required_evaluators = None
                self.program.max_project_rates = limit
                self.program.save(
                    update_fields=["required_evaluators", "max_project_rates"]
                )
                preview = self.api.post(url, {"required_evaluators": 3}, format="json")
                self.assertNotIn("max_project_rates_after", preview.data)
                saved = self.api.put(
                    url,
                    {"required_evaluators": 3, "revision": preview.data["revision"]},
                    format="json",
                )
                self.assertEqual(saved.status_code, 200, saved.data)
                self.program.refresh_from_db()
                self.assertEqual(self.program.max_project_rates, limit)
                self.assertEqual(self.program.required_evaluators, 3)

    def test_own_team_shortage_blocks_apply_and_reroll_can_find_distinct_candidate(self):
        owned = self.add_project(leader=self.first)
        preview = self.preview(project_ids=[owned.pk])
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(
            [row["expert_id"] for row in preview.data["assignments"]], [self.second_id]
        )
        self.assertEqual(preview.data["shortages"][0]["missing"], 1)
        denied = self.apply(preview.data["plan_token"])
        self.assertEqual(denied.status_code, 409, denied.data)
        self.assertEqual(denied.data["code"], "expert_shortage")
        self.assertFalse(ProjectExpertAssignment.objects.exists())

        self.program.required_evaluators = 1
        self.program.save(update_fields=["required_evaluators"])
        another = self.add_project()
        scope = {"project_ids": [self.project.pk, another.pk]}
        plan = self.preview(**scope)
        self.assertTrue(plan.data["can_reroll"])
        replacement = self.preview(previous_plan_token=plan.data["plan_token"], **scope)
        self.assertEqual(replacement.status_code, 200, replacement.data)
        self.assertNotEqual(plan.data["assignments"], replacement.data["assignments"])
        self.assertEqual(plan.data["load"], replacement.data["load"])
        self.assertFalse(ProjectExpertAssignment.objects.exists())

    def test_admin_uses_same_quota_and_allocation_plan_as_api(self):
        self.client.force_login(self.manager)
        location = reverse("admin:program_evaluation_experts", args=[self.program.pk])
        preview_quota = self.client.post(
            location, {"action": "preview-quota", "required_evaluators": "1"}
        )
        self.assertContains(preview_quota, "Сохранить квоту")
        quota = preview_quota.context["quota_preview"]
        saved_quota = self.client.post(
            location,
            {
                "action": "save-quota",
                "required_evaluators": quota["required_evaluators"],
                "revision": quota["revision"],
            },
        )
        self.assertRedirects(saved_quota, location)
        saved = self.api.get(self.management + "experts/")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data["required_evaluators"], 1)
        plan = self.preview(revision=saved.data["revision"])
        self.assertEqual(plan.status_code, 200, plan.data)
        rendered = self.client.post(
            location,
            {
                "action": "preview-allocation",
                "expert_id": [self.first_id, self.second_id],
                "revision": saved.data["revision"],
            },
        )
        self.assertContains(rendered, "Предпросмотр распределения")
        self.assertContains(rendered, "Подтвердить распределение")
        self.assertEqual(
            rendered.context["allocation_preview"]["assignments"],
            plan.data["assignments"],
        )
        self.assertFalse(ProjectExpertAssignment.objects.exists())
        saved_from_admin = self.client.post(
            location,
            {"action": "apply-allocation", "plan_token": plan.data["plan_token"]},
        )
        self.assertRedirects(saved_from_admin, location)
        self.assertEqual(self.program.project_expert_assignments.count(), 1)

        outsider = create_rate_user(prefix="allocation-staff-outsider")
        outsider.is_staff = True
        outsider.save(update_fields=["is_staff"])
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(location).status_code, 403)
        self.assertEqual(
            self.client.post(
                location, {"action": "save-quota", "required_evaluators": "2"}
            ).status_code,
            403,
        )

    def test_admin_can_adjust_case_pool_and_a_projects_proposed_expert(self):
        self.program.required_evaluators = 1
        self.program.save(update_fields=["required_evaluators"])
        self.client.force_login(self.manager)
        location = reverse("admin:program_evaluation_experts", args=[self.program.pk])
        initial = self.client.get(location)
        self.assertContains(initial, "Настроить экспертов по кейсам")
        groups = {
            "action": "preview-allocation",
            "revision": initial.context["workspace"]["revision"],
            "pool_case": ["without_case"],
            "pool_members_0": [self.first_id, self.second_id],
        }
        restricted = self.client.post(
            location, {**groups, "pool_members_0": [self.second_id]}
        )
        limited_plan = restricted.context["allocation_preview"]
        self.assertEqual(
            [row["expert_id"] for row in limited_plan["assignments"]], [self.second_id]
        )
        self.assertFalse(limited_plan["can_reroll"])
        preview = self.client.post(location, groups)
        self.assertContains(preview, f'name="override_members_{self.project.pk}"')
        proposed = preview.context["allocation_preview"]["assignments"][0]["expert_id"]
        chosen = next(
            expert for expert in [self.first_id, self.second_id] if expert != proposed
        )
        edited = self.client.post(
            location,
            {
                **groups,
                "override_project_id": [self.project.pk],
                f"override_members_{self.project.pk}": [chosen],
            },
        )
        self.assertEqual(edited.status_code, 200)
        edited_plan = edited.context["allocation_preview"]
        self.assertEqual(
            [row["expert_id"] for row in edited_plan["assignments"]], [chosen]
        )
        self.assertFalse(ProjectExpertAssignment.objects.exists())
        response = self.apply(edited_plan["plan_token"])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(ProjectExpertAssignment.objects.get().expert_id, chosen)
