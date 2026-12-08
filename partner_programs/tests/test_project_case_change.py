from django.test import Client, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_project,
    create_user,
)
from project_rates.models import ExpertCaseScope, ProjectExpertAssignment, ProjectScore
from project_rates.tests.helpers import create_rate_criteria, create_rate_expert


class ProgramProjectCaseChangeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = create_user(is_active=True, is_staff=True)
        cls.outside = create_user(is_active=True, is_staff=True)
        cls.program = create_partner_program(is_competitive=True, max_project_rates=5)
        cls.program.managers.add(cls.manager)
        cls.other_program = create_partner_program(is_competitive=True, max_project_rates=5)
        cls.link = create_program_project(cls.program, submitted=True)
        cls.other_link = create_program_project(cls.other_program, project=cls.link.project)
        cls.field = create_program_field(
            cls.program,
            name="case",
            field_type="select",
            is_required=True,
            show_filter=True,
            options=["Старый кейс", "Новый кейс"],
        )
        cls.case = PartnerProgramFieldValue.objects.bulk_create(
            [
                PartnerProgramFieldValue(
                    program_project=cls.link, field=cls.field, value_text="Старый кейс"
                ),
            ]
        )[0]
        answer = create_program_field(cls.program)
        cls.answer = PartnerProgramFieldValue.objects.bulk_create(
            [
                PartnerProgramFieldValue(
                    program_project=cls.link, field=answer, value_text="Ответ до сдачи"
                ),
            ]
        )[0]
        cls.criterion = create_rate_criteria(cls.program, min_value=0, max_value=10)
        cls.comment = create_rate_criteria(cls.program, type="str")
        cls.scored, cls.removed, cls.eligible, cls.unrestricted = [
            create_rate_expert(program=cls.program) for _ in range(4)
        ]
        cls.removed.first_name = "Снимаемый"
        cls.removed.save(update_fields=["first_name"])
        for user, scope in (
            (cls.scored, ["Старый кейс"]),
            (cls.removed, ["Старый кейс"]),
            (cls.eligible, ["Новый кейс"]),
        ):
            ExpertCaseScope.objects.create(
                expert=user.expert,
                partner_program=cls.program,
                all_cases=False,
                case_names=scope,
            )
        cls.assignments = [
            ProjectExpertAssignment.objects.create(
                partner_program=cls.program, project=cls.link.project, expert=user.expert
            )
            for user in (cls.scored, cls.removed, cls.eligible, cls.unrestricted)
        ]
        cls.scored.expert.programs.add(cls.other_program)
        cls.other_assignment = ProjectExpertAssignment.objects.create(
            partner_program=cls.other_program, project=cls.link.project, expert=cls.scored.expert
        )
        cls.other_criterion = create_rate_criteria(cls.other_program, min_value=0, max_value=10)
        for criterion, value in (
            (cls.criterion, "7"),
            (cls.comment, "Комментарий"),
            (cls.other_criterion, "2"),
        ):
            ProjectScore.objects.create(
                project=cls.link.project, user=cls.scored, criteria=criterion, value=value
            )

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.url = f"/programs/{self.program.pk}/management/projects/{self.link.pk}/case/"
        self.admin_url = reverse(
            "admin:program_project_case_change", args=[self.program.pk, self.link.pk]
        )

    def preview(self):
        result = self.api.post(self.url + "preview/", {"case_name": "Новый кейс"}, format="json")
        self.assertEqual(result.status_code, 200, result.data)
        return result.data

    def apply(self, preview):
        return self.api.post(
            self.url + "apply/",
            {"case_name": "Новый кейс", "preview_token": preview["preview_token"]},
            format="json",
        )

    def rating(self):
        response = self.api.get(f"/programs/{self.program.pk}/management/results/")
        self.assertEqual(response.status_code, 200, response.data)
        (group,) = response.data["groups"]
        (row,) = group["projects"]
        return group["case_name"], row["score"], row["experts"]

    def test_preview_and_apply_keep_scores_and_move_the_rating_to_the_new_case(self):
        before = list(ProjectScore.objects.order_by("pk").values())
        old_case, old_rating, old_experts = self.rating()
        self.assertEqual(old_case, "Старый кейс")
        self.assertEqual(old_rating, 7)
        preview = self.preview()
        self.assertEqual(preview["score_count"], 2)
        self.assertEqual(preview["kept_assignments_count"], 3)
        self.assertEqual(preview["removed_assignments_count"], 1)
        self.assertEqual(preview["removed_experts"], ["Снимаемый User"])
        self.case.refresh_from_db()
        self.assertEqual(self.case.value_text, "Старый кейс")
        submitted_at = self.link.datetime_submitted
        result = self.apply(preview)
        self.assertEqual(result.status_code, 200, result.data)
        self.case.refresh_from_db()
        self.answer.refresh_from_db()
        self.link.refresh_from_db()
        self.assertEqual(self.case.value_text, "Новый кейс")
        self.assertEqual(self.answer.value_text, "Ответ до сдачи")
        self.assertTrue(self.link.submitted)
        self.assertEqual(self.link.datetime_submitted, submitted_at)
        self.assertEqual(list(ProjectScore.objects.order_by("pk").values()), before)
        self.assertFalse(ProjectExpertAssignment.objects.filter(pk=self.assignments[1].pk).exists())
        for assignment in (
            self.assignments[0],
            self.assignments[2],
            self.assignments[3],
            self.other_assignment,
        ):
            self.assertTrue(ProjectExpertAssignment.objects.filter(pk=assignment.pk).exists())
        new_case, new_rating, new_experts = self.rating()
        self.assertEqual((new_case, new_rating), ("Новый кейс", old_rating))
        self.assertEqual(
            next(row for row in old_experts if row["user_id"] == self.scored.pk),
            next(row for row in new_experts if row["user_id"] == self.scored.pk),
        )
        self.assertEqual(self.apply(preview).status_code, 409)

    def test_score_arriving_between_preview_and_apply_requires_confirmation_again(self):
        preview = self.preview()
        score = ProjectScore.objects.create(
            user=self.removed, project=self.link.project, criteria=self.criterion, value="9"
        )
        self.assertEqual(self.apply(preview).status_code, 409)
        self.case.refresh_from_db()
        self.assertEqual(self.case.value_text, "Старый кейс")
        self.assertTrue(ProjectExpertAssignment.objects.filter(pk=self.assignments[1].pk).exists())
        refreshed = self.preview()
        self.assertEqual(refreshed["removed_assignments_count"], 0)
        self.assertEqual(self.apply(refreshed).status_code, 200)
        score.refresh_from_db()
        self.assertEqual(score.value, "9")
        self.assertTrue(ProjectExpertAssignment.objects.filter(pk=self.assignments[1].pk).exists())

    def test_admin_requires_csrf_and_shows_impact_before_applying(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.manager)
        page = client.get(self.admin_url)
        self.assertContains(page, "Старый кейс")
        self.assertEqual(client.post(self.admin_url, {"case_name": "Новый кейс"}).status_code, 403)
        csrf = client.cookies["csrftoken"].value
        preview = client.post(
            self.admin_url, {"case_name": "Новый кейс", "csrfmiddlewaretoken": csrf}
        )
        self.assertContains(preview, "Назначений экспертов будет снято: 1")
        self.assertContains(preview, "Записей об оценках сохранится: 2")
        self.assertEqual(self.api.get(self.url).data["current_case"], "Старый кейс")
        token = preview.context["impact"]["preview_token"]
        applied = client.post(
            self.admin_url,
            {
                "action": "apply",
                "case_name": "Новый кейс",
                "preview_token": token,
                "csrfmiddlewaretoken": csrf,
            },
        )
        self.assertEqual(applied.status_code, 302)
        self.assertEqual(self.api.get(self.url).data["current_case"], "Новый кейс")
        self.assertEqual(
            ProjectScore.objects.filter(criteria__partner_program=self.program).count(), 2
        )

    def test_access_case_validation_and_missing_value(self):
        foreign = f"/programs/{self.program.pk}/management/projects/{self.other_link.pk}/case/"
        self.assertEqual(self.api.get(foreign).status_code, 404)
        for name in ("Чужой кейс", "Старый кейс"):
            self.assertEqual(
                self.api.post(
                    self.url + "preview/", {"case_name": name}, format="json"
                ).status_code,
                400,
            )
        self.api.force_authenticate(self.outside)
        self.client.force_login(self.outside)
        self.assertEqual(self.api.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(self.admin_url).status_code, 403)
        self.api.force_authenticate(self.manager)
        self.case.delete()
        self.assertIsNone(self.api.get(self.url).data["current_case"])
        self.assertEqual(self.apply(self.preview()).status_code, 200)
        self.assertTrue(
            self.link.field_values.filter(field=self.field, value_text="Новый кейс").exists()
        )
