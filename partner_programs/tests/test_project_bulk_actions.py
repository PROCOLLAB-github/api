from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue, PartnerProgramProject
from partner_programs.services import project_bulk_actions as service
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_member,
    create_program_project,
    create_user,
)
from project_rates.models import ExpertCaseScope, ProjectExpertAssignment, ProjectScore
from project_rates.tests.helpers import create_rate_criteria, create_rate_expert


class ProjectBulkActionsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        cls.manager = create_user(is_staff=True, is_active=True)
        cls.manager.user_permissions.add(
            Permission.objects.get(codename="view_partnerprogramproject")
        )
        cls.other_manager = create_user(is_staff=True, is_active=True)
        cls.program = create_partner_program(
            is_competitive=True,
            required_evaluators=3,
            datetime_project_submission_ends=now - timedelta(hours=1),
            datetime_registration_ends=now - timedelta(days=1),
            datetime_finished=now + timedelta(days=2),
        )
        cls.program.managers.add(cls.manager)
        cls.other_program = create_partner_program(is_competitive=True)
        cls.other_program.managers.add(cls.other_manager)
        cls.first = create_program_project(cls.program)
        cls.second = create_program_project(cls.program)
        cls.third = create_program_project(cls.program)
        cls.foreign = create_program_project(cls.other_program, project=cls.first.project)
        cls.field = create_program_field(
            cls.program, label="Описание проекта", is_required=True
        )
        for link in (cls.first, cls.second, cls.third):
            create_program_member(cls.program, user=link.project.leader)
            PartnerProgramFieldValue.objects.create(
                program_project=link, field=cls.field, value_text=f"Ответ {link.pk}"
            )
        PartnerProgramProject.objects.filter(pk=cls.third.pk).update(
            submitted=True, datetime_submitted=now
        )
        cls.third.refresh_from_db()
        cls.expert = create_rate_expert(program=cls.program)
        cls.next_expert = create_rate_expert(program=cls.program)
        cls.foreign_expert = create_rate_expert(program=cls.other_program)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.root = f"/programs/{self.program.pk}/management/projects/"
        self.ids = [self.first.pk, self.second.pk, self.third.pk]

    def _post(self, endpoint, data):
        return self.api.post(self.root + "bulk/" + endpoint + "/", data, format="json")

    def test_selects_all_filtered_link_ids_and_rejects_non_managers_and_foreign_links(
        self,
    ):
        selection = self.api.get(
            self.root + "selection/",
            {
                "view": "case_analytics",
                "case_scope": "all",
                "submission": "not_submitted",
            },
        )
        self.assertEqual(selection.status_code, 200, selection.data)
        self.assertEqual(selection.data["ids"], self.ids[:2])
        self.assertEqual(selection.data["total_count"], 2)
        self.assertEqual(
            [row["project_id"] for row in selection.data["projects"]],
            [self.first.project_id, self.second.project_id],
        )
        self.assertEqual(
            self._post(
                "preview", {"action": "submit", "ids": [self.foreign.pk]}
            ).status_code,
            404,
        )
        for user in (self.first.project.leader, self.expert, self.other_manager):
            self.api.force_authenticate(user)
            self.assertEqual(
                self._post("preview", {"action": "submit", "ids": self.ids}).status_code,
                403,
            )

    def test_late_submission_preserves_other_links_answers_scores_and_existing_submission(
        self,
    ):
        ProjectExpertAssignment.objects.create(
            partner_program=self.program,
            project=self.third.project,
            expert=self.expert.expert,
        )
        criterion = create_rate_criteria(self.program, min_value=0, max_value=10)
        ProjectScore.objects.create(
            project=self.third.project, user=self.expert, criteria=criterion, value="7"
        )
        answers = list(PartnerProgramFieldValue.objects.order_by("pk").values())
        scores = list(ProjectScore.objects.order_by("pk").values())
        assignments = list(ProjectExpertAssignment.objects.order_by("pk").values())
        body = {"action": "submit", "ids": list(reversed(self.ids))}
        response = self._post("preview", body)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["ready_count"], 2)
        self.assertEqual(response.data["already_submitted_count"], 1)
        self.assertTrue(response.data["after_deadline"])
        apply_body = {**body, "preview_token": response.data["preview_token"]}
        applied = self._post("apply", apply_body)
        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(applied.data["changed_count"], 2)
        self.assertEqual(self._post("apply", apply_body).status_code, 409)
        for link in (self.first, self.second):
            link.refresh_from_db()
            self.assertTrue(link.submitted)
            self.assertIsNotNone(link.submitted_form)
        self.foreign.refresh_from_db()
        self.assertFalse(self.foreign.submitted)
        original = self.third.datetime_submitted
        self.third.refresh_from_db()
        self.assertEqual(self.third.datetime_submitted, original)
        self.assertEqual(
            list(PartnerProgramFieldValue.objects.order_by("pk").values()), answers
        )
        self.assertEqual(list(ProjectScore.objects.order_by("pk").values()), scores)
        self.assertEqual(
            list(ProjectExpertAssignment.objects.order_by("pk").values()), assignments
        )

    def test_no_partial_submission_when_one_link_is_stale_or_invalid(self):
        body = {"action": "submit", "ids": self.ids}
        preview = self._post("preview", body).data
        self.second.field_values.all().delete()
        leaked = self._post("apply", {**body, "preview_token": preview["preview_token"]})
        self.assertEqual(leaked.status_code, 409, leaked.data)
        preview = self._post("preview", body).data
        self.assertFalse(preview["can_apply"])
        self.assertIsNone(preview["preview_token"])
        self.assertEqual(
            preview["items"][1]["errors"], ["Заполните поле «Описание проекта»."]
        )
        self.assertEqual(
            0,
            PartnerProgramProject.objects.filter(
                pk__in=self.ids[:2], submitted=True
            ).count(),
        )

    def test_write_failure_rolls_back_first_project(self):
        body = {"action": "submit", "ids": self.ids}
        review = service.preview(self.program.pk, self.manager, body)
        original_writer = service.mark_program_link_submitted

        def fail_second(link):
            if link.pk == self.second.pk:
                raise RuntimeError("controlled failure")
            original_writer(link)

        with patch.object(
            service, "mark_program_link_submitted", side_effect=fail_second
        ):
            with self.assertRaisesRegex(RuntimeError, "controlled failure"):
                service.apply(
                    self.program.pk,
                    self.manager,
                    {**body, "preview_token": review["preview_token"]},
                )
        self.assertFalse(
            PartnerProgramProject.objects.filter(
                pk__in=self.ids[:2], submitted=True
            ).exists()
        )

    def test_expert_assignment_reuses_eligibility_and_existing_workspace(self):
        PartnerProgramProject.objects.filter(pk__in=self.ids).update(submitted=True)
        ExpertCaseScope.objects.create(
            partner_program=self.program,
            expert=self.next_expert.expert,
            all_cases=False,
            case_names=["Другой кейс"],
        )
        choices = self._post("experts", {"ids": self.ids})
        self.assertEqual(choices.status_code, 200, choices.data)
        self.assertEqual(
            [x["id"] for x in choices.data["experts"]], [self.expert.expert.pk]
        )

        def assignment(expert):
            return {"action": "assign", "ids": self.ids, "expert_ids": [expert.expert.pk]}

        self.assertEqual(
            self._post("preview", assignment(self.foreign_expert)).status_code, 400
        )
        self.assertEqual(
            self._post("preview", assignment(self.next_expert)).status_code, 400
        )
        body = assignment(self.expert)
        preview = self._post("preview", body)
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.data["ready_count"], 3)
        apply_body = {**body, "preview_token": preview.data["preview_token"]}
        self.expert.is_active = False
        self.expert.save(update_fields=["is_active"])
        self.assertEqual(self._post("apply", apply_body).status_code, 409)
        self.assertFalse(
            ProjectExpertAssignment.objects.filter(partner_program=self.program).exists()
        )
        self.expert.is_active = True
        self.expert.save(update_fields=["is_active"])
        updated = self._post("apply", apply_body)
        self.assertEqual(updated.status_code, 200, updated.data)
        self.assertEqual(updated.data["changed_count"], 3)
        self.assertCountEqual(
            ProjectExpertAssignment.objects.filter(
                partner_program=self.program, expert=self.expert.expert
            ).values_list("project_id", flat=True),
            [self.first.project_id, self.second.project_id, self.third.project_id],
        )
        self.assertFalse(
            ProjectExpertAssignment.objects.filter(
                partner_program=self.other_program
            ).exists()
        )

    def test_assignment_quota_blocks_every_link_and_protects_existing_score(self):
        PartnerProgramProject.objects.filter(pk__in=self.ids).update(submitted=True)
        self.program.required_evaluators = 1
        self.program.save(update_fields=["required_evaluators"])
        existing = ProjectExpertAssignment.objects.create(
            partner_program=self.program,
            project=self.first.project,
            expert=self.next_expert.expert,
        )
        criterion = create_rate_criteria(self.program, min_value=0, max_value=10)
        score = ProjectScore.objects.create(
            project=self.first.project,
            user=self.next_expert,
            criteria=criterion,
            value="7",
        )
        response = self._post(
            "preview",
            {"action": "assign", "ids": self.ids, "expert_ids": [self.expert.expert.pk]},
        )
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.data["code"], "expert_limit_reached")
        self.assertEqual(
            list(
                ProjectExpertAssignment.objects.filter(
                    partner_program=self.program
                ).values_list("pk", flat=True)
            ),
            [existing.pk],
        )
        self.assertEqual(ProjectScore.objects.get(pk=score.pk).value, score.value)

    def test_admin_bulk_actions_use_same_permission_and_confirmed_filter_selection(self):
        url = reverse("admin:program_projects_page", args=[self.program.pk])
        admin = Client()
        admin.force_login(self.manager)
        self.assertContains(admin.get(url), "Выбрать все проекты по фильтрам")
        preview = admin.post(
            url + "?submission=not_submitted",
            {
                "action": "submit",
                "step": "start",
                "select_all": "1",
            },
        )
        self.assertContains(preview, "Готовы к сдаче: 2")
        body = {
            "action": "submit",
            "step": "apply",
            "selection": preview.context["selection"],
            "preview_token": preview.context["preview"]["preview_token"],
        }
        self.assertEqual(admin.post(url, body).status_code, 302)
        self.assertEqual(
            2,
            PartnerProgramProject.objects.filter(
                pk__in=self.ids[:2], submitted=True
            ).count(),
        )

        view_only = create_user(is_staff=True, is_active=True)
        view_only.user_permissions.add(
            Permission.objects.get(codename="view_partnerprogramproject")
        )
        admin.force_login(view_only)
        self.assertNotContains(admin.get(url), "Назначить экспертов")
        self.assertEqual(admin.post(url, body).status_code, 403)

    def test_admin_single_selection_opens_existing_scoped_replacement(self):
        admin = Client()
        admin.force_login(self.manager)
        url = reverse("admin:program_projects_page", args=[self.program.pk])
        distribution = reverse("admin:program_evaluation_experts", args=[self.program.pk])
        response = admin.post(
            url,
            {
                "action": "assign",
                "step": "start",
                "ids": [self.third.pk],
            },
        )
        self.assertRedirects(
            response,
            f"{distribution}?project={self.third.project_id}",
            fetch_redirect_response=False,
        )
        detail = admin.get(response["Location"])
        self.assertContains(detail, "Сохранить назначения")
        self.assertEqual(
            detail.context["selected_project"]["program_link_id"], self.third.pk
        )
        workspace = self.api.get(f"/programs/{self.program.pk}/management/experts/")
        self.assertEqual(workspace.status_code, 200, workspace.data)
        self.assertEqual(
            [(row["program_link_id"], row["id"]) for row in workspace.data["projects"]],
            [(self.third.pk, self.third.project_id)],
        )
        foreign = admin.post(
            url,
            {
                "action": "assign",
                "step": "start",
                "ids": [self.foreign.pk],
            },
        )
        self.assertEqual(foreign.status_code, 404)

    def test_admin_expert_assignment_uses_link_ids_and_the_shared_confirmation(self):
        PartnerProgramProject.objects.filter(pk__in=self.ids).update(submitted=True)
        url = reverse("admin:program_projects_page", args=[self.program.pk])
        admin = Client()
        admin.force_login(self.manager)
        choices = admin.post(
            url,
            {"action": "assign", "step": "start", "ids": [self.first.pk, self.second.pk]},
        )
        self.assertContains(choices, "Выберите экспертов")
        body = {"action": "assign", "selection": choices.context["selection"]}
        preview = admin.post(
            url, {**body, "step": "preview", "expert_ids": [self.expert.expert.pk]}
        )
        self.assertContains(preview, "Новых назначений: 2.")
        response = admin.post(
            url,
            {
                **body,
                "step": "apply",
                "expert_selection": preview.context["expert_selection"],
                "preview_token": preview.context["preview"]["preview_token"],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            ProjectExpertAssignment.objects.filter(partner_program=self.program).count(),
            2,
        )
