from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_member,
    create_program_project,
    create_project,
    create_user,
)


class PartnerProgramProjectSubmitViewTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = create_user(prefix="submit-program-leader")

    def create_program(self, **overrides):
        defaults = {
            "is_competitive": True,
            "datetime_project_submission_ends": timezone.now()
            + timezone.timedelta(days=1),
        }
        defaults.update(overrides)
        return create_partner_program(**defaults)

    def create_project_link(self, program):
        project = create_project(leader=self.user, draft=False, is_public=False)
        create_program_member(program, user=self.user, project=project)
        return create_program_project(program, project=project)

    def test_submit_blocked_after_deadline(self):
        program = self.create_program(
            datetime_project_submission_ends=timezone.now() - timezone.timedelta(days=1)
        )
        link = self.create_project_link(program)
        self.client.force_authenticate(self.user)

        response = self.client.post(f"/programs/partner-program-projects/{link.pk}/submit/")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data.get("detail"),
            "Срок подачи проектов в программу завершён.",
        )
        link.refresh_from_db()
        self.assertFalse(link.submitted)

    def test_submit_allowed_before_deadline(self):
        program = self.create_program()
        link = self.create_project_link(program)
        self.client.force_authenticate(self.user)

        response = self.client.post(f"/programs/partner-program-projects/{link.pk}/submit/")

        self.assertEqual(response.status_code, 200)
        link.refresh_from_db()
        self.assertTrue(link.submitted)
        self.assertIsNotNone(link.datetime_submitted)

    def test_old_web_tab_must_save_before_submission_and_can_resume(self):
        program = self.create_program()
        project = create_project(leader=self.user, draft=True, is_public=False)
        create_program_member(program, user=self.user, project=project)
        link = create_program_project(program, project=project)
        field = create_program_field(program, is_required=True)
        base = f"/programs/partner-program-projects/{link.pk}/"
        origin = "https://app.procollab.ru"
        self.client.force_authenticate(self.user)
        answers = [{"field_id": field.pk, "value_text": "Ответ команды"}]
        self.assertEqual(self.client.put(base + "fields/", answers, format="json").status_code, 200)

        for headers in ({"HTTP_ORIGIN": origin}, {"HTTP_REFERER": origin + "/office/projects/"}):
            with self.subTest(headers=headers):
                response = self.client.post(base + "submit/", {}, format="json", **headers)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.data["code"], "project_editor_update_required")
                link.refresh_from_db()
                project.refresh_from_db()
                self.assertFalse(link.submitted)
                self.assertTrue(project.draft)

        # The old tab can still save the last edits. The updated tab can finish.
        url = f"/projects/{project.pk}/"
        last_edit = {"name": "Итоговое название", "draft": True}
        self.assertEqual(self.client.put(url, last_edit, format="json").status_code, 200)
        response = self.client.post(base + "submit-saved/", {}, format="json", HTTP_ORIGIN=origin)
        self.assertEqual(response.status_code, 200)
        link.refresh_from_db()
        project.refresh_from_db()
        self.assertTrue(link.submitted)
        self.assertFalse(project.draft)
        self.assertEqual(project.name, last_edit["name"])
        self.assertEqual(
            PartnerProgramFieldValue.objects.get(program_project=link, field=field).value_text,
            "Ответ команды",
        )
        self.assertEqual(self.client.put(url, last_edit, format="json").status_code, 403)
        self.assertEqual(self.client.post(base + "submit-saved/").status_code, 400)

    def test_both_web_routes_require_the_actual_leader(self):
        link = self.create_project_link(self.create_program())
        self.client.force_authenticate(create_user(prefix="submit-web-outsider"))
        for action in ("submit", "submit-saved"):
            with self.subTest(action=action):
                response = self.client.post(
                    f"/programs/partner-program-projects/{link.pk}/{action}/",
                    HTTP_ORIGIN="https://app.procollab.ru",
                )
                self.assertEqual(response.status_code, 403)
        link.refresh_from_db()
        self.assertFalse(link.submitted)

    def test_saved_route_checks_deadline_and_required_fields(self):
        closed = self.create_program(datetime_project_submission_ends=timezone.now() - timezone.timedelta(days=1))
        missing_answer = self.create_program()
        create_program_field(missing_answer, is_required=True)
        self.client.force_authenticate(self.user)
        for program in (closed, missing_answer):
            with self.subTest(program=program.pk):
                link = self.create_project_link(program)
                response = self.client.post(f"/programs/partner-program-projects/{link.pk}/submit-saved/")
                self.assertEqual(response.status_code, 400)
                link.refresh_from_db()
                self.assertFalse(link.submitted)

    def test_submit_rejects_non_competitive_program(self):
        program = self.create_program(is_competitive=False)
        link = self.create_project_link(program)
        self.client.force_authenticate(self.user)

        response = self.client.post(f"/programs/partner-program-projects/{link.pk}/submit/")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "Программа не является конкурсной.")

    def test_submit_rejects_non_leader(self):
        program = self.create_program()
        link = self.create_project_link(program)
        outsider = create_user(prefix="submit-program-outsider")
        self.client.force_authenticate(outsider)

        response = self.client.post(f"/programs/partner-program-projects/{link.pk}/submit/")

        self.assertEqual(response.status_code, 403)
