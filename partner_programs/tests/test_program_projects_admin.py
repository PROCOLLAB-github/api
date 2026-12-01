from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.services.program_registrations import SCOPED_ADMIN_GROUP
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_project,
    create_project,
    create_user,
)
from partner_programs.tests.test_case_fields import create_case_field


class ProgramProjectsAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.program = create_partner_program(is_competitive=True)
        cls.other_program = create_partner_program(is_competitive=True)
        cls.manager = create_user(password=None, is_active=True)
        cls.program.managers.add(cls.manager)
        cls.staff = create_user(password=None, is_staff=True, is_superuser=True, is_active=True)
        cls.project = create_project(
            name="Совместный проект", leader=cls.manager, draft=True, is_public=False,
            presentation_address="https://example.test/solution.pdf",
        )
        cls.link = create_program_project(cls.program, project=cls.project, submitted=True)
        cls.other_link = create_program_project(cls.other_program, project=cls.project)
        cls.draft = create_program_project(
            cls.program, project=create_project(leader=cls.manager, name="Проект без кейса"),
        )
        case = create_case_field(cls.program, options=["Кейс + &=100%", "Другой кейс"])
        other_case = create_case_field(cls.other_program, options=["Чужой кейс"])
        answer = create_program_field(cls.program, label="Описание решения")
        other_answer = create_program_field(cls.other_program, label="Описание другого решения")
        PartnerProgramFieldValue.objects.bulk_create([
            PartnerProgramFieldValue(program_project=cls.link, field=case, value_text="Кейс + &=100%"),
            PartnerProgramFieldValue(program_project=cls.link, field=answer, value_text="Старое решение"),
            PartnerProgramFieldValue(program_project=cls.other_link, field=other_case, value_text="Чужой кейс"),
            PartnerProgramFieldValue(
                program_project=cls.other_link, field=other_answer, value_text="Данные другой программы",
            ),
        ])

    def setUp(self):
        self.client.force_login(self.staff)

    def list_url(self, program=None):
        return reverse("admin:program_projects_page", args=[(program or self.program).pk])

    def detail_url(self, link=None, *, program=None):
        return reverse(
            "admin:program_project_page", args=[(program or self.program).pk, (link or self.link).pk],
        )

    def test_program_lists_and_filters_match_organizer_api(self):
        api = APIClient()
        api.force_authenticate(self.manager)
        response = self.client.get(self.list_url(), {
            "search": "Совместный", "case": "case:Кейс + &=100%", "submission": "submitted",
        })
        self.assertContains(response, "Совместный проект")
        self.assertNotContains(response, "Проект без кейса")
        self.assertEqual(response.context["page"].paginator.count, 1)
        platform = api.get(f"/programs/{self.program.pk}/projects/", {
            "view": "case_analytics", "case_scope": "selected", "case_name": "Кейс + &=100%",
            "search": "Совместный", "submission": "submitted",
        })
        self.assertEqual(platform.status_code, 200)
        self.assertEqual(response.context["results"], platform.json()["results"])

        unassigned = self.client.get(self.list_url(), {"case": "without_case", "submission": "not_submitted"})
        self.assertContains(unassigned, "Проект без кейса")
        self.assertNotContains(unassigned, "Совместный проект")
        empty = self.client.get(self.list_url(), {"search": "Нет такого проекта"})
        self.assertContains(empty, "По выбранным фильтрам проекты не найдены.")

    def test_detail_reads_only_the_requested_program_and_preserves_filters(self):
        response = self.client.get(self.detail_url(), {"submission": "submitted", "page": 2})
        self.assertContains(response, "Старое решение")
        self.assertContains(response, "Открыть презентацию")
        self.assertNotContains(response, "Данные другой программы")
        self.assertEqual(response.context["row"]["program_project_id"], self.link.pk)
        self.assertTrue(response.context["row"]["submitted"])
        self.assertEqual(response.context["list_url"], self.list_url() + "?submission=submitted&page=2")
        self.assertEqual(self.client.get(self.detail_url(self.other_link)).status_code, 404)
        self.assertEqual(self.client.post(self.detail_url()).status_code, 405)

    def test_scoped_admin_gets_only_their_program_and_permissions_are_required(self):
        staff_member = create_user(password=None, is_staff=True, is_active=True)
        self.client.force_login(staff_member)
        self.assertEqual(self.client.get(self.list_url()).status_code, 403)
        self.assertEqual(self.client.get(self.detail_url()).status_code, 403)
        staff_member.user_permissions.add(Permission.objects.get(
            content_type__app_label="partner_programs", codename="view_partnerprogramproject",
        ))
        staff_member.groups.add(Group.objects.create(name=SCOPED_ADMIN_GROUP))
        self.program.managers.add(staff_member)
        self.assertContains(self.client.get(self.list_url()), "Совместный проект")
        self.assertContains(self.client.get(self.detail_url()), "Старое решение")
        self.assertEqual(self.client.get(self.list_url(self.other_program)).status_code, 404)
        self.assertEqual(
            self.client.get(self.detail_url(self.other_link, program=self.other_program)).status_code, 404,
        )
