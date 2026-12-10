"""Organizer project filters have identical list and XLSX scope in both interfaces."""

from io import BytesIO

from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_project,
    create_project,
    create_user,
)
from partner_programs.tests.test_case_fields import create_case_field
from project_rates.models import ProjectExpertAssignment, ProjectScore
from project_rates.tests.helpers import create_rate_criteria, create_rate_expert


class ProgramProjectFilteredExportTests(TestCase):
    case_name = "Кейс + &=100%"

    @classmethod
    def setUpTestData(cls):
        cls.manager = create_user(password=None, is_active=True, is_staff=True)
        cls.manager.user_permissions.add(
            Permission.objects.get(codename="view_partnerprogramproject")
        )
        cls.program = create_partner_program(
            is_competitive=True, is_distributed_evaluation=False, max_project_rates=2,
        )
        cls.program.managers.add(cls.manager)
        cls.other = create_partner_program()
        cls.field = create_case_field(cls.program, options=[cls.case_name, "Другой кейс"])
        cls.criterion = create_rate_criteria(cls.program)
        cls.foreign_criterion = create_rate_criteria(cls.other)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.client.force_login(self.manager)

    def link(self, name, *, submitted=True, case=None):
        link = create_program_project(
            self.program,
            project=create_project(name=name, leader=self.manager),
            submitted=False,
        )
        if case is not None:
            PartnerProgramFieldValue.objects.create(
                program_project=link, field=self.field, value_text=case
            )
        if submitted:
            link.submitted = True
            link.save(update_fields=["submitted"])
        return link

    def score(self, link, criterion=None, scorer=None):
        return ProjectScore.objects.create(
            project=link.project, criteria=criterion or self.criterion,
            user=scorer or self.manager, value="0",
        )

    def platform(self, program=None, *, export=False, **filters):
        url = f"/programs/{(program or self.program).pk}/"
        url += "export-projects/" if export else "projects/"
        return self.api.get(url, {"view": "case_analytics", "case_scope": "all", **filters})

    def admin(self, program=None, *, export=False, **filters):
        name = "program_projects_export" if export else "program_projects_page"
        return self.client.get(reverse("admin:" + name, args=[(program or self.program).pk]), filters)

    def excel(self, response):
        self.assertEqual(response.status_code, 200, response.content[:200])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn(".xlsx", response["Content-Disposition"])
        book = load_workbook(BytesIO(response.content), read_only=True, data_only=False)
        self.addCleanup(book.close)
        return list(book["Проекты"].iter_rows())[1:]

    def test_selected_list_and_both_workbooks_match_across_pages(self):
        expected = ["=Проект 00", *[f"Проект {i:02}" for i in range(1, 26)]]
        for name in expected:
            self.score(self.link(name, case=self.case_name))
        self.link("Проект без оценки", case=self.case_name)
        self.score(self.link("Проект черновик", submitted=False, case=self.case_name))
        self.score(self.link("Проект в другом кейсе", case="Другой кейс"))
        foreign = self.link("Проект с чужой оценкой", case=self.case_name)
        create_program_project(self.other, project=foreign.project, submitted=True)
        self.score(foreign, criterion=self.foreign_criterion)
        self.score(self.link("Имя вне поиска", case=self.case_name))

        filters = {"search": "Проект", "submission": "submitted", "evaluation": "evaluated"}
        api_filters = {**filters, "case_scope": "selected", "case_name": self.case_name}
        admin_filters = {**filters, "case": f"case:{self.case_name}"}
        first = self.platform(**api_filters, limit=25)
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(first.data["count"], 26)
        admin_second = self.admin(**admin_filters, page=2)
        self.assertEqual(admin_second.context["results"][0]["project"]["name"], expected[-1])
        self.assertContains(admin_second, "Выгрузить Excel")
        self.assertContains(admin_second, "evaluation=evaluated")
        self.assertContains(admin_second, "case%3A")

        api_rows = self.excel(self.platform(export=True, **api_filters))
        admin_rows = self.excel(self.admin(export=True, **admin_filters, page=2))
        self.assertEqual([row[1].value for row in api_rows], expected)
        self.assertEqual(
            [[cell.value for cell in row] for row in admin_rows],
            [[cell.value for cell in row] for row in api_rows],
        )
        self.assertEqual(api_rows[0][1].data_type, "s")

        remaining = self.platform(evaluation="not_evaluated", case_scope="selected", case_name=self.case_name)
        self.assertEqual(
            [row["project"]["name"] for row in remaining.data["results"]],
            ["Проект без оценки", "Проект черновик", "Проект с чужой оценкой"],
        )

    def test_distributed_filter_includes_partially_evaluated_projects_in_remaining(self):
        self.program.is_distributed_evaluation = True
        self.program.save(update_fields=["is_distributed_evaluation"])
        first = create_rate_expert(program=self.program)
        second = create_rate_expert(program=self.program)
        complete = self.link("Все эксперты оценили")
        partial = self.link("Оценка только одного эксперта")
        for link in (complete, partial):
            for expert in first, second:
                ProjectExpertAssignment.objects.create(
                    partner_program=self.program, project=link.project, expert=expert.expert,
                )
            for criterion in self.program.criterias.all():
                self.score(link, criterion=criterion, scorer=first)
        for criterion in self.program.criterias.all():
            self.score(complete, criterion=criterion, scorer=second)
        self.assertEqual(
            [row["program_project_id"] for row in self.platform(evaluation="evaluated").data["results"]],
            [complete.pk],
        )
        self.assertEqual(
            [row[1].value for row in self.excel(self.admin(export=True, evaluation="not_evaluated"))],
            [partial.project.name],
        )

    def test_empty_invalid_noncompetitive_and_scoped_access(self):
        self.assertEqual(self.excel(self.platform(export=True, search="отсутствует", evaluation="all")), [])
        self.assertEqual(self.admin(export=True, evaluation="unexpected").status_code, 400)
        self.assertEqual(self.platform(evaluation="unexpected").status_code, 400)
        self.assertEqual(self.platform(self.other, export=True, evaluation="evaluated").status_code, 403)

        self.other.managers.add(self.manager)
        self.assertEqual(self.platform(self.other, evaluation="evaluated").status_code, 400)
        self.assertEqual(self.admin(self.other, export=True, evaluation="evaluated").status_code, 400)
        self.assertEqual(self.admin(self.other, export=True, evaluation="all").status_code, 200)
        self.assertNotContains(self.admin(self.other), 'name="evaluation"')
        self.assertEqual(self.platform(self.other, evaluation="all").status_code, 200)

        outsider = create_user(password=None, is_active=True, is_staff=True)
        outsider.user_permissions.add(Permission.objects.get(codename="view_partnerprogramproject"))
        outsider.groups.add(Group.objects.get_or_create(name=SCOPED_ADMIN_GROUP)[0])
        self.api.force_authenticate(outsider)
        self.client.force_login(outsider)
        self.assertEqual(self.platform(evaluation="all").status_code, 403)
        self.assertEqual(self.platform(export=True, evaluation="all").status_code, 403)
        self.assertEqual(self.admin(export=True, evaluation="all").status_code, 404)
