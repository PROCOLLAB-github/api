import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import Mock, patch

import requests
from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from partner_programs.services import report_parser
from partner_programs.tests.helpers import create_partner_program, create_user
from report_assistant import provider, service
from report_assistant.calculations import MSK
from report_assistant.errors import ReportError
from report_assistant.models import MonthlySpend, ReportAttempt


def structured(**changes):
    fields = {
        "intent": "report",
        "report": "participants",
        "period": "",
        "group_by": [],
        "case": "",
        "city": "",
        "team": "",
        "clear": [],
    }
    return json.dumps({**fields, **changes}, ensure_ascii=False)


def completion(text, incoming=2000, outgoing=200):
    response = Mock()
    response.status_code = 200
    response.json.return_value = {
        "result": {
            "alternatives": [{"message": {"text": text}, "status": "ALTERNATIVE_STATUS_FINAL"}],
            "usage": {"inputTextTokens": str(incoming), "completionTokens": str(outgoing)},
        }
    }
    return response


@override_settings(
    REPORT_ASSISTANT_ENABLED=True,
    REPORT_ASSISTANT_V2_ENABLED=False,
    REPORT_AI_API_KEY="test-key",
    REPORT_AI_FOLDER_ID="test-folder",
    REPORT_AI_EXPIRES_AT="",
    REPORT_AI_MONTHLY_RUB="",
    REPORT_AI_INPUT_MICRORUB=100,
    REPORT_AI_OUTPUT_MICRORUB=200,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class ProviderTests(TestCase):
    def setUp(self):
        self.program = create_partner_program(name="Недоступное модели название")
        self.manager = create_user(is_active=True)
        self.program.managers.add(self.manager)
        post = patch("report_assistant.provider.requests.post")
        self.post = post.start()
        self.addCleanup(post.stop)
        self.post.return_value = completion(structured())

    def query(self, text="Сколько участников?", **extra):
        return service.ask(self.manager, self.program.pk, {"message": text, **extra}, "web")

    def test_allowed_payload_and_exact_cost(self):
        report = self.query()["report"]
        self.assertEqual(report["total"], 0)
        data = self.post.call_args.kwargs
        self.assertEqual(data["headers"]["x-data-logging-enabled"], "false")
        self.assertFalse(data["allow_redirects"])
        self.assertEqual(data["json"]["modelUri"], "gpt://test-folder/aliceai-llm-flash")
        schema = data["json"]["jsonSchema"]["schema"]
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(
            json.loads(data["json"]["messages"][1]["text"]),
            {"message": "Сколько участников?", "previous": {}},
        )
        self.assertNotIn(self.program.name, str(data))
        self.assertNotIn(self.manager.email, str(data))
        self.assertEqual(MonthlySpend.objects.get().spent_microrub, 240000)
        attempt = ReportAttempt.objects.get()
        self.assertEqual((attempt.input_tokens, attempt.output_tokens), (2000, 200))
        self.assertNotIn("Сколько участников", str(vars(attempt)))

    def test_strict_reply_keeps_team_filter_when_grouping_changes(self):
        self.post.return_value = completion(structured(team="without"), 399, 42)
        first = self.query("Сколько участников без команды?")
        self.assertIn("Без команды", first["report"]["filters"])
        second = self.query("Разбей по городам", context=first["context"])
        self.assertIn("Без команды", second["report"]["filters"])
        self.assertEqual(second["report"]["columns"][0], "Город")
        self.post.assert_called_once()

    def test_model_values_are_grounded_and_resets_are_explicit(self):
        message = "Сколько решений по каждому кейсу за 20 декабря?"
        raw = json.loads(structured(report="submissions", period="20 декабря", group_by=["case"]))
        self.assertEqual(
            report_parser.model_patch(raw, message),
            {"intent": "report", "report": "submissions", "period": "20 декабря", "group_by": ["case"]},
        )
        self.assertEqual(
            report_parser.model_patch(
                json.loads(structured(report="", clear=["team"])), "Без фильтра по команде"
            ),
            {"intent": "report", "team": None},
        )
        for extra in (
            {"case": "each case"},
            {"clear": ["report"]},
            {"clear": ["team", "team"]},
            {"clear": ["team"], "team": "with"},
            {"program_id": 45},
            {"group_by": ""},
            {"case": None},
            {"city": []},
            {"intent": "other"},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                report_parser.model_patch({**raw, **extra}, message)
        self.post.return_value = completion(structured(clear=["team"]))
        self.assertEqual(self.query()["kind"], "unsupported")

    def test_expired_pilot_switches_to_local_parsing_without_spending(self):
        now = timezone.now()
        with override_settings(REPORT_AI_EXPIRES_AT=(now + timedelta(days=1)).isoformat()):
            self.assertEqual(service.program_list(self.manager)["mode"], "ai")
        for expiry in (now.isoformat(), "invalid", "2026-12-30T19:48:45"):
            with self.subTest(expiry=expiry), override_settings(REPORT_AI_EXPIRES_AT=expiry):
                self.assertEqual(service.program_list(self.manager)["mode"], "local")
                self.assertEqual(self.query()["kind"], "report")
        self.post.assert_not_called()
        self.assertFalse(MonthlySpend.objects.exists())

    def test_rejected_schema_keeps_budget_and_timeout_preserves_reservation(self):
        self.post.return_value.status_code = 400
        with self.assertRaises(ReportError), self.assertLogs("report_assistant.provider", "WARNING"):
            self.query()
        self.assertEqual(MonthlySpend.objects.get().spent_microrub, 0)
        self.post.side_effect = requests.Timeout()
        with self.assertRaises(ReportError):
            self.query()
        reserved = provider._reservation(self.post.call_args.kwargs["json"])
        self.assertGreater(reserved, 240000)
        self.assertLess(reserved, 3369600)
        self.assertEqual(MonthlySpend.objects.get().spent_microrub, reserved)
        self.assertTrue(ReportAttempt.objects.filter(cost_uncertain=True, cost_microrub=reserved).exists())

    @override_settings(REPORT_AI_MONTHLY_RUB="10")
    def test_small_request_fits_remaining_limit_after_legacy_reservation(self):
        month = timezone.now().astimezone(MSK).date().replace(day=1)
        MonthlySpend.objects.create(month=month, spent_microrub=6630400)
        self.assertEqual(self.query()["kind"], "report")
        self.assertEqual(MonthlySpend.objects.get().spent_microrub, 6630400 + 240000)

    def test_never_send_contacts_or_unrelated_requests(self):
        for text in (
            "Сколько участников с email someone@example.com?",
            "Напиши калькулятор на Python",
            "Сколько участников в программе № 312?",
            "Сколько участников и напиши калькулятор?",
        ):
            self.assertEqual(self.query(text)["kind"], "unsupported")
        self.post.assert_not_called()
        self.assertFalse(MonthlySpend.objects.exists())

    def test_invalid_model_payload_and_timeout_do_not_return_model_text(self):
        for text in (
            '{"intent":"report","report":"participants","program_id":7}',
            '{"intent":"report","report":"participants"}',
            "Произвольный ответ",
            "[]",
        ):
            self.post.return_value = completion(text)
            with self.assertRaises(ReportError) as caught:
                self.query()
            self.assertEqual(caught.exception.status, 503)
            self.assertNotIn(text, caught.exception.detail)
        self.post.side_effect = requests.Timeout()
        with self.assertRaises(ReportError) as caught:
            self.query()
        self.assertEqual(caught.exception.status, 503)
        self.assertTrue(ReportAttempt.objects.filter(kind="error", cost_uncertain=True).exists())
        self.post.side_effect = None
        self.post.return_value = completion(structured())
        self.assertEqual(self.query(retry=True)["kind"], "report")
        self.assertTrue(ReportAttempt.objects.filter(retry=True, kind="report").exists())

    def test_budget_exhaustion_and_no_rebilling_on_download(self):
        report = self.query()["report"]
        with override_settings(REPORT_AI_MONTHLY_RUB="0.24"):
            with self.assertRaises(ReportError) as caught:
                self.query()
            self.assertEqual(caught.exception.status, 429)
            self.assertIn("Готовые отчеты", caught.exception.detail)
            self.assertEqual(
                service.download(self.manager, self.program.pk, report["id"], "admin").status_code, 200
            )
        self.post.assert_called_once()
        self.assertEqual(MonthlySpend.objects.get().reserved_microrub, 0)
        self.assertEqual(ReportAttempt.objects.filter(kind="report").count(), 1)
        self.assertEqual(ReportAttempt.objects.filter(kind="download").count(), 1)

    def test_competing_reservations_release_and_warning(self):
        month = timezone.now().astimezone(MSK).date().replace(day=1)
        provider.reserve(month, 90, 100)
        with self.assertRaises(ReportError):
            provider.reserve(month, 11, 100)
        with self.assertLogs("report_assistant.provider", level="WARNING") as logs:
            provider.settle(month, 90, 80, 100)
            provider.reserve(month, 20, 100)
            provider.settle(month, 20, 20, 100)
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(MonthlySpend.objects.get().spent_microrub, 100)


@skipUnless(connection.vendor == "postgresql", "Параллельная запись с блокировкой строки требует PostgreSQL")
class ConcurrentBudgetTests(TransactionTestCase):
    def test_only_one_of_two_overlapping_requests_reserves_the_last_allowance(self):
        month = timezone.now().astimezone(MSK).date().replace(day=1)
        MonthlySpend.objects.create(month=month)
        ready = Barrier(2)

        def reserve_once():
            close_old_connections()
            try:
                ready.wait(timeout=10)
                provider.reserve(month, 80, 100)
                return True
            except ReportError as error:
                self.assertEqual(error.status, 429)
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: reserve_once(), range(2)))
        self.assertCountEqual(outcomes, [True, False])
        self.assertEqual(MonthlySpend.objects.get().reserved_microrub, 80)
