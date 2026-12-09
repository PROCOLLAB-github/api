from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from invites.models import Invite
from partner_programs.models import PartnerProgramFieldValue, PartnerProgramProject
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_member,
    create_program_project,
    create_user,
)
from project_rates.models import ProjectExpertAssignment, ProjectScore
from project_rates.tests.helpers import create_rate_criteria, create_rate_expert
from projects.models import Collaborator


class ProgramProjectDetachTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = create_user(is_active=True, is_staff=True)
        cls.manager.groups.add(Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)[0])
        cls.manager.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="partner_programs", codename="view_partnerprogramproject"
            )
        )
        cls.another_manager = create_user(is_active=True, is_staff=True)
        cls.outside = create_user(is_active=True, is_staff=True)
        cls.program = create_partner_program(
            is_competitive=True, max_project_rates=2, required_evaluators=1
        )
        cls.program.managers.add(cls.manager, cls.another_manager)
        cls.other_program = create_partner_program(is_competitive=True, max_project_rates=1)
        cls.other_program.managers.add(cls.manager)
        cls.link = create_program_project(cls.program, submitted=True)
        cls.other_link = create_program_project(
            cls.other_program, project=cls.link.project, submitted=True
        )
        cls.remaining_link = create_program_project(cls.program, submitted=True)
        cls.invite = Invite.objects.create(project=cls.link.project, user=create_user())
        cls.profile = create_program_member(
            cls.program,
            user=cls.link.project.leader,
            project=cls.link.project,
            data={"answer": "Старый ответ регистрации"},
        )
        cls.other_profile = create_program_member(
            cls.other_program, user=cls.link.project.leader, project=cls.link.project
        )
        field = create_program_field(cls.program)
        other_field = create_program_field(cls.other_program)
        cls.answer, cls.other_answer = PartnerProgramFieldValue.objects.bulk_create(
            [
                PartnerProgramFieldValue(
                    program_project=cls.link, field=field, value_text="Ответ проекта"
                ),
                PartnerProgramFieldValue(
                    program_project=cls.other_link, field=other_field, value_text="Другой ответ"
                ),
            ]
        )
        cls.scored = create_rate_expert(program=cls.program)
        cls.scored.first_name = "Эксперт"
        cls.scored.save(update_fields=["first_name"])
        cls.scored.expert.programs.add(cls.other_program)
        cls.pending = create_rate_expert(program=cls.program)
        for program, user in (
            (cls.program, cls.scored),
            (cls.program, cls.pending),
            (cls.other_program, cls.scored),
        ):
            ProjectExpertAssignment.objects.create(
                partner_program=program, project=cls.link.project, expert=user.expert
            )
        ProjectExpertAssignment.objects.create(
            partner_program=cls.program,
            project=cls.remaining_link.project,
            expert=cls.scored.expert,
        )
        cls.criterion = create_rate_criteria(cls.program, min_value=0, max_value=10)
        ProjectScore.objects.create(
            project=cls.remaining_link.project, user=cls.scored, criteria=cls.criterion, value="5"
        )
        other_criterion = create_rate_criteria(cls.other_program, min_value=0, max_value=10)
        cls.score = ProjectScore.objects.create(
            project=cls.link.project, user=cls.scored, criteria=cls.criterion, value="7"
        )
        ProjectScore.objects.create(
            project=cls.link.project, user=cls.scored, criteria=other_criterion, value="2"
        )

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.preview_url = self.url("preview")
        self.apply_url = self.url("apply")
        self.admin_url = reverse(
            "admin:program_project_detach", args=[self.program.pk, self.link.pk]
        )

    def url(self, action, link=None):
        return reverse(
            "partner_programs:management-project-detach-" + action,
            args=[self.program.pk, (link or self.link).pk],
        )

    def preview(self):
        result = self.api.get(self.preview_url)
        self.assertEqual(result.status_code, 200, result.data)
        return result.json()

    def apply(self, token):
        return self.api.post(self.apply_url, {"preview_token": token}, format="json")

    def results(self, program):
        response = self.api.get(f"/programs/{program.pk}/management/results/")
        self.assertEqual(response.status_code, 200, response.data)
        return {
            row["project_id"]: row for group in response.data["groups"] for row in group["projects"]
        }

    def assert_detached(self, score_rows):
        project_id = self.link.project_id
        self.assertFalse(PartnerProgramProject.objects.filter(pk=self.link.pk).exists())
        self.link.project.refresh_from_db()
        self.other_link.refresh_from_db()
        self.invite.refresh_from_db()
        self.assertTrue(self.invite.is_pending)
        self.assertTrue(Collaborator.objects.filter(project_id=project_id).exists())
        self.assertFalse(PartnerProgramFieldValue.objects.filter(pk=self.answer.pk).exists())
        self.other_answer.refresh_from_db()
        self.assertEqual(self.other_answer.value_text, "Другой ответ")
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.project_id)
        self.assertEqual(self.profile.partner_program_data, {"answer": "Старый ответ регистрации"})
        self.other_profile.refresh_from_db()
        self.assertEqual(self.other_profile.project_id, project_id)
        self.assertFalse(
            self.program.project_expert_assignments.filter(project_id=project_id).exists()
        )
        self.assertEqual(
            self.other_program.project_expert_assignments.filter(project_id=project_id).count(), 1
        )
        self.assertEqual(list(ProjectScore.objects.order_by("pk").values()), score_rows)
        results = self.results(self.program)
        self.assertEqual(set(results), {self.remaining_link.project_id})
        self.assertEqual(results[self.remaining_link.project_id]["place"], 1)
        self.assertEqual(self.results(self.other_program)[project_id]["score"], 2)

    def test_api_removes_only_the_program_link_and_its_assignments(self):
        project_id = self.link.project_id
        results = self.results(self.program)
        self.assertEqual(results[project_id]["score"], 7)
        self.assertEqual(results[project_id]["place"], 1)
        self.assertEqual(results[self.remaining_link.project_id]["place"], 2)
        scores = list(ProjectScore.objects.order_by("pk").values())
        preview = self.preview()
        self.assertEqual(preview["removed_assignments_count"], 2)
        self.assertIn("Эксперт User", preview["removed_experts"])
        self.assertEqual(preview["score_count"], 1)
        self.assertEqual(preview["field_value_count"], 1)
        self.assertTrue(preview["in_ranking"])
        self.link.refresh_from_db()
        self.assertEqual(
            self.program.project_expert_assignments.filter(project_id=project_id).count(), 2
        )

        response = self.apply(preview["preview_token"])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json(), {"detached": True})
        self.assert_detached(scores)
        self.assertEqual(self.apply(preview["preview_token"]).status_code, 404)

    def test_api_rejects_stale_preview_and_handles_a_project_absent_from_ranking(self):
        token = self.preview()["preview_token"]
        ProjectScore.objects.filter(pk=self.score.pk).update(value="8")
        self.assertEqual(self.apply(token).status_code, 409)
        self.link.refresh_from_db()

        token = self.preview()["preview_token"]
        PartnerProgramProject.objects.filter(pk=self.link.pk).update(submitted=False)
        self.assertEqual(self.apply(token).status_code, 409)
        preview = self.preview()
        self.assertFalse(preview["in_ranking"])
        self.assertNotIn(self.link.project_id, self.results(self.program))
        self.assertEqual(self.apply(preview["preview_token"]).status_code, 200)

    def test_admin_requires_csrf_and_refreshes_stale_preview_before_confirmation(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.manager)
        details = reverse("admin:program_project_page", args=[self.program.pk, self.link.pk])
        self.assertContains(client.get(details), self.admin_url)
        admin_results_url = reverse("admin:program_evaluation_results", args=[self.program.pk])
        self.assertContains(client.get(admin_results_url), self.link.project.name)
        page = client.get(self.admin_url)
        self.assertContains(page, "Проект исчезнет из рейтинга этой программы.")
        self.assertContains(page, "Эксперт User")
        token = page.context["preview"]["preview_token"]
        self.assertEqual(client.post(self.admin_url, {"preview_token": token}).status_code, 403)

        self.program.project_expert_assignments.filter(expert=self.pending.expert).delete()
        scores = list(ProjectScore.objects.order_by("pk").values())
        form = {"preview_token": token, "csrfmiddlewaretoken": client.cookies["csrftoken"].value}
        changed = client.post(self.admin_url, form)
        self.assertContains(changed, "Проверьте последствия ещё раз", status_code=409)
        self.assertEqual(changed.context["preview"]["removed_assignments_count"], 1)
        self.link.refresh_from_db()

        form["preview_token"] = changed.context["preview"]["preview_token"]
        applied = client.post(self.admin_url, form)
        self.assertRedirects(
            applied, reverse("admin:program_projects_page", args=[self.program.pk])
        )
        self.assert_detached(scores)
        results_page = client.get(admin_results_url)
        self.assertNotContains(results_page, self.link.project.name)
        self.assertContains(results_page, self.remaining_link.project.name)

    def test_actor_and_program_scope_are_enforced_in_both_surfaces(self):
        token = self.preview()["preview_token"]
        self.assertEqual(self.api.get(self.url("preview", self.other_link)).status_code, 404)
        self.client.force_login(self.manager)
        wrong_link = reverse(
            "admin:program_project_detach", args=[self.program.pk, self.other_link.pk]
        )
        self.assertEqual(self.client.get(wrong_link).status_code, 404)
        self.api.force_authenticate(self.another_manager)
        self.assertEqual(self.apply(token).status_code, 409)
        self.api.force_authenticate(self.outside)
        self.client.force_login(self.outside)
        self.assertEqual(self.api.get(self.preview_url).status_code, 403)
        self.assertEqual(self.apply(token).status_code, 403)
        self.assertEqual(self.client.get(self.admin_url).status_code, 403)
        self.assertEqual(
            self.client.post(self.admin_url, {"preview_token": token}).status_code, 403
        )
        self.link.refresh_from_db()
