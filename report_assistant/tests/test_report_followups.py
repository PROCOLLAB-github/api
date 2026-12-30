"""Regression coverage for refusals and unnecessary questions, with the network disabled."""

from datetime import date
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from partner_programs.services import report_parser_v2
from partner_programs.services.report_output import split_output
from partner_programs.tests.helpers import create_user

from .alice_examples import condition, proposal
from .fixtures import control_program


def parse(text, raw, prior=None):
    return report_parser_v2.parse_message(
        text, prior or {}, None, infer=Mock(return_value=raw), competitive=True,
        today=date(2026, 12, 31), years=[2024, 2025],
    )


class CalendarAndEvidenceTests(SimpleTestCase):
    def test_same_period_rejects_missing_conflicting_or_ambiguous_context(self):
        prior = parse("Участники за май 2025", proposal(period="май 2025"))["plan"]
        for wording, context, proposal_changes in (
            ("Сколько участников за этот же период?", None, {}),
            ("Сколько участников в тот же день?", prior, {}),
            ("Сколько участников за этот же период и за апрель?", prior, {"period": "апрель"}),
            ("Сколько участников за тот же период с 3 мая?", prior, {"boundary": "start"}),
            ("Сколько участников за этот же период и в тот же день?", prior, {}),
        ):
            with self.subTest(wording=wording):
                result = parse(wording, proposal(measure="count", **proposal_changes), context)
                self.assertNotEqual(result["kind"], "report")

    def test_calendar_variants_and_duration(self):
        for phrase, wanted in (
            ("20-го марта 2025 года", ("2025-03-20", "2025-03-20")),
            ("последний квартал 2024 года", ("2024-10-01", "2024-12-31")),
            ("2024 год целиком", ("2024-01-01", "2024-12-31")),
            ("сутки до 01.03.2024", ("2024-02-29", "2024-02-29")),
            ("неделю с 26 февраля по 3 марта 2024", ("2024-02-26", "2024-03-03")),
            ("3 дня с 19 по 21 декабря 2025", ("2025-12-19", "2025-12-21")),
        ):
            with self.subTest(phrase=phrase):
                period = phrase[phrase.index("с "):] if "с " in phrase else phrase
                raw = proposal("registrations", period=period, boundary="end" if "сутки" in phrase else "")
                plan = parse(f"Сколько регистраций за {phrase}?", raw)["plan"]
                self.assertEqual((plan["start"], plan["end"]), wanted)
        for wording in ("два дня", "неделю", "5 дней"):
            raw = proposal("registrations", period="с 19 по 21 декабря 2025")
            self.assertNotEqual(parse(f"Регистрации за {wording} с 19 по 21 декабря 2025", raw)["kind"], "report")

    def test_prior_year_and_endpoint_edits_require_unambiguous_context(self):
        prior = parse("Регистрации за второе полугодие 2024", proposal(
            "registrations", period="второе полугодие 2024",
        ))["plan"]
        reply = proposal("registrations", period="первое полугодие того же года")
        first = parse("За первое полугодие того же года", reply, prior)["plan"]
        self.assertEqual((first["start"], first["end"]), ("2024-01-01", "2024-06-30"))
        changed = parse("Измени начало периода на 03.02.2024", None, first)["plan"]
        self.assertEqual((changed["start"], changed["end"]), ("2024-02-03", "2024-06-30"))
        extended = parse("Продли период до 3 июля 2024 включительно", None, changed)["plan"]
        self.assertEqual((extended["start"], extended["end"]), ("2024-02-03", "2024-07-03"))
        for text, context in (
            ("Измени начало периода на 03.02.2024", None),
            ("Продли период до 10 ноября", prior),
            ("Измени начало периода на 01.01.2025", prior),
            ("За первое полугодие того же года", {**prior, "end": "2025-01-01"}),
        ):
            self.assertEqual(parse(text, reply, context)["kind"], "clarify")

    def test_calendar_filter_removal_preserves_team_and_rejects_lost_city(self):
        raw = proposal(period="марте 2025 года", measure="count", conditions=[
            condition("city", "eq", "март"), condition("team", "with", "с командой"),
        ])
        text = "Сколько участников с командой зарегистрировалось в марте 2025 года"
        plan = parse(text, raw)["plan"]
        self.assertEqual(plan["filters"], [["team", "eq", "with"]])
        self.assertEqual(plan["start"], "2025-03-01")
        for extra in (" из Казани", " без города", " или из любого города", " и за апрель"):
            self.assertNotEqual(parse(text + extra, raw)["kind"], "report")
        self.assertNotEqual(parse(text, {**raw, "conditions": raw["conditions"][:1]})["kind"], "report")

    def test_only_plain_exports_reuse_previous_result(self):
        for message in (
            "Можно скачать этот срез как Excel?", "Хочу скачать эту таблицу в формате xlsx.",
            "Покажи эту же цифру в файле Excel.", "Сохрани таблицу как файл Excel.",
        ):
            self.assertEqual(split_output(message), ("", True))
        for text in ("Выгрузи таблицу в Excel за март", "Скачай эту же цифру в Excel, но только из Казани"):
            self.assertTrue(split_output(text)[0])


@override_settings(
    REPORT_ASSISTANT_ENABLED=True, REPORT_ASSISTANT_V2_ENABLED=True, PROGRAM_SOLUTIONS_ENABLED=True,
    REPORT_AI_API_KEY="test", REPORT_AI_FOLDER_ID="test", REPORT_AI_EXPIRES_AT="", REPORT_AI_MONTHLY_RUB="",
)
class FollowupTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = create_user(is_active=True)
        cls.program, _ = control_program()
        cls.program.managers.add(cls.actor)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.actor)
        self.url = f"/programs/{self.program.pk}/report-assistant/"

    def ask(self, text, raw=None, prior=None):
        with patch("report_assistant.provider.infer_v2", return_value=raw) as infer:
            result = self.client.post(self.url, {
                "message": text, "context": prior and prior["context"],
            }, format="json")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(infer.called, raw is not None, text)
        return result.data

    def test_share_uses_the_signed_period_when_the_model_repeats_a_date(self):
        prior = self.ask("Сколько участников с командой в декабре 2025 года?", proposal(
            period="декабре 2025 года", measure="count", conditions=[condition("team", "with", "с командой")],
        ))
        self.assertEqual(prior["report"]["total"], 61)
        for period in ("?", "этот же период", "январь 2026 года", ""):
            with self.subTest(period=period):
                result = self.ask("А каков их процент от всех участников за этот же период?", proposal(
                    measure="share", base="all", period=period,
                ), prior)
                self.assertEqual(result["kind"], "report")
                report = result["report"]
                self.assertEqual(report["period"], prior["report"]["period"])
                self.assertEqual((report["total"], report["base_total"], report["share"]), (61, 95, 64.2))

    def test_case_without_submissions_in_period_and_unknown_case(self):
        for name, kind in (("Логистика", "report"), ("Новый кейс", "clarify")):
            result = self.ask(f"Сколько сдач по кейсу «{name}» за ноябрь 2025?", proposal(
                "submissions", period="ноябрь 2025", conditions=[condition("original_case", "eq", name)],
            ))
            self.assertEqual(result["kind"], kind)
            if kind == "report":
                self.assertEqual(result["report"]["total"], 0)

    def test_case_replacement_keeps_dates_and_rejects_wrong_old_name(self):
        first = self.ask("Сколько сдач по «Логистике» за 2025 год?", proposal(
            "submissions", period="2025 год", conditions=[condition("original_case", "eq", "Логистика")],
        ))
        self.assertEqual(first["report"]["total"], 52)
        second = self.ask("Замени «Логистику» на «Робототехнику», даты оставь как были.", prior=first)
        self.assertEqual(second["report"]["total"], 38)
        self.assertEqual(second["report"]["period"], first["report"]["period"])
        wrong = self.ask("Замени «Другой» на «Робототехнику»", prior=first)
        self.assertEqual(wrong["kind"], "clarify")

    def test_declined_names_grouping_and_snapshot(self):
        first = self.ask("Сколько человек из Москвы или Казани пока без команды?", proposal(
            conditions=[condition("city", "in", "Москва", "Казань"), condition("team", "without", "")],
        ))
        self.assertEqual(first["report"]["total"], 27)
        grouped = self.ask("По каждому из этих городов покажи отдельное количество таких участников.", prior=first)
        self.assertEqual(grouped["report"]["rows"], [["Москва", 15], ["Казань", 12]])
        exported = self.ask("Сохрани таблицу как файл Excel.", prior=grouped)
        self.assertEqual(exported["report"]["presentation"], "file")
        self.assertEqual(exported["report"]["rows"], grouped["report"]["rows"])
