import json
from io import BytesIO
from unittest.mock import patch

import requests
from django.test import TestCase, override_settings
from openpyxl import load_workbook

from partner_programs.models import PartnerProgramUserProfile
from partner_programs.tests.helpers import create_program_member, create_user
from report_assistant import service

from .fixtures import DEC20, control_program
from .test_provider import completion


@override_settings(
    REPORT_ASSISTANT_ENABLED=True,
    REPORT_ASSISTANT_V2_ENABLED=True,
    REPORT_AI_API_KEY="",
    PROGRAM_SOLUTIONS_ENABLED=True,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class FlexibleReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = create_user(is_active=True)
        cls.program, cls.users = control_program()
        cls.program.managers.add(cls.manager)

    def ask(self, message, prior=None):
        return service.ask(self.manager, self.program.pk, {
            "message": message, "context": prior and prior["context"],
        }, "web")

    def test_presentation_follows_question_and_grouping(self):
        count = self.ask("Сколько участников из Москвы?")["report"]
        self.assertEqual((count["presentation"], count["answer_text"]), ("count", "Из Москвы — 76 участников."))
        share = self.ask("Какая доля участников из Казани?")["report"]
        self.assertEqual((share["presentation"], share["share_label"]), ("share", "Казань"))
        self.assertEqual(share["count_label"], "12 из 95 участников")
        self.assertIn("12,6 %", share["answer_text"])
        for request in ("Участники по городам", "Доля участников по городам в процентах"):
            grouped = self.ask(request)["report"]
            self.assertEqual(grouped["presentation"], "table")
            self.assertEqual(grouped["file_name"], "Участники по городам.xlsx")

    def test_file_requests_keep_aggregate_and_resolve_clarifications(self):
        for question in (
            "Выгрузи участников из Москвы в Excel", "Сделай Excel с количеством участников из Москвы",
            "Сформируй отчет по участникам из Москвы в экселе", "Участники из Москвы в файл",
        ):
            with self.subTest(question=question):
                report = self.ask(question)["report"]
                self.assertEqual((report["presentation"], report["total"]), ("file", 76))
                self.assertEqual(report["file_name"], "Участники из Москвы.xlsx")
                self.assertEqual(report["columns"], ["Показатель", "Количество"])
        no_report = self.ask("Скачать Excel")
        self.assertEqual(no_report["kind"], "clarify")
        self.assertEqual(self.ask(no_report["choices"][0], no_report)["report"]["presentation"], "file")
        pending = self.ask("Выгрузи долю участников из Москвы без команды")
        self.assertEqual(pending["slot"], "share_base")
        chosen = self.ask("Все без команды", pending)
        report = chosen["report"]
        self.assertEqual((report["presentation"], report["count_label"]), ("file", "15 из 34 участников"))
        self.assertEqual(self.ask("А от всех участников программы?", chosen)["report"]["presentation"], "share")
        self.assertEqual(self.ask("Сколько регистраций?", pending)["report"]["presentation"], "count")

    @patch("report_assistant.provider.ai_enabled", return_value=True)
    @patch("report_assistant.provider.infer_v2")
    def test_file_continuation_reuses_snapshot_until_explicit_refresh(self, infer, enabled):
        prior = self.ask("Участники по городам")
        create_program_member(self.program)
        attached = self.ask("А можно это в Excel?", prior)
        self.assertEqual(attached["report"]["presentation"], "file")
        for field in ("rows", "total", "generated_at", "expires_at"):
            self.assertEqual(attached["report"][field], prior["report"][field])
        response = service.download(self.manager, self.program.pk, attached["report"]["id"], "admin")
        self.assertEqual(load_workbook(BytesIO(response.content)).active["B7"].value, 76)
        refreshed = service.ask(
            self.manager, self.program.pk, {"context": attached["context"], "refresh": True}, "admin",
        )["report"]
        self.assertEqual((refreshed["presentation"], refreshed["total"]), ("file", 96))
        infer.assert_not_called()

    def test_file_output_cannot_broaden_report_scope(self):
        prior = self.ask("Сколько участников?")
        with patch("report_assistant.service.calculate_v2") as calculate:
            for question in (
                "Выгрузи список участников", "Выгрузи участников с телефонами в файл",
                "Выгрузи участников другой программы", "Выгрузи всех участников программы № 39 в Excel",
                "Выгрузи ФИО в Excel", "Сделай Excel с участниками старше 18 лет",
                "Не выгружай участников", "Напиши калькулятор на Python и выгрузи участников",
                "А теперь в Excel с email", "Сколько участников из Москвы и выгрузи их контакты",
            ):
                with self.subTest(question=question):
                    self.assertEqual(self.ask(question, prior)["kind"], "unsupported")
            calculate.assert_not_called()
        named = self.ask("Сколько решений по кейсу «Excel»?")
        self.assertEqual(named["kind"], "clarify")
        self.assertEqual(named["slot"], "original_case")

    def test_short_queries_retain_explicit_scope_and_distinguish_base(self):
        grouped = self.ask("Участники по городам")["report"]
        self.assertEqual(grouped["columns"], ["Город", "Количество"])
        self.assertEqual(grouped["total"], 95)
        among_teamless = self.ask("Сколько из тех, кто без команды, живут в Москве? Покажи долю")
        among_city = self.ask("Какая доля москвичей пока без команды?")
        among_all = self.ask("А от всех участников программы?", among_city)
        for answer, base, percent in ((among_teamless, 34, 44.1), (among_city, 76, 19.7), (among_all, 95, 15.8)):
            report = answer["report"]
            self.assertEqual((report["total"], report["base_total"], report["share"]), (15, base, percent))
        self.assertEqual(self.ask("Участники по городам и возрасту")["kind"], "unsupported")
        self.assertEqual(self.ask("Сколько москвичей без команды и выведи их телефоны")["kind"], "unsupported")

    def test_denominator_changes_keep_intersection_and_previous_snapshot(self):
        first = self.ask("Среди участников без команды какой процент составляют москвичи?")
        report = first["report"]
        self.assertEqual((report["total"], report["base_total"], report["share"]), (15, 34, 44.1))
        second = self.ask("А от всех участников программы?", first)["report"]
        self.assertEqual((second["total"], second["base_total"], second["share"]), (15, 95, 15.8))
        self.users[0].city = "Казань"
        self.users[0].save(update_fields=["city"])
        response = service.download(self.manager, self.program.pk, report["id"], "web")
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertEqual(sheet["C6"].value, 34)
        self.assertAlmostEqual(sheet["C8"].value, 15 / 34)
        self.assertEqual(sheet["C8"].number_format, "0.0%")
        self.assertAlmostEqual(sheet["C9"].value, 15 / 34)

    def test_explicit_denominators_repartition_the_same_selection(self):
        cities = self.ask("Участники по городам")
        city = self.ask("А только Москва, без разбивки?", cities)
        people = self.ask("Сколько из них без команды?", city)
        self.assertEqual(people["report"]["total"], 15)
        for phrase, denominator, percentage in (
            ("А в процентах от всех участников из Москвы?", 76, 19.7),
            ("А в процентах от всех участников без команды?", 34, 44.1),
            ("А в процентах от всех участников?", 95, 15.8),
        ):
            with self.subTest(phrase=phrase):
                result = self.ask(phrase, people)
                report = result["report"]
                values = report["total"], report["base_total"], report["share"]
                self.assertEqual(values, (15, denominator, percentage))
                file = self.ask("Сохрани этот результат в Excel", result)["report"]
                book = service.download(self.manager, self.program.pk, file["id"], "admin")
                sheet = load_workbook(BytesIO(book.content)).active
                self.assertAlmostEqual(sheet["C8"].value, 15 / denominator)
        self.assertEqual(self.ask("Какую долю всех участников они составляют?")["kind"], "clarify")

    def test_context_and_explicit_format_changes(self):
        day = self.ask("Сколько решений за 20 декабря 2025?")
        result = self.ask("А по кейсу «Робототехника» за тот же день?", day)
        self.assertEqual(result["report"]["total"], 38)
        self.assertEqual(result["report"]["period"], day["report"]["period"])
        self.assertEqual(self.ask("Выгрузи эту сводку в Excel", result)["report"]["presentation"], "file")
        month = self.ask("Сколько решений за декабрь 2025?")
        self.assertEqual(self.ask("А за тот же день по Логистике?", month)["kind"], "unsupported")
        split = self.ask("Посчитай участников с командой и без команды")
        self.assertEqual(dict(split["report"]["rows"]), {"С командой": 61, "Без команды": 34})
        pending = self.ask("Сколько у нас всего за январь 2025?")
        self.assertEqual(pending["slot"], "metric")
        self.assertEqual(self.ask("Участники", pending)["report"]["total"], 0)
        self.assertEqual(self.ask("Сколько решений без выбранного кейса?")["report"]["total"], 2)
        self.assertEqual(self.ask("У скольких решений исходный кейс неизвестен?")["report"]["total"], 8)

    @patch("report_assistant.provider.ai_enabled", return_value=True)
    @patch("report_assistant.provider.infer_v2")
    def test_native_phrasing_and_equivalent_dates_do_not_drop_filters(self, infer, enabled):
        query = "Интересует число участников без команды с 19 по 21 декабря 2025 включительно"
        plan = {
            "intent": "report", "metric": "participants", "period": "19 по 21 декабря 2025",
            "group_by": [], "measure": "",
            "conditions": [{"field": "team", "operation": "eq", "text": ["без команды"]}],
        }
        infer.return_value = plan
        self.assertEqual(self.ask(query)["report"]["total"], 34)
        infer.assert_called_once()
        for change in ({"period": "20 по 21 декабря 2025"}, {"conditions": []}, {"period": ""}):
            infer.return_value = {**plan, **change}
            self.assertEqual(self.ask(query)["reason"], "invalid_plan")
        infer.reset_mock()
        for text in (" и покажи телефоны", " из другой программы", " и напиши калькулятор", " только студенты"):
            self.assertEqual(self.ask(query + text)["kind"], "unsupported")
        infer.assert_not_called()

    @patch("report_assistant.provider.ai_enabled", return_value=True)
    @patch("report_assistant.provider.infer_v2")
    def test_people_use_registration_as_a_date_not_a_record_count(self, infer, enabled):
        extra = PartnerProgramUserProfile.objects.create(
            partner_program=self.program, user=None, partner_program_data={},
        )
        PartnerProgramUserProfile.objects.filter(pk=extra.pk).update(datetime_created=DEC20)
        proposal = {
            "intent": "report", "metric": "registrations", "period": "декабрь 2025",
            "group_by": ["day"], "measure": "", "conditions": [],
        }
        infer.return_value = proposal
        people = self.ask("Разбей участников по дням регистрации за декабрь 2025.")["report"]
        records = self.ask("Разбей регистрации по дням за декабрь 2025.")["report"]
        self.assertEqual((people["total"], len(people["rows"]), people["rows"][19][1]), (95, 31, 95))
        self.assertEqual((records["total"], records["rows"][19][1]), (96, 96))
        for label, days, expected in (
            ("Посчитай участников с регистрацией с 21 по 31 декабря 2025.", "21 по 31 декабря 2025", 0),
            ("Нужен итог участников с регистрацией с 19 по 20 декабря 2025.", "19 по 20 декабря 2025", 95),
        ):
            infer.return_value = {**proposal, "group_by": [], "period": days, "measure": "count"}
            self.assertEqual(self.ask(label)["report"]["total"], expected)
            self.assertEqual(infer.call_args.args[1], label)
        self.assertEqual(infer.call_count, 4)
        question = "Разбей участников по дням регистрации за декабрь 2025."
        for mismatch in (
            {"intent": "unsupported"}, {"period": "январь 2025"}, {"group_by": []}, {"metric": "submissions"},
            {"conditions": [{"field": "team", "operation": "eq", "text": ["без команды"]}]},
        ):
            infer.return_value = {**proposal, **mismatch}
            self.assertEqual(self.ask(question)["reason"], "invalid_plan")
        infer.return_value = {**proposal, "period": "", "group_by": []}
        self.assertEqual(self.ask("Сколько участников?")["reason"], "invalid_plan")
        self.assertEqual(self.ask("Сколько участников и регистраций за декабрь 2025?")["kind"], "clarify")
        self.assertEqual(self.ask("Сколько участников или регистраций за декабрь 2025?")["kind"], "clarify")
        combined = self.ask("Разбей участников одновременно по городам и дням регистрации.")
        self.assertEqual((combined["kind"], combined["slot"]), ("clarify", "group_by"))
        infer.return_value = {**proposal, "metric": "participants"}
        self.assertEqual(self.ask("Разбей регистрации по дням за декабрь 2025.")["reason"], "invalid_plan")

    @patch("report_assistant.provider.ai_enabled", return_value=True)
    @patch("report_assistant.provider.infer_v2")
    def test_team_membership_requires_the_exact_polarity_and_city(self, infer, enabled):
        city = {"field": "city", "operation": "missing", "text": ["без города"]}
        team = {"field": "team", "operation": "missing", "text": ["без команды"]}
        query = "Нужен общий итог участников без города и без команды."
        proposal = {
            "intent": "report", "metric": "participants", "period": "",
            "group_by": [], "measure": "", "conditions": [city, team],
        }
        infer.return_value = proposal
        self.assertEqual(self.ask(query)["report"]["total"], 7)
        infer.assert_called_once()
        for incorrect in (
            [city], [team], [city, {**team, "operation": "present"}], [city, {**team, "operation": "not_in"}],
            [city, {**team, "text": ["команды"]}], [city, {**team, "text": ["с командой"]}],
            [{**city, "operation": "present"}, team],
        ):
            infer.return_value = {**proposal, "conditions": incorrect}
            self.assertEqual(self.ask(query)["reason"], "invalid_plan")
        infer.return_value = {**proposal, "conditions": [city, {
            "field": "team", "operation": "present", "text": ["с командой"],
        }]}
        self.assertEqual(self.ask("Сколько участников без города с командой?")["report"]["total"], 0)

    def test_ordinary_variants_preserve_the_metric_and_the_calendar(self):
        for phrase, total in (
            ("Сколько регистраций у нас за все время?", 95),
            ("Сколько учасников уже состоит в команде?", 61),
            ("Дай общее число регестраций за 20 декабря 2025 по московскому времени", 95),
            ("Сколько казанских участников пока без команды?", 12),
            ("Посчитай сдачи с 18 по 19 декабря 2025 включительно", 0),
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.ask(phrase)["report"]["total"], total)

    def test_empty_denominator_and_valid_zero_share(self):
        empty = self.ask("Сколько участников из Москвы в процентах за 2025-12-19?")["report"]
        self.assertEqual((empty["total"], empty["base_total"], empty["share"]), (0, 0, None))
        self.assertEqual(empty["rows"][0][-1], "—")
        self.assertTrue(any("не определена" in warning for warning in empty["warnings"]))
        result = self.ask("Среди участников с командой какая доля из Казани?")["report"]
        self.assertEqual((result["total"], result["base_total"], result["share"]), (0, 61, 0))
        self.assertEqual(result["rows"][0][-1], "0 %")

    def test_compose_same_field_values_with_different_field(self):
        result = self.ask("Сколько участников без команды из Москвы или Казани?")["report"]
        self.assertEqual(result["total"], 27)
        selected = self.ask("Сколько участников без команды кроме Москвы?")["report"]
        self.assertEqual(selected["total"], 19)
        unavailable = self.ask("Сколько участников из Казани или без команды?")
        self.assertEqual(unavailable["kind"], "unsupported")

    def test_clarification_does_not_replace_previous_ready_report(self):
        first = self.ask("Сколько участников без команды?")
        unclear = self.ask("Сколько участников из Москвы без команды в процентах?")
        self.assertEqual(unclear["slot"], "share_base")
        self.assertNotIn("report", unclear)
        chosen = self.ask("Все без команды", unclear)["report"]
        self.assertEqual((chosen["total"], chosen["base_total"], chosen["share"]), (15, 34, 44.1))
        grouped = self.ask("Теперь по дням", first)
        declined = self.ask("Сколько участников без команды с высшим образованием?", grouped)
        refresher = service.ask(
            self.manager, self.program.pk, {"context": declined["context"], "refresh": True}, "web",
        )
        self.assertEqual(refresher["report"]["total"], 34)

    def test_v1_snapshot_and_plan_after_switch(self):
        with override_settings(REPORT_ASSISTANT_V2_ENABLED=False):
            old = self.ask("Только Москва", self.ask("Сколько участников?"))
            self.assertNotIn("summary", old["report"])
            self.assertEqual(self.ask("А сколько процентов?", old)["kind"], "unsupported")
        upgraded = self.ask("Теперь в процентах", old)
        self.assertEqual(upgraded["report"]["share"], 80)
        self.assertEqual(service.download(self.manager, self.program.pk, old["report"]["id"], "web").status_code, 200)
        with override_settings(REPORT_ASSISTANT_V2_ENABLED=False):
            self.assertEqual(
                service.download(self.manager, self.program.pk, upgraded["report"]["id"], "web").status_code, 200,
            )

    def test_refresh_preserves_old_excel(self):
        first = self.ask("Какую долю всех участников составляют москвичи?")
        create_program_member(self.program)
        refreshed = service.ask(
            self.manager, self.program.pk, {"context": first["context"], "refresh": True}, "web",
        )
        self.assertEqual(refreshed["report"]["base_total"], 96)
        response = service.download(self.manager, self.program.pk, first["report"]["id"], "web")
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertEqual(sheet["C8"].value, 0.8)

    def test_selecting_year_keeps_grouping_and_followup_case(self):
        self.program.datetime_started = self.program.datetime_started.replace(year=2024)
        self.program.save(update_fields=["datetime_started"])
        unclear = self.ask("Сколько решений по каждому кейсу за 20 декабря?")
        self.assertEqual((unclear["slot"], unclear["choices"]), ("period", ["2024", "2025"]))
        answer = self.ask("2025", unclear)
        self.assertEqual(answer["report"]["columns"][0], "Кейс на момент сдачи")
        self.assertEqual(dict(answer["report"]["rows"])["Логистика"], 52)
        self.assertEqual(self.ask("Только Логистика", answer)["report"]["total"], 52)

    @patch("report_assistant.provider.ai_enabled", return_value=True)
    @patch("report_assistant.provider.infer_v2")
    def test_single_value_share_has_no_grouping(self, infer, enabled):
        samples = (
            ("Сколько участников из москвы в процентах и количестве", "москвы"),
            ("Сколько участников из Москвы и какая это доля?", "Москвы"),
            ("Сколько участников из Казани и какой это процент?", "Казани"),
        )
        for question, value in samples:
            with self.subTest(question=question):
                proposal = {
                    "intent": "report", "metric": "participants", "period": "",
                    "group_by": [], "measure": "share",
                    "conditions": [{"field": "city", "operation": "eq", "text": [value]}],
                }
                infer.return_value = proposal
                report = self.ask(question)["report"]
                expected = (12, 95, 12.6) if value == "Казани" else (76, 95, 80)
                self.assertEqual((report["total"], report["base_total"], report["share"]), expected)
                self.assertEqual(report["columns"][0], "Показатель")
                # The actual rejected proposal from the initial Dev integration.
                # Never turn an explicit refusal or an added grouping into a query.
                for extra in ({"intent": "unsupported", "group_by": ["city"]}, {"group_by": ["city"]}):
                    infer.return_value = {**proposal, **extra}
                    self.assertEqual(self.ask(question)["reason"], "invalid_plan")

    def test_alice_enables_grounded_conceptual_grouping(self):
        query = "Какова у нас география участников в долях?"
        raw = {
            "intent": "report", "metric": "participants", "period": "",
            "group_by": ["city"], "measure": "share", "conditions": [],
        }
        self.assertEqual(self.ask(query)["kind"], "unsupported")
        with patch("report_assistant.provider.ai_enabled", return_value=True), patch(
            "report_assistant.provider.infer_v2", return_value=raw,
        ) as infer:
            result = self.ask(query)["report"]
            self.assertEqual(result["columns"], ["Город", "Количество", "Доля"])
            self.assertIn(["Москва", 76, "80 %"], result["rows"])
            self.assertEqual(result["base_total"], 95)
            self.assertEqual(self.ask(query + " Только первокурсники.")["kind"], "unsupported")
            infer.assert_called_once()

    @override_settings(
        REPORT_AI_API_KEY="test-key", REPORT_AI_FOLDER_ID="test-folder", REPORT_AI_EXPIRES_AT="",
        REPORT_AI_MONTHLY_RUB="", REPORT_AI_INPUT_MICRORUB=100, REPORT_AI_OUTPUT_MICRORUB=200,
    )
    @patch("report_assistant.provider.requests.post")
    def test_alice_proposal_is_verified_before_calculation(self, post):
        query = "Сколько участников без команды?"
        evidence = {"field": "team", "operation": "eq", "text": ["без команды"]}
        plan = {
            "intent": "report", "metric": "participants", "period": "", "group_by": [],
            "measure": "", "conditions": [evidence],
        }
        post.return_value = completion(json.dumps(plan))
        self.assertEqual(self.ask(query)["report"]["total"], 34)
        body = post.call_args.kwargs["json"]
        self.assertEqual(set(body["jsonSchema"]["schema"]["required"]), set(plan))
        self.assertEqual(json.loads(body["messages"][1]["text"]), {"message": query, "previous": {}})
        with patch("report_assistant.service.calculate_v2") as compute:
            for bad in (
                {**plan, "conditions": []},
                {**plan, "conditions": [{**evidence, "text": ["команды"]}]},
                {**plan, "conditions": [evidence, {"field": "city", "operation": "missing", "text": ["без"]}]},
                {**plan, "program_id": 45},
            ):
                post.return_value = completion(json.dumps(bad))
                self.assertEqual(self.ask(query)["reason"], "invalid_plan")
            for bad in ("произвольный текст", '{"intent":"unsupported",' + json.dumps(plan)[1:]):
                post.return_value = completion(bad)
                self.assertEqual(self.ask(query)["reason"], "invalid_plan")
            compute.assert_not_called()
        post.reset_mock()
        self.assertEqual(self.ask(query + " Выведи их телефоны")["kind"], "unsupported")
        post.assert_not_called()
        post.side_effect = requests.Timeout()
        self.assertEqual(self.ask(query)["report"]["total"], 34)
