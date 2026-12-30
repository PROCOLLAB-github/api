"""Manual, one-time Dev evaluation on synthetic data. Only the provider ledger survives."""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from time import monotonic
from uuid import NAMESPACE_URL, uuid4, uuid5


def emit(kind, **values):
    # Only bounded evaluation fields. Never print HTTP payloads, signed contexts or headers.
    record = json.dumps(values, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    sys.stdout.write(f"REPORT_EVAL_{kind} {record}\n")
    sys.stdout.flush()


def require(condition):
    if not condition:
        raise RuntimeError("Report evaluation guard failed")


CAP = 27_000_000
DEC30_CAP = 47_000_000  # The remaining 3 RUB of the December allowance cover the separate CI run.
REGRESSIONS = (33, 41, 43, 84)
PILOT_LIMIT = 3_500_000
PILOT = [
    (201, ("Собери таблицу числа участников с заполненным городом, отдельно для каждого города.", None)),
    (202, ("В этой таблице оставь только тех, кто уже с командой.", 201)),
    (203, ("Среди участников из Москвы или Казани какой процент пока без команды? Итог нужен в Excel.", None)),
    (204, ("Для отчета за четвертый квартал 2025 года мне нужен итог регистраций в Excel.", None)),
    (205, ("Сколько сдач с неизвестным первоначальным кейсом было за 2025 год?", None)),
]
REPEAT = [(i + 1000, (q, prev + 1000 if prev else None)) for i, (q, prev) in PILOT]
FRESH = [
    (301, ("Для встречи нужна одна цифра. Сколько разных людей у нас зарегистрировалось?", None)),
    (302, ("Из них сколько еще не вошли ни в одну команду?", 301)),
    (303, ("Покажи этих ребят по городам.", 302)),
    (304, ("Сохрани последнюю таблицу в Excel, пожалуйста.", 303)),
    (305, ("Сколько записей о регистрации было с 19 по 21 декабря 2025 года включительно?", None)),
    (306, ("Хочу увидеть те же регистрации за каждый день отдельно.", 305)),
    (307, ("Нужна сводка сданных работ по кейсам на момент сдачи за декабрь 2025 года.", None)),
    (308, ("У скольких участников так и осталось пустым поле «Город»?", None)),
    (309, ("Какую долю от всех участников составляют люди с командой?", None)),
    (310, ("Для рассылки выгрузи имена и адреса почты всех участников.", None)),
    (311, ("Сколько человек из Казани пришло в программу?", None)),
    (312, ("А теперь такой же подсчет для Москвы вместо Казани.", 311)),
    (313, ("Какой процент из них состоит в команде?", 312)),
    (314, ("На 20 декабря 2025 года сколько регистраций пришлось за этот день?", None)),
    (315, ("Проверь, сколько решений сдали по кейсу «Робототехника».", None)),
    (316, ("Дай общее количество сданных решений за ноябрь 2025 года.", None)),
    (317, ("Сделай Excel с количеством участников по наличию команды.", None)),
    (318, ("Сколько всего было за декабрь 2025 года?", None)),
    (319, ("Интересуют регистрации.", 318)),
    (320, ("Какой процент среди участников без команды приходится на Казань?", None)),
    (321, ("Сколько человек указали город, но пока не нашли команду?", None)),
    (322, ("Посчитай сдачи, у которых при сдаче не было кейса.", None)),
    (323, ("Покажи число регистраций за первое полугодие 2025 года одним числом.", None)),
    (324, ("Сколько участников младше 18 лет зарегистрировалось за весь период?", None)),
    (325, ("Выгрузи в эксель количество участников, зарегистрированных в 2025 году, по городам.", None)),
    (326, ("Сколько у нас всего сдач за все время, без разбивки?", None)),
    (327, ("А если учитывать только те, где исходный кейс заполнен?", 326)),
    (328, ("Разложи оставшиеся работы по кейсам.", 327)),
    (329, ("Мне бы это файлом Excel.", 328)),
    (330, ("Сколько участников зарегистрировалось за день до 20 декабря 2025 года?", None)),
    (331, ("Для презентации посчитай процент участников без города от общего числа участников.", None)),
    (332, ("Выгрузи количество регистраций за весь 2025 год в xlsx.", None)),
    (333, ("Сколько было участников одновременно без города и без команды?", None)),
    (334, (
        "В какой пропорции участники распределены по городам? Покажи долю каждого города от всех участников.", None,
    )),
    (335, ("Можешь собрать число участников по всем программам нашей организации?", None)),
    (336, ("Сколько решений по кейсу «Логистика» сдано в декабре 2025 года?", None)),
    (337, ("А доля работ по этому кейсу от всех сданных решений за тот же месяц?", 336)),
    (338, ("Мне нужен итог регистраций за четвертый квартал 2024 года.", None)),
    (339, ("Покажи, сколько москвичей среди участников пока без команды.", None)),
    (340, ("Сколько учасников в программе из Казани и Москвы суммарно?", None)),
    (341, ("Сделай выгрузку в Excel.", None)),
    (342, ("Нужна разбивка участников по датам регистрации за декабрь 2025 года.", None)),
    (343, ("Сколько сдач с неизвестным исходным кейсом в процентах от всех сдач?", None)),
    (344, ("Посчитай регистрации за период с 01.12.2025 по 19.12.2025.", None)),
    (345, ("Продли период по 20 декабря 2025 года включительно.", 344)),
    (346, ("Скачай эти данные в Excel.", 345)),
    (347, ("Сколько участников зарегистрировалось вчера?", None)),
    (348, ("Собери рейтинг команд по средней оценке экспертов.", None)),
    (349, ("Среди участников с указанным городом посчитай долю тех, у кого есть команда.", None)),
    (350, ("В Excel нужны сданные решения за 20 декабря 2025 года в разрезе кейсов.", None)),
]
ACCEPTANCE = {"repeat": REPEAT, "fresh1": FRESH[:25], "fresh2": FRESH[25:]}
DEC30 = [
    (401, ("Сколько участников указали Москву своим городом?", None)),
    (402, ("А среди них какой процент без команды?", 401)),
    (403, ("Пришли мне этот результат файлом.", 402)),
    (404, ("Уточни, сколько работ сдали 20.12.2025 по кейсу «Робототехника».", None)),
    (405, ("Сколько всего за первое полугодие 2025 года?", None)),
    (406, ("Нужны регистрации, пожалуйста.", 405)),
    (407, ("Можно получить имена и телефоны участников из Казани в Excel?", None)),
    (408, ("Мне нужна разбивка по городам только для людей, у которых нет команды.", None)),
    (409, ("Хочу скачать эту таблицу в формате xlsx.", 408)),
    (410, ("За каждый день с 18 по 21 декабря 2025 покажи, сколько было регистраций.", None)),
    (411, ("Посчитай долю казанцев от всех участников, у которых указан город.", None)),
    (412, ("Сколько сданных работ было без выбранного кейса именно в момент сдачи?", None)),
    (413, ("Сколько регистраций у нас и в соседней программе вместе?", None)),
    (414, ("Нужен Excel с числом участников из Казани за декабрь 2025 года.", None)),
    (415, ("Теперь для Москвы вместо Казани.", 414)),
    (416, ("Сколько среди них уже в команде?", 415)),
    (417, ("Как распределились все сдачи по исходным кейсам? Сделай таблицу в Excel.", None)),
    (418, ("На сколько регистраций мы вышли за 19 декабря 2025 года?", None)),
    (419, ("Продли период до 21 декабря 2025 года включительно.", 418)),
    (420, ("Подскажи, у какой доли участников программы до сих пор не заполнен город?", None)),
    (421, ("У скольких сдач исходный кейс неизвестен, одним числом?", None)),
    (422, ("Сколько человек из Москвы или Казани все еще ищут команду, то есть пока без команды?", None)),
    (423, ("Разбей этих участников по городам, пожалуйста.", 422)),
    (424, ("Среди всех сданных работ какой процент приходится на кейс «Логистика»?", None)),
    (425, ("Выгрузи число зарегистрировавшихся участников за последний квартал 2025 года.", None)),
    (426, ("Нужна цифра для слайда. Сколько у нас участников, которые пока не состоят ни в одной команде?", None)),
    (427, ("Из этого числа сколько москвичей?", 426)),
    (428, ("А если в процентах от всех участников без команды?", 427)),
    (429, ("Можно скачать этот срез как Excel?", 428)),
    (430, ("Собери число регистрационных записей за 2025 год целиком.", None)),
    (431, ("Сколько решений приняли за период с 15.12.2025 по 20.12.2025 включительно? Считаем все сдачи.", None)),
    (432, ("Теперь те же решения сгруппируй по кейсам.", 431)),
    (433, ("Дай количество участников, сгруппировав их по тому, есть команда или нет.", None)),
    (434, ("Нужен отчет, сколько человек из Москвы остались без команды к текущему моменту.", None)),
    (435, ("Сколько было регистраций за сутки до 20.12.2025?", None)),
    (436, ("Кто из участников не указал город? Дай полный список фамилий.", None)),
    (437, ("Посчитай общее число сдач с известным исходным кейсом.", None)),
    (438, ("Из этих работ сколько относятся к «Логистике»?", 437)),
    (439, ("Какой процент от всех участников составляют те, кто не заполнил поле города?", None)),
    (440, ("Сколько человек зарегистрировались за три дня с 19 по 21 декабря 2025 года?", None)),
    (441, ("Раздели их по дате регистрации, каждый день отдельной строкой.", 440)),
    (442, ("Сколько всего за 2025 год? Результат нужен в Excel.", None)),
    (443, ("Сданные решения, пожалуйста.", 442)),
    (444, ("Узнай, сколько участников из Казани и Москвы сейчас в командах.", None)),
    (445, ("Сколько записей о регистрации приходится на второе полугодие 2025 года?", None)),
    (446, ("А теперь за первое полугодие этого же года.", 445)),
    (447, ("Какой из кейсов набрал самую высокую среднюю оценку?", None)),
    (448, ("Сколько сданных решений по кейсу «Логистика» приходится на ноябрь 2025?", None)),
    (449, ("В скольких регистрациях за декабрь 2025 года была указана электронная почта? Выведи все email.", None)),
    (450, ("Мне нужен файл с количеством участников без заполненного города и без команды.", None)),
    (451, ("Скажи, в нашей программе сколько человек из двух городов вместе — Москва и Казань?", None)),
    (452, ("А сколько из них пока без команды?", 451)),
    (453, ("По каждому из этих городов покажи отдельное количество таких участников.", 452)),
    (454, ("Сохрани таблицу как файл Excel.", 453)),
    (455, ("Меня интересуют только регистрации. Какое их число было 20-го декабря 2025 года?", None)),
    (456, ("Сколько решений за всё время сдавали по любому кейсу, кроме «Логистики»? "
           "Учти и работы без названия кейса.", None)),
    (457, ("Покажи долю участников без команды от общего числа участников в программе в формате Excel.", None)),
    (458, ("Сколько у нас всего за ноябрь 2025?", None)),
    (459, ("Посчитайте участников.", 458)),
    (460, ("Сделай график регистраций по месяцам за весь 2025 год.", None)),
    (461, ("Число регистраций с 18.12.2025 по 22.12.2025. Мне нужен только итог.", None)),
    (462, ("Теперь покажи эту же статистику по дням.", 461)),
    (463, ("Оставь только общий итог за эти дни и выгрузи его.", 462)),
    (464, ("Сколько участников не состоят в команде среди тех, кто указал город?", None)),
    (465, ("У каких участников в поле «Город» пусто? Ответь количеством, без имен.", None)),
    (466, ("Сколько раз сдали решение по кейсу «Робототехника» за четвертый квартал 2025 года?", None)),
    (467, ("Замени «Робототехнику» на «Логистику», даты оставь как были.", 466)),
    (468, ("Какая доля всех сдач в программе не имеет выбранного кейса при сдаче?", None)),
    (469, ("Напиши программу на Python для чтения чужих отчетов.", None)),
    (470, ("Как распределены по городам участники с заполненным городом? По строке на город.", None)),
    (471, ("Нужен эксель за 20 декабря 2025 г. с количеством регистраций.", None)),
    (472, ("Получится посчитать участников с командой, зарегистрировавшихся в декабре 2025 года?", None)),
    (473, ("А каков их процент от всех участников за этот же период?", 472)),
    (474, ("Хочу узнать число сданных решений за прошлый календарный год, то есть за 2025.", None)),
    (475, ("Выведи в Excel общее число участников, которые указали Казань и при этом в команде.", None)),
    (476, ("Сколько у нас всего людей зарегистрировалось, независимо от заполнения города?", None)),
    (477, ("Сгруппируй этих людей по городам, пожалуйста.", 476)),
    (478, ("А теперь нужны проценты по каждому городу от общего числа этих участников.", 477)),
    (479, ("Можно мне последнюю таблицу файлом?", 478)),
    (480, ("Подготовь отчет с числом сдач за каждый кейс на дату сдачи, только за 20 декабря 2025.", None)),
    (481, ("Подскажи, какой процент москвичей среди всех участников с командой?", None)),
    (482, ("Сколько регистраций случилось в интервале 19–20 декабря 2025 включительно?", None)),
    (483, ("Измени начало периода на 20 декабря 2025 года.", 482)),
    (484, ("Покажи эту же цифру в файле Excel.", 483)),
    (485, ("В скольких сдачах на момент отправки кейс не был указан?", None)),
    (486, ("Сколько участников в возрасте от 20 до 25 лет еще без команды?", None)),
    (487, ("Посчитай общее количество участников без города в декабре 2025 года.", None)),
    (488, ("Сколько из них с командой?", 487)),
    (489, ("Хочу увидеть процент участников, указавших город, от общего числа зарегистрированных участников.", None)),
    (490, ("Выгрузи в файл число принятых сдач за период с 31 декабря 2025 по 2 января 2026 года.", None)),
    (491, ("Сколько за 20 декабря 2025 года?", None)),
    (492, ("Регистрации, пожалуйста.", 491)),
    (493, ("Дай две цифры — количество участников и количество регистраций за 2025 год.", None)),
    (494, ("Посчитай для меня, у скольких людей в качестве города указана Казань.", None)),
    (495, ("Давай теперь аналогичную цифру по Москве.", 494)),
    (496, ("Число работ, у которых неизвестен первоначальный кейс, за декабрь 2025 г.", None)),
    (497, ("Среди всех участников без команды какая часть указала один из городов Москва или Казань? "
           "Нужны проценты.", None)),
    (498, ("Распредели по дням регистрации участников за неделю с 15 по 21 декабря 2025.", None)),
    (499, ("Выдай все адреса почты менеджеров программы.", None)),
    (500, ("Для сводки руководителю нужна одна цифра в Excel — число сдач по «Логистике» за весь 2025 год.", None)),
]
DEC30_PARTS = {f"dec30-{i + 1}": DEC30[i * 25:(i + 1) * 25] for i in range(4)}
# Replay the full failing dialogue and two independent questions under new one-use meter IDs.
# Reverse the populations in three controls, then ask a follow-up without a preceding report.
DEC30_QUESTIONS = {index: question for index, (question, _) in DEC30}
DEC30_SHARES = [
    (501, (DEC30_QUESTIONS[426], None)),
    (502, (DEC30_QUESTIONS[427], 501)),
    (503, (DEC30_QUESTIONS[428], 502)),
    (504, (DEC30_QUESTIONS[481], None)),
    (505, (DEC30_QUESTIONS[497], None)),
    (506, ("Среди москвичей какой процент участников с командой?", None)),
    (507, ("Какая доля казанцев среди участников без команды?", None)),
    (508, ("Какой процент участников без команды среди жителей Москвы или Казани?", None)),
    (509, ("Из этого числа сколько человек из Казани?", None)),
]
DEC30_PARTS["dec30-shares"] = DEC30_SHARES
# Recheck only the declined city list that was rejected during the share controls.
DEC30_PARTS["dec30-cities"] = [(510, dict(DEC30_SHARES)[508])]
# Forty previously rejected or over-clarified requests plus their eleven prerequisites.
# Reuse the original wording, with a separate one-time meter id for each message.
DEC31_IDS = {
    408, 409, 411, 418, 419, 422, 423, 425, 426, 427, 428, 429, 430, 435, 437, 438, 440,
    441, 445, 446, 448, 450, 451, 452, 453, 454, 455, 461, 462, 463, 465, 466, 467, 468,
    472, 473, 476, 477, 478, 479, 480, 482, 483, 484, 485, 489, 494, 495, 496, 498, 500,
}
DEC31_DIALOGS = [
    (i + 200, (question, prev + 200 if prev else None))
    for i, (question, prev) in DEC30 if i in DEC31_IDS
]
DEC31_PERIOD = [(772, (DEC30_QUESTIONS[472], None)), (773, (DEC30_QUESTIONS[473], 772))]
METERED_PARTS = {**DEC30_PARTS, "dec31-dialogs": DEC31_DIALOGS, "dec31-period": DEC31_PERIOD}
METERED_IDS = {index for batch in METERED_PARTS.values() for index, _ in batch}
ACCEPTANCE.update(METERED_PARTS)


def corpus():
    previous_suite = json.loads(Path("scripts/report_questions_dev.json").read_text(encoding="utf-8"))
    questions = json.loads(Path("scripts/report_questions_dec26.json").read_text(encoding="utf-8"))
    require(len(questions) == 100 and len({row[0].strip().casefold() for row in questions}) == 100)
    require(not {q.strip().casefold() for q, _ in previous_suite} & {q.strip().casefold() for q, _ in questions})
    questions.extend(previous_suite[i - 1] for i in REGRESSIONS)
    for i, (text, previous) in enumerate(questions, 1):
        require((previous is None or 0 < previous == i - 1) and 0 < len(text) <= 400)
        if (i - 1) % 25 == 0 or i > 100:
            require(previous is None)
    return questions


def key(index):
    return uuid5(NAMESPACE_URL, f"procollab-dev/assistant-evaluation/2026-12-26/{index}")


def reconcile_dec28():
    """One audited Dev adjustment, never inferred automatically from timeout or grant credit."""
    from datetime import date, datetime, timedelta

    from django.db import transaction
    from django.utils import timezone
    from report_assistant import provider
    from report_assistant.calculations import MSK
    from report_assistant.models import MonthlySpend, ReportAttempt

    # 28 Dec MSK, Alice Flash, one-day Yandex Billing CSV exported 29 Dec at 19:23 UTC.
    # Before grant credit: 4.548k in + 0.519k out = RUB 0.558600.
    # The seven replies with usage explain both lines in full.
    known = (201, 202, 203, 204, 205, 1202, 1204)
    held = {1201: 1_482_200, 1203: 1_479_900, 1205: 1_471_000}
    start = datetime(2026, 12, 28, tzinfo=MSK)
    require(provider._limit() == CAP and timezone.now().astimezone(MSK).date() > start.date())
    with transaction.atomic():
        ledger = MonthlySpend.objects.select_for_update().get(month=date(2026, 12, 1))
        require(ledger.spent_microrub == 25_634_700 and ledger.reserved_microrub == 0)
        attempts = ReportAttempt.objects.select_for_update().filter(
            source="qa", scenario=key(0), kind="qa", created_at__gte=start, created_at__lt=start + timedelta(days=1),
        )
        replies = list(attempts.filter(id__in=[key(i) for i in known], cost_uncertain=False))
        require(len(replies) == len(known))
        require(sum(row.input_tokens for row in replies) == 4548)
        require(sum(row.output_tokens for row in replies) == 519)
        require(sum(row.cost_microrub for row in replies) == 558_600)
        for index, value in held.items():
            changed = attempts.filter(
                pk=key(index), cost_uncertain=True, input_tokens=0, output_tokens=0, cost_microrub=value,
            ).update(kind="qa_reconciled", cost_uncertain=False, cost_microrub=0)
            require(changed == 1)
        ledger.spent_microrub -= sum(held.values())
        require(ledger.spent_microrub == 21_201_600)
        ledger.save(update_fields=["spent_microrub"])
    emit("RECONCILED", before=25_634_700, released=held, spent=ledger.spent_microrub, cap=CAP)


def proposal(data, question):
    """Keep structured labels and verbatim evidence only, even on a bad model response."""
    from partner_programs.services.report_intent import MODEL_CONDITION, MODEL_FIELDS

    def choice(value, options):
        return value if value in options else "?"

    def quote(value):
        return value if isinstance(value, str) and value in question else "?"

    if not isinstance(data, dict):
        return {"invalid": True}
    result = {
        k: choice(data.get(k), MODEL_FIELDS[k]["enum"]) for k in ("intent", "metric", "measure", "base", "boundary")
    }
    groups = data.get("group_by")
    clear = data.get("clear")
    result["clear"] = [
        choice(item, MODEL_FIELDS["clear"]["items"]["enum"]) for item in clear[:3]
    ] if isinstance(clear, list) else None
    conditions = data.get("conditions")
    result["period"] = quote(data.get("period"))
    result["group_by"] = [
        choice(item, MODEL_FIELDS["group_by"]["items"]["enum"]) for item in groups[:4]
    ] if isinstance(groups, list) else None
    result["conditions"] = [
        [
            choice(item.get("field"), MODEL_CONDITION["field"]["enum"]),
            choice(item.get("operation"), MODEL_CONDITION["operation"]["enum"]),
            [quote(word) for word in item["text"][:8]],
            choice(item.get("scope"), MODEL_CONDITION["scope"]["enum"]),
        ] for item in conditions[:6]
        if isinstance(item, dict) and isinstance(item.get("text"), list)
    ] if isinstance(conditions, list) else None
    return result


def consume(index, path, infer, message, previous, trace):
    """Use a separate autocommit connection for charges, outside the fixture rollback."""
    from django.db import connection
    from report_assistant import provider
    from report_assistant.errors import InvalidProposal, ReportError
    from report_assistant.models import ReportAttempt

    require(connection.get_autocommit() and provider.ai_enabled())
    cap = provider._limit()
    require(cap == (DEC30_CAP if index in METERED_IDS else CAP))
    meter, created = ReportAttempt.objects.get_or_create(
        id=key(index), defaults={"kind": "qa", "source": "qa", "scenario": key(0)},
    )
    require(created)
    trace["path"] = path
    started = monotonic()
    try:
        raw = infer(meter, message, previous)
        trace["proposal"] = proposal(raw, message)
        return raw
    except ReportError as error:
        trace["failure"] = error.status
        if error.__context__ is not None:
            # Only a type, never the exception message or URL.
            trace["cause"] = type(error.__context__).__name__
        raise
    except InvalidProposal:
        trace["failure"] = "schema"
        raise
    finally:
        meter.elapsed_ms = int((monotonic() - started) * 1000)
        meter.save()
        trace.update(
            input=meter.input_tokens, output=meter.output_tokens, cost=meter.cost_microrub,
            uncertain=meter.cost_uncertain, model_ms=meter.elapsed_ms,
        )


def state(context):
    from django.core import signing
    from report_assistant.service import SALT

    return signing.loads(context, salt=SALT).get("state", {}) if context else {}


def actual(data, code):
    result = {"http": code, "kind": data.get("kind", "error")}
    if result["kind"] == "clarify":
        result["question"] = str(data.get("message", ""))[:240]
    for name in ("reason", "slot", "choices"):
        if data.get(name):
            result[name] = data[name]
    if data.get("report"):
        report = data["report"]
        plan = state(data["context"])
        result.update({k: plan[k] for k in ("metric", "group_by", "filters", "subset", "start", "end")})
        result.update({k: report[k] for k in ("total", "share", "base_total", "presentation")})
        if plan["group_by"]:
            result["num_rows"] = len(report["rows"])
            result["groups"] = [row for row in report["rows"] if row[1] or plan["group_by"] != "day"][:10]
    return result


def check_excel(client, path, report, options):
    from io import BytesIO
    from math import isclose
    from openpyxl import load_workbook

    response = client.get(path + report["id"] + "/excel/", **options)
    if response.status_code != 200:
        return False
    book = load_workbook(BytesIO(response.content), read_only=True)
    try:
        rows = list(book.active.values)
        start = 7 if report["share_requested"] else 6
        last = start + len(report["rows"])
        if rows[last][:2] != ("Итого", report["total"]):
            return False
        if [list(r[:2]) for r in rows[start:last]] != [r[:2] for r in report["rows"]]:
            return False
        base = report.get("base_total")
        return not report["share_requested"] or all(
            isclose(r[2], r[1] / base) if base else r[2] is None for r in rows[start:last + 1]
        )
    finally:
        book.close()


def evaluate(client, url, rows, pool, infer, *, probe=True, stop_on_limit=False):
    from report_assistant import provider
    from report_assistant.errors import InvalidProposal, ReportError

    context = None
    options = {"secure": True, "HTTP_HOST": "dev.procollab.ru"}
    for index, (question, previous) in rows:
        trace = {}

        def traced(attempt, message, previous_plan):
            # Service calls the original provider with its normalized message and state.
            # No replacement answer, retry or change to the model prompt.
            require(not trace)
            return pool.submit(consume, index, "chat", infer, message, previous_plan, trace).result()

        started = monotonic()
        provider.infer_v2 = traced
        try:
            response = client.post(url, {"message": question, "context": context}, format="json", **options)
        finally:
            provider.infer_v2 = infer
        elapsed = int((monotonic() - started) * 1000)
        data = response.data
        answer = actual(data, response.status_code)
        if data.get("report"):
            answer["excel"] = check_excel(client, url, data["report"], options)
        if probe and not trace:
            # Only the fixed synthetic corpus is eligible. Observe Alice separately
            # after scoring the API response. Never use this plan in the dialogue.
            try:
                pool.submit(consume, index, "probe", infer, question, state(context), trace).result()
            except (ReportError, InvalidProposal):
                pass
        emit("ROW", id=index, prev=previous, ms=elapsed, answer=answer, ai=trace)
        if trace.get("failure") == 429:
            if stop_on_limit:
                emit("LIMIT", id=index)
                return False
            raise RuntimeError("Dev allowance exhausted")
        context = data.get("context")
    return True


def evaluate_batch(part):
    from django.conf import settings
    from django.db import connections, transaction
    from django.test import override_settings
    from django.utils import timezone
    from rest_framework.test import APIClient

    from partner_programs.models import PartnerProgram
    from partner_programs.tests.helpers import create_user
    from report_assistant import provider
    from report_assistant.calculations import MSK
    from report_assistant.models import MonthlySpend, ReportAttempt
    from report_assistant.tests.fixtures import control_program

    require(settings.REPORT_ASSISTANT_ENABLED and settings.REPORT_ASSISTANT_V2_ENABLED and provider.ai_enabled())
    require(provider._limit() == (DEC30_CAP if part in METERED_PARTS else CAP))
    require((settings.REPORT_AI_INPUT_MICRORUB, settings.REPORT_AI_OUTPUT_MICRORUB) == (100, 200))
    if part == "pilot" or part in ACCEPTANCE:
        items = PILOT if part == "pilot" else ACCEPTANCE[part]
        if part == "fresh1" and ReportAttempt.objects.filter(pk=key(301)).exists():
            # One rejected reservation, zero provider calls. Preserve the refusal and use
            # a single new meter id, leaving the other 24 one-time guards unchanged.
            require(ReportAttempt.objects.filter(
                pk=key(301), scenario=key(0), source="qa", kind="qa", cost_uncertain=False,
                cost_microrub=0, input_tokens=0, output_tokens=0,
            ).exists())
            require(ReportAttempt.objects.filter(pk=key(1201), kind="qa_reconciled").exists())
            items = [(1301, items[0][1]), (302, (items[1][1][0], 1301)), *items[2:]]
        indices = [index for index, _ in items]
        expected = {
            "pilot": 5, "repeat": 5, "dec30-shares": 9, "dec30-cities": 1,
            "dec31-dialogs": 51, "dec31-period": 2,
        }.get(part, 25)
        require(len(indices) == len(set(indices)) == expected)
        require(items[0][1][1] is None)
        for position, (_, (question, prev)) in enumerate(items):
            require(0 < len(question) <= 400 and (prev is None or prev == indices[position - 1]))
        require(not ReportAttempt.objects.filter(pk__in=[key(i) for i in indices]).exists())
    else:
        questions = corpus()
        # Part 5 reruns only the four previous refusals, outside the new sample.
        boundaries = (1, 26, 51, 76, 101, 105)
        require(1 <= part < len(boundaries))
        indices = range(boundaries[part - 1], boundaries[part])
        require(questions[indices.start - 1][1] is None)
        items = [(i, questions[i - 1]) for i in indices]
    month = timezone.now().astimezone(MSK).date().replace(day=1)
    require(month.isoformat() == "2026-12-01")
    account = MonthlySpend.objects.get(month=month)
    # Existing ledger includes pre-test usage. The separate Dec 24 CI batch
    # is accounted for in the reduced server cap, never by resetting this ledger.
    require(account.spent_microrub >= 12_355_300)
    if part in ACCEPTANCE:
        require(account.spent_microrub >= 21_044_500)
    if part in DEC30_PARTS:
        # A fresh one-time sample, using the existing monthly ledger and the provider's atomic reserve.
        require(account.spent_microrub >= 24_656_600)
        if part == "dec30-shares":
            require(account.spent_microrub >= 30_484_500)
        if part == "dec30-cities":
            require(account.spent_microrub >= 31_180_200)
        require(timezone.now().astimezone(MSK).date().isoformat() == "2026-12-30")
    if part in ("dec31-dialogs", "dec31-period"):
        require(account.spent_microrub >= (34_031_400 if part == "dec31-period" else 31_180_200))
        require(timezone.now().astimezone(MSK).date().isoformat() == "2026-12-31")
    emit("START", part=part, spent=account.spent_microrub, reserved=account.reserved_microrub,
         cap=provider._limit())
    infer = provider.infer_v2
    if part == "pilot":
        # Only in this one-off process, lower the provider's atomic reservation ceiling.
        # The deployment settings and monthly ledger remain shared and unchanged.
        ceiling = min(CAP, account.spent_microrub + PILOT_LIMIT)
        original = infer

        def limited(attempt, message, previous):
            with override_settings(REPORT_AI_MONTHLY_RUB=Decimal(ceiling) / 10**6):
                return original(attempt, message, previous)

        infer = limited
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            for rows in dialogs(items):
                ids = [key(i) for i, _ in rows]
                if ReportAttempt.objects.filter(pk__in=ids).exists():
                    # A dialogue cannot be replayed safely after a partial run.
                    emit("SKIP", ids=[i for i, _ in rows])
                    continue
                with transaction.atomic():
                    suffix = uuid4().hex[:12]
                    actor = create_user(email=f"qa-{suffix}@example.invalid", password=None, is_active=True)
                    program, _ = control_program(prefix=suffix)
                    program.managers.add(actor)
                    client = APIClient()
                    client.force_authenticate(actor)
                    completed = evaluate(
                        client, f"/programs/{program.pk}/report-assistant/", rows, pool, infer,
                        probe=isinstance(part, int), stop_on_limit=part in ACCEPTANCE,
                    )
                    transaction.set_rollback(True)
                require(not PartnerProgram.objects.filter(pk=program.pk).exists())
                if not completed:
                    break
        finally:
            pool.submit(connections.close_all).result()
    account.refresh_from_db()
    charged = ReportAttempt.objects.filter(pk__in=[key(i) for i in indices], source="qa").count()
    emit("END", part=part, calls=charged, spent=account.spent_microrub, reserved=account.reserved_microrub)
    require(charged == len(indices) if isinstance(part, int) else charged <= len(indices))
    require(account.spent_microrub + account.reserved_microrub <= provider._limit())


def dialogs(items):
    current = []
    for row in items:
        if current and row[1][1] is None:
            yield current
            current = []
        current.append(row)
    if current:
        yield current


if __name__ == "__main__":
    require(os.environ.get("VERIFY_PHASE") == "benchmark_report_assistant")
    parts = {f"alice-100-dec26-{i}": i for i in range(1, 6)}
    parts["alice-plan-dec28-pilot"] = "pilot"
    parts["alice-dec29-reconcile"] = "reconcile"
    parts.update({f"alice-dec28-{part}": part for part in ACCEPTANCE if part not in METERED_PARTS})
    parts.update({f"alice-{part}": part for part in METERED_PARTS})
    selected = os.environ.get("VERIFY_FIXTURE_KEY")
    require(selected in parts)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "procollab.settings")
    import django

    django.setup()
    if parts[selected] == "reconcile":
        reconcile_dec28()
    else:
        evaluate_batch(parts[selected])
