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


class ProgramProjectFieldsTests(TestCase):
    def setUp(self):
        self.manager = create_user(is_active=True, is_staff=True)
        self.outsider = create_user(is_active=True, is_staff=True)
        self.program = create_partner_program()
        self.program.managers.add(self.manager)
        self.other_program = create_partner_program()
        self.other_field = create_program_field(self.other_program)
        self.case = create_program_field(
            self.program, name="case", field_type="select", is_required=True,
            show_filter=True, options=["Кейс"],
        )
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.client.force_login(self.manager)
        self.api_url = f"/programs/{self.program.pk}/management/settings/project-fields/"
        self.admin_url = reverse("admin:program_project_fields", args=[self.program.pk])

    def detail(self, field_id):
        return f"{self.api_url}{field_id}/"

    def admin_detail(self, field_id):
        return reverse("admin:program_project_field", args=[self.program.pk, field_id])

    def test_api_creation_and_admin_edit_and_delete_use_the_same_definitions(self):
        payload = {
            "label": "Направление проекта",
            "field_type": "select",
            "is_required": False,
            "help_text": "",
            "options": ["Учёба", "Работа"],
        }
        created = self.api.post(self.api_url, payload, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        fields = created.data["fields"]
        self.assertEqual(len(fields), 1)
        field_id = fields[0]["id"]
        self.assertContains(self.client.get(self.admin_url), "Направление проекта")
        updated = self.client.post(
            self.admin_detail(field_id),
            {
                **payload,
                "label": "Тема проекта",
                "is_required": "on",
                "options": "Учёба\nРабота\nДругое",
            },
        )
        self.assertEqual(updated.status_code, 302)
        row = self.api.get(self.api_url).data["fields"][0]
        self.assertEqual(row["label"], "Тема проекта")
        self.assertTrue(row["is_required"])
        self.assertEqual(row["options"], ["Учёба", "Работа", "Другое"])
        response = self.client.post(self.admin_detail(field_id), {"action": "delete"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.api.get(self.api_url).data["fields"], [])

    def test_new_fields_are_required_by_default_and_existing_optional_fields_stay_optional(self):
        old = create_program_field(self.program, is_required=False)
        self.assertTrue(self.client.get(self.admin_url).context["form"]["is_required"].value())
        response = self.api.post(
            self.api_url, {"label": "Новый вопрос", "field_type": "text", "options": []},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        fields = {row["label"]: row for row in response.data["fields"]}
        self.assertTrue(fields["Новый вопрос"]["is_required"])
        self.assertEqual(
            self.api.patch(self.detail(old.pk), {"label": "Старый вопрос"}, format="json").status_code,
            200,
        )
        old.refresh_from_db()
        self.assertFalse(old.is_required)

    def test_used_field_and_options_are_protected_in_both_editors(self):
        field = create_program_field(
            self.program, field_type="select", options=["А", "Б"], show_filter=True
        )
        answer = PartnerProgramFieldValue.objects.create(
            field=field, program_project=create_program_project(self.program), value_text="А"
        )
        detail = self.detail(field.pk)
        self.assertEqual(self.api.get(self.api_url).data["fields"][0]["answers_count"], 1)
        self.assertEqual(self.api.patch(detail, {"field_type": "text"}, format="json").status_code, 400)
        self.assertEqual(self.api.patch(detail, {"options": ["Б"]}, format="json").status_code, 400)
        self.assertEqual(self.api.delete(detail).status_code, 400)
        blocked = self.client.post(self.admin_detail(field.pk), {"action": "delete"})
        self.assertContains(blocked, "Нельзя удалить поле проекта", status_code=400)
        blocked = self.client.post(
            self.admin_detail(field.pk),
            {"label": field.label, "field_type": "select", "options": "Б"},
        )
        self.assertContains(blocked, "варианты с ответами", status_code=400)
        accepted = self.api.patch(detail, {"label": "Новое название"}, format="json")
        self.assertEqual(accepted.status_code, 200, accepted.data)
        answer.refresh_from_db()
        field.refresh_from_db()
        self.assertEqual(answer.value_text, "А")
        self.assertEqual(field.get_options_list(), ["А", "Б"])
        self.assertTrue(field.show_filter)

    def test_legacy_types_can_be_read_and_edited_but_cannot_be_enabled(self):
        for field_type, options in (("file", []), ("radio", ["А"])):
            with self.subTest(field_type=field_type):
                payload = {
                    "label": "Старое поле",
                    "field_type": field_type,
                    "is_required": True,
                    "options": options,
                }
                field = create_program_field(self.program, field_type=field_type, options=options)
                self.assertEqual(self.api.post(self.api_url, payload, format="json").status_code, 400)
                self.assertEqual(
                    self.client.post(self.admin_url, {**payload, "options": "\n".join(options)}).status_code, 400
                )
                self.assertEqual(
                    self.api.patch(self.detail(field.pk), {"is_required": True}, format="json").status_code, 400
                )
                self.assertEqual(
                    self.client.post(
                        self.admin_detail(field.pk),
                        {**payload, "is_required": "on", "options": "\n".join(options)},
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    self.api.patch(self.detail(field.pk), {"options": ["Новое"]}, format="json").status_code, 400
                )
                response = self.api.patch(self.detail(field.pk), {"label": "Новое название"}, format="json")
                self.assertEqual(response.status_code, 200, response.data)
                field.refresh_from_db()
                self.assertEqual(field.label, "Новое название")
                self.assertEqual(field.field_type, field_type)
                self.assertEqual(field.get_options_list(), options)

    def test_foreign_program_and_system_case_are_outside_the_editor(self):
        for field in (self.other_field, self.case):
            with self.subTest(field=field.pk):
                self.assertEqual(self.api.delete(self.detail(field.pk)).status_code, 404)
                self.assertEqual(self.client.get(self.admin_detail(field.pk)).status_code, 404)
        self.api.force_authenticate(self.outsider)
        self.client.force_login(self.outsider)
        self.assertEqual(self.api.get(self.api_url).status_code, 403)
        self.assertEqual(self.client.get(self.admin_url).status_code, 403)
