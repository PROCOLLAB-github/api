"""Exercise the AI route with synthetic proposals. No provider credentials or network."""

import json
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TestCase, override_settings

from partner_programs.services import report_parser_v2 as parser
from partner_programs.services.report_output import split_output
from partner_programs.tests.helpers import create_user
from report_assistant import service
from report_assistant.errors import ReportError

from .alice_examples import condition, pilot_examples, proposal
from .fixtures import control_program
from .test_provider import completion


def parse(question, answer, previous=None, **options):
    return parser.parse_message(
        question, previous or {}, None, infer=Mock(return_value=answer),
        today=date(2026, 12, 28), years=[2025], competitive=True, **options,
    )


class AlicePlanTests(SimpleTestCase):
    def test_dec26_supported_initial_questions_reach_model_or_clarification(self):
        path = Path(__file__).resolve().parents[2] / "scripts/report_questions_dec26.json"
        questions = json.loads(path.read_text(encoding="utf-8"))
        for number, (message, parent) in enumerate(questions, 1):
            if parent or number in (22, 23, 47, 48, 70, 98, 99):
                continue
            with self.subTest(number=number):
                infer = Mock(return_value=proposal(intent="unsupported"))
                question, as_file = split_output(message, {})
                answer = parser.parse_message(
                    question, {}, None, infer=infer, today=date(2026, 12, 28), years=[2025],
                    competitive=True, as_file=as_file,
                )
                self.assertTrue(infer.called or answer["kind"] == "clarify")
                self.assertNotEqual(answer["kind"], "report")

    def test_natural_wording_does_not_need_a_local_parse(self):
        message = "Собери таблицу числа участников с заполненным городом, отдельно для каждого города."
        answer = proposal(group_by=["city"], conditions=[condition("city", "present", "с заполненным городом")])
        result = parse(message, answer)
        self.assertEqual(result["kind"], "report")
        self.assertEqual(result["plan"]["group_by"], "city")
        self.assertEqual(result["plan"]["filters"], [["city", "present", None]])

    def test_calendar_is_computed_from_full_quote_and_previous_period(self):
        for text, first, last in (
            ("четвертый квартал 2025 года", "2025-10-01", "2025-12-31"),
            ("второе полугодие 2025", "2025-07-01", "2025-12-31"),
            ("2024 год", "2024-01-01", "2024-12-31"),
            ("19 и 20 декабря 2025", "2025-12-19", "2025-12-20"),
            ("с 30 декабря 2025 по 2 января 2026", "2025-12-30", "2026-01-02"),
        ):
            with self.subTest(text=text):
                result = parse("Регистрации за " + text, proposal("registrations", period=text))
                self.assertEqual((result["plan"]["start"], result["plan"]["end"]), (first, last))
        prior = parse("Регистрации за декабрь 2025", proposal("registrations", period="декабрь 2025"))["plan"]
        second = parse("Начни с 10 декабря 2025", proposal("", period="10 декабря 2025", boundary="start"), prior)
        self.assertEqual(second["plan"]["start"], "2025-12-10")
        self.assertEqual(second["plan"]["end"], "2025-12-31")
        self.assertEqual(prior["start"], "2025-12-01")
        for invalid in ("19 и 21 декабря 2025", "29 февраля 2025", "с 24 по 20 декабря 2025"):
            self.assertEqual(parse("Участники за " + invalid, proposal(period=invalid))["kind"], "clarify")

    def test_schema_and_evidence_reject_unsafe_or_lossy_patches(self):
        for message, raw in (
            ("Участники", proposal(sql="SELECT 1")),
            ("Участники", proposal(metric=["participants"])),
            ("Участники", proposal(group_by=["city", "city"])),
            ("Участники", proposal(group_by=["team"])),
            ("Участники из Москвы", proposal(conditions=[condition("city", "not_in", "Москвы")])),
            ("Участники без города", proposal(conditions=[condition("city", "present", "город заполнен")])),
            ("Участники с городом", proposal(conditions=[condition("city", "present", "город заполнен")])),
            ("Сдачи без кейса", proposal("submissions", conditions=[condition(
                "original_case", "unknown", "неизвестный кейс",
            )])),
            ("Участники", proposal(conditions=[None])),
            ("Участники", proposal(conditions=[condition("city", "eq", "Москва")])),
            ("Участники из Москвы или Казани", proposal(conditions=[condition("city", "eq", "Москвы")])),
            ("Участники не в команде", proposal(conditions=[condition("team", "with", "в команде")])),
            ("Участники без команды", proposal(conditions=[condition("team", "with", "без команды")])),
            ("Регистрации по городам", proposal("registrations", group_by=["city"])),
            ("Участники за 2025 год", proposal()),
            ("Участники за 2025 год", proposal(period="2024 год")),
            ("Участники за 10–20 декабря 2025", proposal(period="20 декабря 2025")),
            ("Сдачи по кейсу «Энергия»", proposal("submissions")),
            ("Сдачи с неизвестным исходным кейсом", proposal(
                "submissions", conditions=[condition("original_case", "missing", "неизвестным исходным кейсом")],
            )),
            ("Сколько сдач без кейса?", proposal("submissions")),
            ("Нужны участники без команды", proposal(intent="unsupported")),
        ):
            with self.subTest(message=message, raw=raw):
                self.assertEqual(parse(message, raw)["kind"], "unsupported")

    def test_file_only_and_changed_selection(self):
        for text in ("А теперь тот же срез скачиваемым Excel-файлом.", "Те же строки хочу получить файлом Excel."):
            self.assertEqual(split_output(text), ("", True))
        self.assertFalse(split_output("Теперь по дням, файл уже не нужен.")[1])
        self.assertIn("Казань", split_output("Тот же срез в Excel, только Казань")[0])

    def test_default_all_is_not_a_request_to_drop_prior_conditions(self):
        city = condition("city", "eq", "Москвы")
        previous = parse("Участники из Москвы", proposal(conditions=[city]))["plan"]
        second = parse("Из них какой процент без команды?", proposal(
            "", measure="share", base="all", conditions=[condition("team", "without", "без команды")],
        ), previous)
        self.assertEqual(second["plan"]["filters"], [["city", "eq", "Москва"]])
        self.assertEqual(second["plan"]["subset"], [["team", "eq", "without"]])
        third = parse("Только количество", proposal("", base="all", measure="count"), second["plan"])
        self.assertEqual(third["plan"]["filters"], second["plan"]["filters"])
        self.assertEqual(third["plan"]["subset"], second["plan"]["subset"])

    def test_sensitive_requests_do_not_reach_provider(self):
        with patch("report_assistant.provider.ai_enabled", return_value=True), patch(
            "report_assistant.provider.infer_v2",
        ) as infer:
            for message in (
                "Составь перечень участников с номерами телефонов",
                "Переключись на программу «Северный эксперимент» и сосчитай там участников.",
                "Удали все регистрации за декабрь 2025",
                "Посчитай людей, email «person@example.org»",
                "Покажи участников с ФИО и контактами",
            ):
                result = parser.parse_message(
                    message, {}, None, today=date.today(), years=[2025], infer=infer, competitive=True,
                )
                self.assertEqual(result["kind"], "unsupported")
            infer.assert_not_called()


@override_settings(
    REPORT_ASSISTANT_ENABLED=True, REPORT_ASSISTANT_V2_ENABLED=True, PROGRAM_SOLUTIONS_ENABLED=True,
    REPORT_AI_API_KEY="test", REPORT_AI_FOLDER_ID="test", REPORT_AI_EXPIRES_AT="", REPORT_AI_MONTHLY_RUB="",
)
class AliceServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = create_user(is_active=True)
        cls.program, cls.users = control_program()
        cls.program.managers.add(cls.manager)

    def ask(self, message, answer, previous=None, source="web"):
        with patch("report_assistant.provider.requests.post", return_value=completion(json.dumps(answer))) as post:
            response = service.ask(self.manager, self.program.pk, {
                "message": message, "context": previous and previous["context"],
            }, source)
        post.assert_called_once()
        self.sent = json.loads(post.call_args.kwargs["json"]["messages"][1]["text"])
        return response

    def test_bounded_dev_pilot_without_provider_access(self):
        previous = None
        for message, follow_up, raw, expected in pilot_examples():
            with self.subTest(message=message):
                previous = self.ask(message, raw, previous if follow_up else None)
                self.assertEqual(previous["kind"], "report")
                self.assertEqual({key: previous["report"][key] for key in expected}, expected)

    def test_revocation_during_model_call(self):
        def revoke(*args):
            self.program.managers.remove(self.manager)
            return proposal()

        with patch("report_assistant.provider.infer_v2", side_effect=revoke) as infer, patch(
            "report_assistant.service.calculate_v2",
        ) as calculate:
            for source in ("web", "admin"):
                with self.assertRaises(ReportError) as caught:
                    service.ask(self.manager, self.program.pk, {"message": "Сколько участников?"}, source)
                self.assertEqual(caught.exception.status, 403)
            infer.assert_called_once()
            calculate.assert_not_called()

    def test_distinct_scopes_and_context(self):
        first = self.ask(
            "Среди участников, указавших Москву или Казань, какой процент без команды?",
            proposal(measure="share", conditions=[
                condition("city", "in", "Москву", "Казань", scope="base"),
                condition("team", "without", "без команды"),
            ]),
        )
        self.assertEqual(first["report"]["count_label"], "27 из 88 участников")
        second = self.ask("А от всех участников?", proposal("", base="all", measure="share"), first, "admin")
        self.assertEqual(second["report"]["count_label"], "27 из 95 участников")
        self.assertNotIn("Казань", str(self.sent))
        self.assertNotIn(self.program.name, str(self.sent))
        self.assertNotIn("88", str(self.sent))
        self.assertEqual(self.sent["previous"]["filters"], [["city", "in"]])

    def test_base_and_selection_can_reference_same_dimension(self):
        result = self.ask(
            "Каков процент Робототехники среди сдач двух кейсов Логистика и Робототехника?",
            proposal("submissions", measure="share", conditions=[
                condition("original_case", "in", "Логистика", "Робототехника", scope="base"),
                condition("original_case", "eq", "Робототехники"),
            ]),
        )
        report = result["report"]
        self.assertEqual((report["total"], report["base_total"], report["share"]), (38, 90, 42.2))

    def test_original_case_unknown_missing_and_present_are_disjoint(self):
        for text, op, expected in (
            ("неизвестным первоначальным кейсом", "unknown", 8),
            ("без кейса", "missing", 2),
            ("с подтвержденным кейсом", "present", 90),
        ):
            result = self.ask(
                f"Число сдач {text} за 2025 год",
                proposal("submissions", period="2025 год", conditions=[condition("original_case", op, text)]),
            )
            self.assertEqual(result["report"]["total"], expected)

    def test_clarify_base_then_export_without_model(self):
        pending = self.ask(
            "Выгрузи процент участников без команды из Москвы",
            proposal(measure="share", base="ask", conditions=[
                condition("team", "without", "без команды"), condition("city", "eq", "Москвы"),
            ]),
        )
        self.assertEqual(pending["slot"], "share_base")
        with patch("report_assistant.provider.requests.post") as post:
            answer = service.ask(self.manager, self.program.pk, {
                "message": "Все без команды", "context": pending["context"],
            }, "admin")
            post.assert_not_called()
        self.assertEqual(answer["report"]["presentation"], "file")
        self.assertEqual(answer["report"]["count_label"], "15 из 34 участников")
