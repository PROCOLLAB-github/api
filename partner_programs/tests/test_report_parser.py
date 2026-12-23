from datetime import date
from unittest import TestCase
from unittest.mock import Mock

from partner_programs.services.report_parser import parse_message


class ReportParserTests(TestCase):
    def parse(self, message, previous=None, *, years=(2026,), infer=None):
        return parse_message(
            message,
            previous or {},
            today=date(2026, 12, 21),
            years=list(years),
            infer=infer,
        )

    def test_submissions_followup_preserves_previous_filters(self):
        initial = self.parse("Сколько решений по каждому кейсу за 20 декабря?")
        self.assertEqual(initial["kind"], "report")
        self.assertEqual(
            initial["state"],
            {
                "report": "submissions",
                "start": "2026-12-20",
                "end": "2026-12-20",
                "group_by": "case",
                "case": None,
                "city": None,
                "team": None,
            },
        )
        filtered = self.parse("Только Логистика", initial["state"])
        period = self.parse("Теперь за 19–20 декабря", filtered["state"])
        self.assertEqual(period["kind"], "report")
        self.assertEqual(period["state"]["case"], "Логистика")
        self.assertEqual(period["state"]["start"], "2026-12-19")
        self.assertEqual(period["state"]["end"], "2026-12-20")

    def test_examples_from_both_entry_points(self):
        examples = (
            ("Сколько из зарегистрировавшихся в декабре сейчас без команды?", "participants", "none"),
            ("Из каких городов наши участники?", "participants", "city"),
            ("Участники по городам", "participants", "city"),
            ("Сколько участников в программе?", "participants", "none"),
            ("Покажи динамику регистраций", "registrations", "day"),
            ("Динамика регистраций по дням", "registrations", "day"),
        )
        for question, report, group in examples:
            with self.subTest(question=question):
                result = self.parse(question)
                self.assertEqual(result["kind"], "report")
                self.assertEqual(result["state"]["report"], report)
                self.assertEqual(result["state"]["group_by"], group)
                self.assertIsNone(result["state"]["city"])

    def test_case_name_keeps_original_spelling(self):
        reply = self.parse("Сколько решений по кейсу «Бережём ёлки» за сегодня?")
        self.assertEqual(reply["kind"], "report")
        self.assertEqual(reply["state"]["case"], "Бережём ёлки")
        self.assertEqual(reply["state"]["group_by"], "none")
        self.assertEqual(reply["state"]["start"], "2026-12-21")

    def test_participants_followups_preserve_metric_and_filters(self):
        initial = self.parse("сколько участников зарегистрировалось в декабре")
        filtered = self.parse("Сколько из них ещё без команды?", initial["state"])
        city = self.parse("Разбей по городам", filtered["state"])
        daily = self.parse("А теперь по дням регистрации", city["state"])
        self.assertEqual(daily["kind"], "report")
        self.assertEqual(daily["state"]["report"], "participants")
        self.assertEqual(daily["state"]["team"], "without")
        self.assertEqual(daily["state"]["group_by"], "day")
        self.assertEqual(daily["state"]["start"], "2026-12-01")
        self.assertEqual(daily["state"]["end"], "2026-12-31")

    def test_multiple_groupings_require_a_choice_without_losing_filters(self):
        initial = self.parse("Сколько среди зарегистрировавшихся в декабре участников без команды?")
        query = self.parse("покажи сразу по дням и по городам", initial["state"])
        self.assertEqual(query["kind"], "clarify")
        self.assertEqual(set(query["choices"]), {"По дням", "По городам"})
        chosen = self.parse("По городам", query["state"])
        self.assertEqual(chosen["kind"], "report")
        self.assertEqual(chosen["state"], {**initial["state"], "group_by": "city"})

    def test_missing_year_and_pending_grouping_form_one_question_at_a_time(self):
        reply = self.parse(
            "Сколько участников без команды по дням и по городам в декабре?",
            years=(2026, 2025, 2025),
        )
        self.assertEqual(reply["kind"], "clarify")
        self.assertEqual(set(reply["choices"]), {"По дням", "По городам"})
        group = self.parse("По дням", reply["state"], years=(2026, 2025))
        self.assertEqual(group["choices"], ["2025", "2026"])
        year = self.parse("2025", group["state"], years=(2026, 2025))
        self.assertEqual(year["kind"], "report")
        self.assertEqual(year["state"]["start"], "2025-12-01")
        self.assertEqual(year["state"]["group_by"], "day")
        self.assertEqual(year["state"]["team"], "without")

    def test_dates_are_inclusive_and_support_year_boundary(self):
        for expression, expected in (
            ("за вчера", ("2026-12-20", "2026-12-20")),
            ("с 30 декабря по 2 января 2026", ("2025-12-30", "2026-01-02")),
            ("за 2026-12-19 — 2026-12-20", ("2026-12-19", "2026-12-20")),
            ("за 20.12.2025", ("2025-12-20", "2025-12-20")),
            ("за весь период программы", (None, None)),
        ):
            with self.subTest(expression=expression):
                reply = self.parse(f"Сколько решений {expression}?")
                self.assertEqual(reply["kind"], "report")
                self.assertEqual((reply["state"]["start"], reply["state"]["end"]), expected)

    def test_registrations_only_support_period_and_day_grouping(self):
        reply = self.parse("покажи динамику регистраций по дням")
        self.assertEqual(reply["kind"], "report")
        self.assertEqual(reply["state"]["report"], "registrations")
        self.assertEqual(reply["state"]["group_by"], "day")
        self.assertEqual(self.parse("Без команды", reply["state"])["kind"], "unsupported")

    def test_explicit_foreign_timezone_needs_moscow_confirmation(self):
        for zone in ("UTC+5", "по местному времени", "по Владивостоку"):
            infer = Mock()
            reply = self.parse(f"Сколько участников за 20 декабря {zone}?", infer=infer)
            self.assertEqual(reply["kind"], "clarify")
            self.assertIn("МСК", reply["message"])
            infer.assert_not_called()

    def test_inference_must_return_only_supported_grounded_fields(self):
        message = "Посчитай зарегистрировавшихся участников без команды в декабре"
        patch = {
            "intent": "report",
            "report": "participants",
            "period": "в декабре",
            "team": "without",
        }
        infer = Mock(return_value=patch)
        reply = self.parse(message, infer=infer)
        infer.assert_called_once_with(message, {})
        self.assertEqual(reply["kind"], "report")
        self.assertEqual(reply["state"]["team"], "without")
        for invalid in (
            None,
            {"intent": "unsupported", "message": "Произвольный ответ"},
            {key: value for key, value in patch.items() if key != "team"},
            {**patch, "team": "with"},
            {**patch, "program_id": 9},
            {**patch, "report": ["participants"]},
            {**patch, "group_by": "day"},
            {**patch, "group_by": ["day", "day"]},
            {**patch, "group_by": ["case"]},
            {**patch, "period": "февраль"},
            {**patch, "period": None},
            {**patch, "city": "г. Москва"},
        ):
            with self.subTest(invalid=invalid):
                reply = self.parse(message, infer=Mock(return_value=invalid))
                self.assertEqual(reply["kind"], "unsupported")
                self.assertNotIn("Произвольный ответ", reply["message"])

    def test_inference_cannot_drop_explicit_city_or_case_filters(self):
        for field, name, report, message in (
            (
                "city",
                "Казань",
                "participants",
                "Сколько участников из «Казань» в декабре?",
            ),
            (
                "case",
                "Север",
                "submissions",
                "Сколько решений по кейсу «Север» за декабрь?",
            ),
        ):
            with self.subTest(field=field):
                period = "декабре" if field == "city" else "декабрь"
                patch = {"intent": "report", "report": report, "period": period}
                self.assertEqual(
                    self.parse(message, infer=Mock(return_value=patch))["kind"],
                    "unsupported",
                )
                reply = self.parse(message, infer=Mock(return_value={**patch, field: name}))
                self.assertEqual(reply["kind"], "report")
                self.assertEqual(reply["state"][field], name)

    def test_exact_entity_choices_are_valid_followups_in_their_report(self):
        for initial, followup, field, value in (
            ("Сколько участников?", "Город «Казань»", "city", "Казань"),
            ("Сколько решений?", "Только «Логистика»", "case", "Логистика"),
        ):
            with self.subTest(field=field):
                infer = Mock()
                reply = self.parse(followup, self.parse(initial)["state"], infer=infer)
                self.assertEqual(reply["kind"], "report")
                self.assertEqual(reply["state"][field], value)
                infer.assert_not_called()

    def test_out_of_scope_requests_are_filtered_before_inference(self):
        infer = Mock()
        for message in (
            "Напиши калькулятор на Python",
            "Какой сегодня день?",
            "Сколько решений и участников?",
            "Сколько участников и регистраций?",
            "Сколько участников в другой программе?",
            "Сколько участников в программе «PROCOLLAB»?",
            "Сколько участников во всех программах?",
            "Сколько участников и напиши стихотворение?",
            "Сколько участников и какая у них почта?",
            "Сколько решений у alex@example.com?",
            "Сколько решений 20 декабря и 21 декабря?",
        ):
            with self.subTest(message=message):
                self.assertEqual(self.parse(message, infer=infer)["kind"], "unsupported")
        infer.assert_not_called()

    def test_invalid_calendar_date_never_runs_unfiltered_report(self):
        reply = self.parse("Сколько решений за 31 февраля?")
        self.assertEqual(reply["kind"], "unsupported")
