from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_project,
    create_user,
)


class ProgramProjectFormTests(TestCase):
    def setUp(self):
        self.manager = create_user(is_active=True, is_staff=True)
        self.program = create_partner_program()
        self.program.managers.add(self.manager)
        self.link = create_program_project(self.program, submitted=True)
        self.case = create_program_field(
            self.program,
            name="case",
            field_type="select",
            is_required=True,
            show_filter=True,
            options=["Выбранный кейс", "Свободный кейс"],
        )
        self.field = create_program_field(
            self.program,
            field_type="select",
            options=["Ответ", "Другой ответ"],
        )
        self.case_answer = PartnerProgramFieldValue.objects.create(
            field=self.case,
            program_project=self.link,
            value_text="Выбранный кейс",
        )
        self.answer = PartnerProgramFieldValue.objects.create(
            field=self.field,
            program_project=self.link,
            value_text="Ответ",
        )
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.client.force_login(self.manager)
        self.url = reverse(
            "partner_programs:management-project-form", args=[self.program.pk]
        )

    def snapshot(self):
        response = self.api.get(self.url)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def payload(self):
        state = self.snapshot()
        return {
            "expected_updated_at": state["updated_at"].isoformat(),
            "expected_revision": state["revision"],
            "cases": [case["name"] for case in state["cases"]],
            "team_min_size": 2,
            "team_max_size": 5,
            "fields": [
                {
                    key: field[key]
                    for key in (
                        "id",
                        "label",
                        "field_type",
                        "is_required",
                        "help_text",
                        "options",
                    )
                }
                for field in state["fields"]
            ],
        }

    def assert_answers_preserved(self):
        self.link.refresh_from_db()
        self.case_answer.refresh_from_db()
        self.answer.refresh_from_db()
        self.assertTrue(self.link.submitted)
        self.assertEqual(self.case_answer.value_text, "Выбранный кейс")
        self.assertEqual(self.answer.value_text, "Ответ")
        self.assertEqual(self.answer.field_id, self.field.pk)

    def test_roundtrip_preserves_used_cases_answers_and_submission(self):
        state = self.snapshot()
        self.assertTrue(state["has_projects"])
        self.assertEqual(state["cases"][0]["projects_count"], 1)
        self.assertEqual(state["fields"][0]["answers_count"], 1)
        payload = self.payload()
        payload["fields"][0]["label"] = "Новая подпись"
        payload["cases"].append("Дополнительный кейс")
        response = self.api.put(self.url, payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["fields"][0]["id"], self.field.pk)
        self.assertEqual(response.data["fields"][0]["label"], "Новая подпись")
        self.assertEqual(response.data["team_min_size"], 2)
        self.assert_answers_preserved()

    def test_invalid_used_case_rolls_back_other_changes(self):
        payload = self.payload()
        payload["fields"][0]["label"] = "Несохранённая подпись"
        payload["cases"].remove("Выбранный кейс")
        response = self.api.put(self.url, payload, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        self.program.refresh_from_db()
        self.field.refresh_from_db()
        self.assertIsNone(self.program.legacy_team_min_size)
        self.assertNotEqual(self.field.label, "Несохранённая подпись")
        self.assert_answers_preserved()

    def test_stale_definition_change_is_rejected(self):
        payload = self.payload()
        self.field.label = "Параллельное изменение"
        self.field.save()
        response = self.api.put(self.url, payload, format="json")
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.data["code"], "stale_project_form")
        self.assert_answers_preserved()

    def test_used_field_cannot_be_removed_or_lose_its_answer_option(self):
        payload = self.payload()
        response = self.api.put(self.url, {**payload, "fields": []}, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        payload["fields"][0]["options"].remove("Ответ")
        response = self.api.put(self.url, payload, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        self.assert_answers_preserved()

    def test_admin_writes_same_form_and_api_rejects_old_version(self):
        admin_url = reverse(
            "admin:partner_programs_partnerprogram_project_form", args=[self.program.pk]
        )
        self.assertContains(self.client.get(admin_url), "Заявка проекта")
        payload = self.payload()
        for value, expected_status in (("Свободный кейс", 400), ("Выбранный кейс", 302)):
            response = self.client.post(
                admin_url,
                {
                    "expected_updated_at": payload["expected_updated_at"],
                    "expected_revision": payload["expected_revision"],
                    "options": value,
                    "team_min_size": "2",
                    "team_max_size": "5",
                    "form-TOTAL_FORMS": "2",
                    "form-INITIAL_FORMS": "1",
                    "form-0-id": str(self.field.pk),
                    "form-0-label": "Подпись из админки",
                    "form-0-field_type": "select",
                    "form-0-options": "Ответ\nДругой ответ",
                    "form-1-field_type": "text",
                    "form-1-is_required": "on",
                },
            )
            self.assertEqual(response.status_code, expected_status)
        self.assertEqual(self.snapshot()["fields"][0]["label"], "Подпись из админки")
        stale = self.api.put(self.url, payload, format="json")
        self.assertEqual(stale.status_code, 409, stale.data)
        self.assert_answers_preserved()

    def test_other_program_organizer_cannot_read_or_save(self):
        payload = self.payload()
        self.api.force_authenticate(create_user(is_active=True))
        self.assertEqual(self.api.get(self.url).status_code, 403)
        self.assertEqual(self.api.put(self.url, payload, format="json").status_code, 403)
