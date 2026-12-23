import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.solution_models import ProgramSolution
from partner_programs.tests.test_case_fields import create_case_field
from project_rates.models import (
    ExpertInvitation,
    ProjectExpertAssignment,
    ProjectScore,
    SolutionExpertAssignment,
    SolutionScore,
)
from project_rates.tasks import send_expert_invitation
from project_rates.tests.helpers import (
    create_rate_criteria,
    create_rate_expert,
    create_rate_program,
    create_rate_project,
    create_rate_user,
    link_project_to_program,
)
from project_rates.workspace import digest


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ProjectCabinetTests(TestCase):
    applications_url = "/evaluation/applications/"
    programs_url = "/evaluation/programs/"

    def setUp(self):
        self.deadline = timezone.now() + timedelta(days=2)
        self.program = create_rate_program(
            is_competitive=True, datetime_evaluation_ends=self.deadline
        )
        self.expert = create_rate_expert(program=self.program)
        self.client = APIClient()
        self.client.force_authenticate(self.expert)

    def assign(
        self, *, program=None, expert=None, submitted=True, case=None, **project_data
    ):
        program = program or self.program
        expert = expert or self.expert
        project = create_rate_project(**project_data)
        link = link_project_to_program(program, project)
        if case is not None:
            field, value = case
            PartnerProgramFieldValue.objects.create(
                field=field, program_project=link, value_text=value
            )
        if submitted:
            link.submitted = True
            link.save(update_fields=["submitted"])
        assignment = ProjectExpertAssignment.objects.create(
            partner_program=program, project=project, expert=expert.expert
        )
        return link, assignment

    def page(self, **query):
        response = self.client.get(self.applications_url, query)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        return response.data

    def test_project_contract_and_casefold_pagination(self):
        second, _ = self.assign(name="Бета")
        first, assignment = self.assign(name="альфа")
        last_program = create_rate_program()
        self.expert.expert.programs.add(last_program)
        last, _ = self.assign(program=last_program, name="А")

        page = self.page(limit=1)
        self.assertEqual(
            page,
            {
                "count": 3,
                "limit": 1,
                "offset": 0,
                "pending": 3,
                "completed": 0,
                "unavailable": 0,
                "results": [
                    {
                        "application": {
                            "kind": "legacy_project",
                            "program_id": self.program.pk,
                            "program_link_id": first.pk,
                            "project_id": first.project_id,
                            "name": first.project.name,
                        },
                        "assignment_id": assignment.pk,
                        "program": {"id": self.program.pk, "name": self.program.name},
                        "deadline": self.deadline.isoformat(),
                        "case_name": None,
                        "is_completed": False,
                        "can_rate": True,
                        "blocked_reason": None,
                    }
                ],
            },
        )
        self.assertEqual(
            [
                row["application"]["program_link_id"]
                for row in self.page(limit=2, offset=1)["results"]
            ],
            [second.pk, last.pk],
        )
        self.assertEqual(self.page(limit=1, offset=100)["results"], [])

    def test_completion_and_filters_keep_global_counts(self):
        case = create_case_field(self.program)
        first, _ = self.assign(name="Готовая работа Alpha", case=(case, "A"))
        self.assign(name="Следующая работа", case=(case, "B"))
        self.assign(name="Черновик", draft=True, submitted=False)
        for criterion in self.program.criterias.all():
            ProjectScore.objects.create(
                criteria=criterion, project=first.project, user=self.expert, value="Есть"
            )

        page = self.page(
            status="completed",
            program_id=self.program.pk,
            filters=json.dumps({"case": ["A"]}),
            q="ALPHA",
        )
        self.assertEqual(
            (page["count"], page["pending"], page["completed"], page["unavailable"]),
            (1, 1, 1, 1),
        )
        self.assertEqual(
            page["results"][0]["application"]["project_id"], first.project_id
        )
        self.assertEqual(page["results"][0]["case_name"], "A")
        self.assertTrue(page["results"][0]["is_completed"])
        for query in (
            {"q": "Черновик"},
            {"program_id": self.program.pk, "filters": '{"case":["A"]}'},
            {"program_id": self.program.pk, "filters": '{"unknown":["B"]}'},
        ):
            result = self.page(**query)
            self.assertEqual(result["count"], 0)
            self.assertEqual(result["pending"], 1)

    def test_programs_and_include_projects_contract(self):
        link, _ = self.assign()
        response = self.client.get(self.programs_url)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(set(response.data), {"results", "has_access"})
        self.assertTrue(response.data["has_access"])
        joined = response.data["results"][0]
        self.assertEqual(joined["storage_mode"], "legacy_project")
        self.assertEqual(
            (joined["assigned"], joined["completed"], joined["remaining"]), (1, 0, 1)
        )

        response = self.client.get(self.programs_url, {"include": "projects"})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(set(response.data), {"results", "has_access", "projects"})
        self.assertEqual(response.data["projects"]["count"], 1)
        self.assertEqual(
            response.data["projects"]["results"][0]["project_id"], link.project_id
        )

    def test_query_validation_and_authentication_contract(self):
        response = APIClient().get(self.applications_url)
        self.assertEqual(response.status_code, 401, response.data)
        self.assertEqual(response.data["code"], "authentication_required")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        for query in (
            {"limit": 0},
            {"offset": -1},
            {"program_id": 2**53},
            {"solution_id": 1},
            {"status": "all"},
            {"filters": "not-json"},
            {"filters": '{"case":["A"]}'},
            {"program_id": self.program.pk, "filters": '{"case":"A"}'},
        ):
            with self.subTest(query=query):
                response = self.client.get(self.applications_url, query)
                self.assertEqual(response.status_code, 400, response.data)
                self.assertEqual(set(response.data), {"code", "detail", "errors", "meta"})
                self.assertEqual(response.data["code"], "validation_error")
                self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_actual_membership_and_personal_assignment_are_required(self):
        outsider = create_rate_user()
        self.program.managers.add(outsider)
        colleague = create_rate_expert(program=self.program)
        self.assign()
        self.assign(expert=colleague)
        self.assertEqual(self.page()["pending"], 1)
        self.client.force_authenticate(outsider)
        self.assertEqual(self.page()["count"], 0)

        self.expert.expert.programs.remove(self.program)
        self.client.force_authenticate(self.expert)
        self.assertEqual(self.page()["count"], 0)
        self.assertFalse(self.client.get(self.programs_url).data["has_access"])

    def test_historical_program_and_v2_evaluation_are_inaccessible(self):
        self.assign()
        historical = create_rate_program(is_competitive=True)
        self.expert.expert.programs.add(historical)
        link, _ = self.assign(program=historical)
        criterion = create_rate_criteria(historical)
        invitation = ExpertInvitation.objects.create(
            partner_program=historical,
            email=self.expert.email,
            token_digest=digest("inactive-program-invitation"),
            expires_at=self.deadline,
        )
        # Simulate records already present before the feature was retired.
        type(historical).objects.filter(pk=historical.pk).update(
            solution_storage_mode="solution"
        )
        self.assertEqual(self.page(program_id=historical.pk)["count"], 0)
        self.assertEqual(self.page()["pending"], 1)
        self.assertEqual(
            self.client.get(f"/rate-project/{historical.pk}").status_code, 404
        )
        self.assertEqual(
            self.client.post(
                f"/rate-project/rate/{link.project_id}",
                [{"criterion_id": criterion.pk, "value": "7"}],
                format="json",
            ).status_code,
            403,
        )
        self.assertFalse(ProjectScore.objects.filter(criteria=criterion).exists())
        programs = self.client.get(self.programs_url).data
        self.assertEqual([row["id"] for row in programs["results"]], [self.program.pk])
        self.assertEqual(
            self.client.post(
                f"/evaluation/own-invitations/{invitation.pk}/accept/"
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                "/evaluation/invitations/inactive-program-invitation/"
            ).status_code,
            404,
        )
        with patch("project_rates.tasks.EmailMultiAlternatives") as send_mail:
            send_expert_invitation.run(invitation.pk, "inactive-program-invitation")
        send_mail.assert_not_called()
        for route in (
            f"/programs/{historical.pk}/solution-evaluation/",
            f"/programs/{historical.pk}/solutions/1/evaluation/",
            f"/programs/{historical.pk}/management/solution-results/",
        ):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(route).status_code, 404)
        self.assertFalse(admin.site.is_registered(SolutionScore))
        self.assertFalse(admin.site.is_registered(SolutionExpertAssignment))

    def test_historical_scores_and_assignments_are_preserved(self):
        historical = create_rate_program()
        criterion = create_rate_criteria(historical)
        type(historical).objects.filter(pk=historical.pk).update(
            solution_storage_mode="solution"
        )
        solution = models.QuerySet(ProgramSolution).bulk_create(
            [ProgramSolution(program=historical, captain=create_rate_user())]
        )[0]
        score = SolutionScore._base_manager.bulk_create(
            [
                SolutionScore(
                    criteria=criterion, user=self.expert, solution=solution, value="7"
                )
            ]
        )[0]
        assignment = SolutionExpertAssignment._base_manager.bulk_create(
            [
                SolutionExpertAssignment(
                    partner_program=historical,
                    solution=solution,
                    expert=self.expert.expert,
                )
            ]
        )[0]
        criterion.name = "Изменённый критерий"
        with self.assertRaises(ValidationError):
            criterion.save()
        with self.assertRaises(ProtectedError), transaction.atomic():
            SolutionExpertAssignment._base_manager.filter(pk=assignment.pk).delete()
        with self.assertRaises(ProtectedError), transaction.atomic():
            self.expert.delete()
        self.assertTrue(SolutionScore.objects.filter(pk=score.pk, value="7").exists())
        self.assertTrue(
            SolutionExpertAssignment.objects.filter(pk=assignment.pk).exists()
        )
