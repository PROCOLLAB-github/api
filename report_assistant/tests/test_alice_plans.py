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
    def test_calendar_alone_cannot_choose_population_or_replace_a_boundary(self):
        response = parse("За май 2025 сколько получилось всего?", proposal(period="май 2025"))
        self.assertEqual(response["slot"], "metric")
        self.assertEqual(response["pending"]["plan"]["end"], "2025-05-31")
        prior = parse("Участники за май 2025", proposal(period="май 2025"))["plan"]
        for wording, raw in (
            ("Продли период по 4 июня 2025", proposal(period="4 июня 2025")),
            ("Продли период по 4 июня 2025", proposal(period="4 июня 2025", boundary="start")),
            ("Сколько участников за день до 4 июня 2025?", proposal(period="4 июня 2025")),
            ("Сколько из них зарегистрировалось в мае 2025?", proposal("registrations", period="мае 2025")),
        ):
            with self.subTest(wording=wording):
                self.assertNotEqual(parse(wording, raw, prior)["kind"], "report")

    def test_reference_requires_a_resolved_selection(self):
        for wording in (
            "Покажи этих ребят по городам", "А доля среди них?", "Разложи оставшиеся работы по кейсам",
            "Новый запрос. Покажи этих участников по дням", "Из этого числа сколько москвичей?",
            "Среди этой группы сколько человек из Казани?",
        ):
            with self.subTest(wording=wording):
                infer = Mock(return_value=proposal())
                reply = parser.parse_message(
                    wording, {}, None, today=date.today(), years=[2025], competitive=True, infer=infer,
                )
                self.assertEqual(reply["kind"], "clarify")
                infer.assert_not_called()

    def test_reference_cannot_silently_replace_a_previous_filter(self):
        prior = parse("Участники из Москвы", proposal(conditions=[condition("city", "eq", "Москвы")]))["plan"]
        response = parse("Из этого числа сколько казанцев?", proposal(
            measure="count", conditions=[condition("city", "eq", "казанцев")],
        ), prior)
        self.assertEqual(response["kind"], "clarify")
        response = parse("Из этого числа какой процент с командой?", proposal(
            "", intent="metric", measure="share", base="all", conditions=[
                condition("team", "with", "с командой", scope="base"),
            ],
        ), prior)
        self.assertEqual(response["plan"]["filters"], [["city", "eq", "Москва"]])
        self.assertEqual(response["plan"]["subset"], [["team", "eq", "with"]])

    def test_unproven_share_or_contradictory_membership_cannot_return_a_number(self):
        for wording, raw in (
            ("Сколько участников не состоят ни в одной команде?", proposal()),
            ("Сколько участников не состоят ни в одной команде?", proposal(
                conditions=[condition("team", "with", "в одной команде")],
            )),
            ("Процент участников из Москвы среди участников из Казани?", proposal(
                measure="share", base="all", conditions=[condition("city", "in", "Москвы", "Казани")],
            )),
            ("Доля москвичей среди всех участников с указанным городом или без команды", proposal(
                measure="share", base="all", conditions=[condition("city", "eq", "москвичей")],
            )),
            ("Процент москвичей среди всех участников без команды", proposal(
                measure="share", base="all", conditions=[condition("city", "eq", "москвичей")],
            )),
        ):
            with self.subTest(wording=wording):
                self.assertNotEqual(parse(wording, raw)["kind"], "report")

    def test_city_names_must_match_unique_mentions_in_the_question(self):
        for wording, names in (
            ("Какой процент без команды среди жителей Москвы или Казани?", ["Москва", "Новосибирск"]),
            ("Какой процент без команды среди жителей Москвы или Казани?", ["Москва", "Казань\n"]),
            ("Какой процент без команды среди жителей Москвы или Казани?", ["Москва", "Москвы"]),
            ("Какой процент без команды среди москвичей, жителей Москвы или Казани?", ["Москва", "Казань"]),
            ("Какой процент без команды среди жителей Казани в часовом поясе Москвы?", ["Москва", "Казань"]),
            ("Какой процент без команды среди жителей Москвы или Казани?", ["Москва", "Казань", "Омск"]),
        ):
            with self.subTest(wording=wording, names=names):
                result = parse(wording, proposal(measure="share", conditions=[
                    condition("city", "in", *names, scope="base"), condition("team", "without", "без команды"),
                ]))
                self.assertNotEqual(result["kind"], "report")

    def test_explicit_presence_is_kept_even_if_the_proposal_omits_it(self):
        response = parse("Доля москвичей среди всех участников, у которых указан город", proposal(
            measure="share", base="all", conditions=[condition("city", "eq", "москвичей")],
        ))
        self.assertEqual(response["plan"]["filters"], [["city", "present", None]])
        self.assertEqual(response["plan"]["subset"], [["city", "eq", "Москва"]])

    def test_named_metric_overrides_only_redundant_metric_question(self):
        for message, raw, expected in (
            ("Сколько человек указали город, но не нашли команду?", proposal(
                intent="metric", measure="share", conditions=[
                    condition("city", "present", "", scope="base"), condition("team", "without", ""),
                ],
            ), [["city", "present", None], ["team", "eq", "without"]]),
            ("У скольких людей пустое поле «Город»?", proposal(
                intent="metric", conditions=[condition("city", "missing", "")],
            ), [["city", "missing", None]]),
        ):
            plan = parse(message, raw)["plan"]
            self.assertEqual(plan["filters"], expected)
            self.assertEqual(plan["measures"], ["count"])
        for message, raw in (
            ("Сколько людей указали город?", proposal(intent="metric")),
            ("Сколько людей из Казани?", proposal(intent="metric", conditions=[condition("city", "eq", "")])),
            ("Сколько людей с командой?", proposal(intent="metric", conditions=[condition("team", "without", "")])),
            ("Сколько сдач по кейсу «Бета»?", proposal("submissions", conditions=[
                condition("original_case", "eq", ""),
            ])),
        ):
            with self.subTest(message=message):
                self.assertEqual(parse(message, raw)["kind"], "unsupported")

    def test_spurious_filters_only_on_complete_aggregates(self):
        raw = proposal(group_by=["team"], conditions=[condition("team", "with", ""), condition("team", "without", "")])
        plan = parse("Количество участников по наличию команды", raw)["plan"]
        self.assertEqual((plan["group_by"], plan["filters"]), ("team", []))
        self.assertNotEqual(parse("Количество участников из Казани по наличию команды", raw)["kind"], "report")
        previous = parse("Регистрации за март 2024", proposal("registrations", period="март 2024"))["plan"]
        updated = parse("Продли период по 2 апреля 2024", proposal(
            "", intent="period", boundary="end", period="по 2 апреля 2024",
        ), previous)["plan"]
        self.assertEqual((updated["start"], updated["end"]), ("2024-03-01", "2024-04-02"))
        prior = parse("Сколько регистраций за день до 1 марта 2024?", proposal(
            "registrations", period="за день до 1 марта 2024", boundary="end",
        ))["plan"]
        self.assertEqual((prior["start"], prior["end"]), ("2024-02-29", "2024-02-29"))

    def test_same_case_requires_single_selection_and_matching_period(self):
        raw = proposal("submissions", period="февраль 2024", conditions=[
            condition("original_case", "eq", "Бета"),
        ])
        prior = parse("Сдачи по кейсу «Бета» за февраль 2024", raw)["plan"]
        message = "Доля работ по этому кейсу от всех решений за тот же месяц?"
        plan = parse(message, proposal("submissions"), prior)["plan"]
        self.assertEqual((plan["filters"], plan["subset"]), ([], [["original_case", "eq", "Бета"]]))
        for change in ({"end": "2024-02-20"}, {"filters": []}):
            self.assertEqual(parse(message, proposal("submissions"), {**prior, **change})["kind"], "clarify")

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

    def follow(self, message, previous=None):
        with patch("report_assistant.provider.infer_v2") as infer:
            response = service.ask(self.manager, self.program.pk, {
                "message": message, "context": previous and previous["context"],
            }, "admin")
        infer.assert_not_called()
        return response

    def test_metric_answer_retains_period_and_format_even_after_a_reference(self):
        start = self.follow("Выгрузи в Excel сколько всего было за ноябрь 2025?")
        self.assertEqual(start["slot"], "metric")
        unresolved = self.follow("А этих по городам?", start)
        self.assertEqual(unresolved["slot"], "metric")
        report = self.follow("Меня интересуют регистрации.", unresolved)["report"]
        self.assertEqual((report["total"], report["presentation"]), (0, "file"))
        self.assertEqual(report["period"], "01.11.2025 – 30.11.2025 (МСК)")

    def test_typed_replacement_and_previous_denominator(self):
        prior = self.ask("Сколько человек из Казани?", proposal(
            intent="metric", conditions=[condition("city", "eq", "Казани", scope="base")],
        ))
        self.assertEqual(prior["report"]["total"], 12)
        second = self.follow("Теперь для Москвы вместо Казани", prior)
        fraction = self.follow("Какой процент из них состоит в команде?", second)
        self.assertEqual(fraction["report"]["count_label"], "61 из 76 участников")
        wrong = self.follow("Для Москвы вместо Екатеринбурга", prior)
        self.assertEqual(wrong["kind"], "clarify")
        for message in ("Покажи этих ребят по городам", "Скачай эти данные в Excel"):
            self.assertEqual(self.follow(message, wrong)["kind"], "clarify")

    def test_selection_group_and_file_keep_identical_rows(self):
        first = self.ask("Сколько разных людей зарегистрировалось?", proposal(intent="metric"))
        second = self.follow("Из них сколько еще не вошли ни в одну команду?", first)
        third = self.follow("Покажи этих ребят по городам", second)
        self.assertEqual(sorted(row[1] for row in third["report"]["rows"]), [7, 12, 15])
        for message in ("Сохрани последнюю таблицу в Excel, пожалуйста.", "Мне бы это файлом Excel."):
            exported = self.follow(message, third)["report"]
            self.assertEqual(exported["presentation"], "file")
            for key in ("rows", "total", "generated_at", "expires_at"):
                self.assertEqual(exported[key], third["report"][key])
        self.program.managers.remove(self.manager)
        with self.assertRaises(ReportError) as caught:
            self.follow("Скачай эти данные в Excel", third)
        self.assertEqual(caught.exception.status, 403)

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

    def test_teamless_selection_then_city_then_explicit_denominator(self):
        prior = self.ask(
            "Нужна цифра для слайда. Сколько у нас участников, которые пока не состоят ни в одной команде?",
            proposal(measure="count", base="all", conditions=[condition("team", "without", "?")]),
        )
        self.assertEqual(prior["report"]["total"], 34)
        city = self.ask("Из этого числа сколько москвичей?", proposal(
            measure="count", base="all", conditions=[condition("city", "eq", "москвичей", scope="base")],
        ), prior)
        self.assertEqual(city["report"]["total"], 15)
        fraction = self.ask("А если в процентах от всех участников без команды?", proposal(
            measure="share", base="all", conditions=[condition("team", "without", "без команды")],
        ), city, "admin")
        for answer in (fraction, self.follow("Сохрани в Excel", fraction)):
            report = answer["report"]
            self.assertEqual((report["total"], report["base_total"], report["share"]), (15, 34, 44.1))
        switched = self.ask("А от всех участников из Москвы?", proposal(
            "", base="all", conditions=[condition("city", "eq", "Москвы")],
        ), fraction)
        self.assertEqual(switched["report"]["count_label"], "15 из 76 участников")
        overall = self.ask("А от всех участников?", proposal("", base="all"), switched)
        self.assertEqual(overall["report"]["count_label"], "15 из 95 участников")
        refused = self.ask("Сколько участников не состоят ни в одной команде?", proposal(), city)
        self.assertEqual(refused["kind"], "unsupported")
        self.assertEqual(self.follow("Из этого числа сколько москвичей?", refused)["kind"], "clarify")

    def test_share_roles_follow_the_question_in_both_directions(self):
        city = condition("city", "eq", "москвичей", scope="base")
        team = condition("team", "with", "с командой")
        cities = condition("city", "in", "Москва", "Казань", scope="base")
        absent = condition("team", "without", "?")
        for question, terms, expected in (
            ("Подскажи, какой процент москвичей среди всех участников с командой?", [city, team], (61, 61, 100)),
            ("Среди москвичей какой процент участников с командой?", [team, city], (61, 76, 80.3)),
            ("Какой процент москвичей среди тех, кто не состоит ни в одной команде?",
             [city, absent], (15, 34, 44.1)),
            ("Среди всех участников без команды какая часть указала один из городов Москва или Казань? "
             "Нужны проценты.", [absent, cities], (27, 34, 79.4)),
            ("Какой процент без команды среди участников из городов Москва или Казань?",
             [absent, cities], (27, 88, 30.7)),
            ("Какой процент участников без команды среди жителей Москвы или Казани?",
             [absent, cities], (27, 88, 30.7)),
            ("Среди жителей Москвы или Казани какой процент без команды?",
             [condition("city", "in", "Казань", "Москва"), absent], (27, 88, 30.7)),
            ("Какую долю от всех участников составляют люди с командой?", [team], (61, 95, 64.2)),
        ):
            with self.subTest(question=question):
                result = self.ask(question, proposal(measure="share", base="all", conditions=terms))
                report = result["report"]
                self.assertEqual((report["total"], report["base_total"], report["share"]), expected)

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
