from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramFieldValue
from partner_programs.tests.helpers import (
    create_partner_program,
    create_program_field,
    create_program_project,
    create_program_member,
    project_apply_payload,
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

    def test_migration_snapshots_legacy_submitted_form_without_rewriting_answers(self):
        migration = import_module("partner_programs.migrations.0050_backfill_legacy_submitted_forms")
        draft = create_program_project(self.program)
        another = create_program_project(self.program, submitted=True)
        existing = create_program_project(self.program, submitted=True)
        existing_snapshot = {"sections": {"partners": False}, "fields": []}
        type(existing).objects.filter(pk=existing.pk).update(submitted_form=existing_snapshot)
        with connection.cursor() as cursor, patch.object(migration, "BATCH_SIZE", 1):
            schema_editor = SimpleNamespace(connection=connection, execute=cursor.execute)
            migration.snapshot_existing_submissions(apps, schema_editor)
            migration.snapshot_existing_submissions(apps, schema_editor)
        existing.refresh_from_db()
        another.refresh_from_db()
        self.assertIsNotNone(another.submitted_form)
        self.assertEqual(existing.submitted_form, existing_snapshot)

        self.link.refresh_from_db()
        draft.refresh_from_db()
        self.assertIsNone(draft.submitted_form)
        self.assertTrue(all(self.link.submitted_form["sections"].values()))
        rows = {row["id"]: row for row in self.link.submitted_form["fields"]}
        self.assertEqual(rows[self.case.pk]["options"], ["Выбранный кейс", "Свободный кейс"])
        self.assertFalse(rows[self.field.pk]["is_required"])
        self.assert_answers_preserved()

    def test_separate_field_edit_keeps_form_for_project_submitted_by_old_api(self):
        old_label = self.field.label
        self.assertIsNone(self.link.submitted_form)
        result = self.api.patch(
            reverse(
                "partner_programs:management-project-field",
                args=[self.program.pk, self.field.pk],
            ),
            {"label": "Изменённое поле"},
            format="json",
        )
        self.assertEqual(result.status_code, 200, result.data)
        self.assert_answers_preserved()
        field = next(row for row in self.link.submitted_form["fields"] if row["id"] == self.field.pk)
        self.assertEqual(field["label"], old_label)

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
                    "form-0-is_visible": "hide",
                    "vacancies": "hide",
                    "form-1-field_type": "text",
                    "form-1-is_required": "on",
                },
            )
            self.assertEqual(response.status_code, expected_status)
        state = self.snapshot()
        self.assertEqual(state["fields"][0]["label"], "Подпись из админки")
        self.assertFalse(state["fields"][0]["is_visible"])
        self.assertFalse(state["sections"]["vacancies"])
        stale = self.api.put(self.url, payload, format="json")
        self.assertEqual(stale.status_code, 409, stale.data)
        self.assert_answers_preserved()

    def test_visibility_uses_current_form_for_drafts_and_history_for_submitted(self):
        draft = create_program_project(self.program)
        draft_url = reverse("partner_programs:partner-program-project-fields", args=[draft.pk])
        submitted_url = reverse("partner_programs:partner-program-project-fields", args=[self.link.pk])
        self.assertIn(self.field.pk, {row["id"] for row in self.api.get(draft_url).data["fields"]})

        payload = self.payload()
        payload["fields"][0].update(is_visible=False, is_required=True)
        payload["sections"] = {"partners": False}
        response = self.api.put(self.url, payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["fields"][0]["can_delete"])
        self.assertFalse(response.data["fields"][0]["is_visible"])

        leader = APIClient()
        leader.force_authenticate(draft.project.leader)
        self.assertFalse(leader.get(draft_url).data["sections"]["partners"])
        self.assertNotIn(self.field.pk, {row["id"] for row in leader.get(draft_url).data["fields"]})
        hidden_write = leader.put(
            draft_url, [{"field_id": self.field.pk, "value_text": "Ответ"}], format="json"
        )
        self.assertEqual(hidden_write.status_code, 400, hidden_write.data)

        submitted = self.api.get(submitted_url).data
        self.assertTrue(submitted["sections"]["partners"])
        historical = next(row for row in submitted["fields"] if row["id"] == self.field.pk)
        self.assertEqual(historical["value"], "Ответ")
        self.assertFalse(historical["is_required"])

        restore = self.payload()
        restore["fields"][0]["is_visible"] = True
        self.assertEqual(self.api.put(self.url, restore, format="json").status_code, 200)
        self.assertIn(self.field.pk, {row["id"] for row in leader.get(draft_url).data["fields"]})
        self.assert_answers_preserved()

    def test_submission_validates_visible_required_fields_and_freezes_the_form(self):
        self.program.is_competitive = True
        self.program.save(update_fields=["is_competitive"])
        link = create_program_project(self.program)
        create_program_member(self.program, user=link.project.leader)
        participant = APIClient()
        participant.force_authenticate(link.project.leader)
        fields_url = reverse("partner_programs:partner-program-project-fields", args=[link.pk])
        submit_url = reverse("partner_programs:partner-program-project-submit", args=[link.pk])
        payload = self.payload()
        payload.pop("team_min_size")
        payload.pop("team_max_size")
        payload["fields"][0]["is_required"] = True
        self.assertEqual(self.api.put(self.url, payload, format="json").status_code, 200)
        result = participant.put(
            fields_url, [{"field_id": self.case.pk, "value_text": "Выбранный кейс"}], format="json"
        )
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(participant.post(submit_url).status_code, 400)

        payload = self.payload()
        payload.pop("team_min_size")
        payload.pop("team_max_size")
        payload["fields"][0]["is_visible"] = False
        self.assertEqual(self.api.put(self.url, payload, format="json").status_code, 200)
        result = participant.post(submit_url)
        self.assertEqual(result.status_code, 200, result.data)
        link.refresh_from_db()
        self.assertTrue(link.submitted)
        self.assertEqual([row["name"] for row in link.submitted_form["fields"]], ["case"])

        payload = self.payload()
        payload.pop("team_min_size")
        payload.pop("team_max_size")
        payload["fields"][0]["is_visible"] = True
        self.assertEqual(self.api.put(self.url, payload, format="json").status_code, 200)
        self.assertEqual([row["name"] for row in participant.get(fields_url).data["fields"]], ["case"])

    def test_file_and_url_types_and_program_section_on_apply(self):
        payload = self.payload()
        payload["fields"] += [
            {"label": "Презентация", "field_type": "file", "options": []},
            {"label": "Прототип", "field_type": "url", "options": []},
        ]
        response = self.api.put(self.url, payload, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        fields = {row["field_type"]: row["id"] for row in response.data["fields"]}
        user = create_user(is_active=True)
        create_program_member(self.program, user=user)
        participant = APIClient()
        participant.force_authenticate(user)
        apply_url = reverse("partner_programs:partner-program-project-apply", args=[self.program.pk])
        result = participant.get(apply_url)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertTrue(result.data["sections"]["program_data"])
        self.assertEqual({"file", "url"} - {row["field_type"] for row in result.data["program_fields"]}, set())

        values = [
            {"field_id": fields["file"], "value_text": "https://example.com/slides.pdf"},
            {"field_id": fields["url"], "value_text": "javascript:alert(1)"},
        ]
        result = participant.post(apply_url, project_apply_payload(program_field_values=values), format="json")
        self.assertEqual(result.status_code, 400, result.data)
        values[1]["value_text"] = "https://example.com/prototype"
        result = participant.post(apply_url, project_apply_payload(program_field_values=values), format="json")
        self.assertEqual(result.status_code, 201, result.data)
        link_url = reverse("partner_programs:partner-program-project-fields", args=[result.data["program_link_id"]])
        self.assertEqual(
            {row["value"] for row in participant.get(link_url).data["fields"] if row["value"]},
            {row["value_text"] for row in values},
        )

        payload = self.payload()
        payload["sections"] = {"program_data": False}
        self.assertEqual(self.api.put(self.url, payload, format="json").status_code, 200)
        self.assertEqual([row["name"] for row in participant.get(apply_url).data["program_fields"]], ["case"])

    def test_other_program_organizer_cannot_read_or_save(self):
        payload = self.payload()
        self.api.force_authenticate(create_user(is_active=True))
        self.assertEqual(self.api.get(self.url).status_code, 403)
        self.assertEqual(self.api.put(self.url, payload, format="json").status_code, 403)
