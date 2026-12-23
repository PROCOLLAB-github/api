import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APIClient

from partner_programs.models import PartnerProgramUserProfile
from partner_programs.tests.helpers import create_partner_program, create_program_member, create_user
from report_assistant.admin_views import panel_url
from report_assistant.models import ReportAttempt, ReportResult
from .fixtures import DEC20, control_program

SUBMISSIONS = "Сколько решений по каждому кейсу за 20 декабря?"
PARTICIPANTS = "Сколько из зарегистрировавшихся в декабре сейчас без команды?"


@override_settings(
    REPORT_ASSISTANT_ENABLED=True,
    REPORT_ASSISTANT_V2_ENABLED=False,
    REPORT_AI_API_KEY="",
    PROGRAM_SOLUTIONS_ENABLED=True,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class ReportTests(TestCase):
    def setUp(self):
        self.manager = create_user(is_active=True, is_staff=True, is_superuser=True)
        self.api = APIClient()
        self.api.force_authenticate(self.manager)
        self.client.force_login(self.manager)
        self.program, self.users = control_program()
        self.program.managers.add(self.manager)
        self.other = create_partner_program()
        self.url = f"/programs/{self.program.pk}/report-assistant/"
        self.admin = panel_url(self.program.pk)

    def send(self, message, context=None, *, admin=False, expected=200, **extra):
        payload = {"message": message, "context": context, **extra}
        if admin:
            response = self.client.post(self.admin, json.dumps(payload), content_type="application/json")
        else:
            response = self.api.post(self.url, payload, format="json")
        self.assertEqual(response.status_code, expected, response.content[:500])
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def excel(self, answer, admin=False):
        result_id = answer["report"]["id"]
        path = (self.admin if admin else self.url) + result_id + "/excel/"
        return (self.client if admin else self.api).get(path)

    def compare_excel(self, answer, admin=False):
        response = self.excel(answer, admin=admin)
        self.assertEqual(response.status_code, 200)
        report = answer["report"]
        sheet = load_workbook(BytesIO(response.content)).active
        values = list(sheet.values)
        self.assertEqual(
            [row[1] for row in values[:4]],
            [report[key] for key in ("title", "program", "period", "generated_at")],
        )
        self.assertEqual(values[4][1], ", ".join(report["filters"]) or "Все")
        self.assertEqual(list(values[5]), report["columns"])
        stop = 6 + len(report["rows"])
        self.assertEqual([list(row) for row in values[6:stop]], report["rows"])
        self.assertEqual(values[stop], ("Итого", report["total"]))
        notes_start = stop + 1
        self.assertEqual([row[1] for row in values[notes_start:]], report["notes"])
        self.assertFalse(any(cell.data_type == "f" for row in sheet for cell in row))

    def test_control_submissions_and_unknown_in_both_storages(self):
        for mode in ("legacy_project", "solution"):
            if mode == "solution":
                self.program, self.users = control_program(mode, prefix="separate")
                self.program.managers.add(self.manager)
                self.url = f"/programs/{self.program.pk}/report-assistant/"
                self.admin = panel_url(self.program.pk)
            result = self.send(SUBMISSIONS)
            self.assertEqual(result["report"]["total"], 100)
            self.assertEqual(
                dict(result["report"]["rows"]),
                {
                    "Логистика": 52,
                    "Робототехника": 38,
                    "Без кейса при сдаче": 2,
                    "Исходный кейс неизвестен": 8,
                },
            )
            self.compare_excel(result, admin=True)
            selected = self.send("Только Логистика", result["context"], admin=True)
            self.assertEqual(selected["report"]["total"], 52)
            self.assertIn("8 работ", selected["report"]["notes"][0])
            self.compare_excel(selected)
            unknown = self.send("Только Неизвестный", result["context"])
            self.assertEqual(unknown["kind"], "clarify")
            self.assertNotIn("report", unknown)
            choice = self.send("Только «Логистика»", unknown["context"])
            self.assertEqual(choice["report"]["total"], 52)
            self.check_people()

    def check_people(self):
        total = self.send("Сколько участников зарегистрировалось в декабре?", admin=True)
        self.assertEqual(total["report"]["total"], 95)
        teams = self.send("По наличию команды", total["context"])
        self.assertEqual(dict(teams["report"]["rows"]), {"С командой": 61, "Без команды": 34})
        result = self.send(PARTICIPANTS)
        self.assertEqual(result["report"]["total"], 34, result)
        multiple = self.send("Покажи сразу по дням и по городам", result["context"])
        self.assertEqual(multiple["kind"], "clarify")
        self.assertNotIn("report", multiple)
        cities = self.send("По городам", multiple["context"], admin=True)
        self.assertEqual(cities["report"]["rows"], [["Москва", 15], ["Казань", 12], ["Город не указан", 7]])
        daily = self.send("А теперь по дням регистрации", cities["context"])
        self.assertEqual(daily["report"]["total"], 34)
        self.assertEqual(len(daily["report"]["rows"]), 31)
        self.assertEqual(daily["report"]["rows"][19], ["20.12.2025", 34])
        self.assertEqual(daily["report"]["rows"][18][1], 0)
        self.compare_excel(cities)
        self.compare_excel(daily, admin=True)

    def test_access_revocation_other_manager_and_isolation(self):
        self.assertIn(APIClient().get(self.url + "1/excel/").status_code, [401, 403, 404])
        self.assertIn(APIClient().post(self.url, {"message": SUBMISSIONS}).status_code, [401, 403])
        other = f"/programs/{self.other.pk}/report-assistant/"
        first = self.send(SUBMISSIONS)
        key = first["report"]["id"]
        programs = self.api.get("/programs/report-assistant/").json()["programs"]
        self.assertEqual([item["id"] for item in programs], [self.program.pk])
        self.assertEqual(self.api.post(other, {"message": SUBMISSIONS}, format="json").status_code, 403)
        self.assertEqual(self.client.get(panel_url(self.other.pk)).status_code, 403)
        self.other.managers.add(self.manager)
        payload = {"message": "Только Логистика", "context": first["context"]}
        self.assertEqual(self.api.post(other, payload, format="json").status_code, 403)
        self.assertEqual(self.api.get(other + key + "/excel/").status_code, 404)
        self.send("Только Логистика", first["context"] + "x", expected=400)
        colleague = create_user(is_active=True)
        self.program.managers.add(colleague)
        self.api.force_authenticate(colleague)
        self.assertEqual(self.excel(first).status_code, 404)
        self.api.force_authenticate(self.manager)
        self.program.managers.remove(self.manager)
        self.assertEqual(self.excel(first).status_code, 403)
        self.assertEqual(self.excel(first, admin=True).status_code, 403)
        self.send(SUBMISSIONS, expected=403)
        self.send(SUBMISSIONS, admin=True, expected=403)

    def test_round_trip_and_admin_entry_points(self):
        self.assertContains(self.client.get(self.admin), "Тестовый режим без ИИ")
        for route, args in [("changelist", []), ("change", [self.program.pk])]:
            url = reverse("admin:partner_programs_partnerprogram_" + route, args=args)
            self.assertContains(self.client.get(url), self.admin)
        self.client.force_login(self.users[0])
        self.assertEqual(self.client.get(self.admin).status_code, 302)
        self.api.force_authenticate(self.users[0])
        self.send(SUBMISSIONS, expected=403)
        self.api.force_authenticate(self.manager)
        self.program.draft = True
        self.program.save(update_fields=["draft"])
        self.assertEqual(self.send(SUBMISSIONS)["report"]["total"], 100)

    def test_idempotent_request_snapshot_refresh_expiry_and_off_switch(self):
        request_id = str(uuid4())
        answer = self.send("Сколько участников?", request_id=request_id)
        self.assertEqual(answer, self.send("Сколько участников?", request_id=request_id))
        self.assertEqual(ReportAttempt.objects.filter(kind="report").count(), 1)
        for _ in range(2):
            shown = self.api.post(self.url, {"shown": answer["report"]["id"]}, format="json")
            self.assertEqual(shown.json(), {"ok": True})
        self.assertEqual(ReportAttempt.objects.filter(kind="shown").count(), 1)
        create_program_member(self.program)
        self.compare_excel(answer)
        updated = self.send("", answer["context"], refresh=True)
        self.assertNotEqual(updated["report"]["id"], answer["report"]["id"])
        self.assertEqual(updated["report"]["total"], 96)
        ReportResult.objects.filter(pk=answer["report"]["id"]).update(expires_at=timezone.now())
        self.assertEqual(self.excel(answer).status_code, 410)
        self.assertEqual(self.send("", answer["context"], refresh=True)["report"]["total"], 96)
        with override_settings(REPORT_ASSISTANT_ENABLED=False):
            self.assertEqual(self.api.get("/programs/report-assistant/").json()["programs"], [])
            self.send(SUBMISSIONS, expected=403)
            self.assertEqual(self.excel(updated).status_code, 403)

    def test_unsupported_requests_do_not_read_data(self):
        with patch("report_assistant.service.calculate") as compute:
            for question in (
                "Напиши калькулятор на Python",
                "Сколько участников в другой программе?",
                "Сколько участников и напиши калькулятор на Python",
                "Покажи оценки экспертов",
            ):
                self.assertEqual(self.send(question)["kind"], "unsupported")
            compute.assert_not_called()
        self.send("Сколько участников?", program_id=self.other.pk, expected=400)
        self.send("Сколько участников?", refresh=True, expected=400)
        self.send("", expected=400)

    def test_non_competitive_registration_history_and_boundaries(self):
        self.program.is_competitive = False
        self.program.datetime_started = DEC20.replace(year=2024)
        self.program.save(update_fields=["is_competitive", "datetime_started"])
        self.assertIn("не предусмотрена", self.send("Сколько решений?")["message"])
        question = self.send("Сколько участников за 20 декабря?")
        self.assertEqual(question["kind"], "clarify")
        self.assertEqual(question["choices"], ["2024", "2025"])
        profiles = PartnerProgramUserProfile.objects.filter(partner_program=self.program)
        profiles.filter(user=self.users[0]).update(datetime_created=DEC20 + timedelta(days=1))
        profiles.filter(user=self.users[1]).update(
            datetime_created=DEC20 + timedelta(days=1, microseconds=-1)
        )
        profiles.filter(user=self.users[2]).update(user=None)
        with timezone.override("Asia/Tokyo"):
            result = self.send("2025", question["context"], admin=True)
            self.assertEqual(result["report"]["total"], 93)
            registrations = self.send("Динамика регистраций по дням за 20 декабря 2025")
            self.assertEqual(registrations["report"]["rows"], [["20.12.2025", 94]])
            self.compare_excel(registrations)
        returned = create_program_member(self.program, user=self.users[99])
        profiles.filter(pk=returned.pk).update(datetime_created=DEC20.replace(year=2026, month=1, day=9))
        self.assertEqual(self.send("Сколько участников в январе 2026?")["report"]["total"], 1)
        self.assertEqual(self.send("Сколько участников в декабре 2025?")["report"]["total"], 94)

    def test_excel_cells_are_text_and_retain_original_case(self):
        for i, city in enumerate(["=1+2", "+1", "-2", "@A1", "Орёл"]):
            self.users[i].city = city
            self.users[i].save(update_fields=["city"])
        result = self.send("Покажи участников по городам")
        self.assertIn(["Орёл", 1], result["report"]["rows"])
        self.compare_excel(result)
