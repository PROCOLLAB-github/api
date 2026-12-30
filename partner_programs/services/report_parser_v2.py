"""Route safe requests to Alice, retaining a standalone local parser for offline use."""

import re
from calendar import monthrange
from copy import deepcopy
from datetime import date

from . import report_dialog as dialog
from . import report_intent
from . import report_parser as v1
from .report_dialog import unsupported
from .report_catalog import DIMENSIONS, METRICS, UNKNOWN_ORIGINAL_CASE, new_plan
from .report_language import (
    AMONG_PRIOR, NO_TEAM, PERIOD_MENTION, calendar_options, denominator_spans, looks_temporal, period_options,
)
from .report_values import CITY_PATTERN, city_name, inflected, key

GROUPS = {
    ("original_case" if group == "case" else group): pattern for group, pattern in v1.GROUP_PATTERNS.items()
}
GROUPS["city"] += r"|\b(?:по\s+городам|по\s+месту\s+жительства)\b"
TEAM_SPLIT = r"\b(?:с\s+командой\s+и\s+без\s+команды|без\s+команды\s+и\s+с\s+командой)\b"
GROUPS["team"] += "|" + TEAM_SPLIT
GROUPS["original_case"] += (
    r"|\b(?:по\s+исходным\s+кейсам|(?:по\s+каждому|каждого)\s+(?:исходно(?:му|го)\s+)?кейс[уа])\b"
)
TEAM_WITHOUT = v1.TEAM_WITHOUT + "|" + NO_TEAM + (
    r"|\b(?:вне\s+команды|не\s+име(?:ет|ют)\s+команды|нет\s+команды)\b"
)
TEAM_WITH = v1.TEAM_WITH + (
    r"|\b(?:(?:состо\w*|вход\w*)\s+в\s+команд\w*|есть\s+команда|име(?:ет|ют)\s+команду)\b"
)
SHARE = r"(?:%|\b(?:процент\w*|дол[яюеиюь]\w*|какая\s+часть|сколько\s+из\s+ста)\b)"
COUNT_ONLY = (
    r"\b(?:только|лишь|достаточно)\s+(?:(?:общего|общее)\s+)?"
    r"(?:количеств[оа]|числ[оа]|в\s+штуках)\b|\bбез\s+процент\w*\b"
)
MISSING_CITY = (
    r"\b(?:не\s+(?:указа\w*|заполн\w*)\s+(?:свой\s+)?город\w*|"
    r"без\s+указанн\w*\s+города|город\s+не\s+(?:указан|заполнен)|без\s+города|"
    r"оставил\w*\s+город\s+пустым)\b"
)
MISSING_CASE = r"\bбез\s+(?:выбранного\s+)?(?:исходного\s+)?кейса(?:\s+при\s+сдаче)?\b"
UNKNOWN_CASE = r"\b(?:исходный\s+кейс\s+неизвестен|(?:имеет\s+)?неизвестный\s+исходный\s+кейс)\b"
SAME_PERIOD = r"\b(?:за|в)\s+(?:этот|тот)\s+же\s+(день|период)\b"
PRESENT_CITY = r"\b(?:указа\w*\s+(?:свой\s+)?город\w*|с\s+указанн\w*\s+город\w*)\b"
ALL_BASE = (
    r"\b(?:от\s+всех(?:\s+(?:участник\w*|регистраци\w*|сдач\w*|работ\w*))?|"
    r"дол[яюеи]\s+всех\s+(?:участник\w*|регистраци\w*|сдач\w*|работ\w*)|"
    r"от\s+общего\s+(?:количества|числа)\s+(?:участник\w*|регистраци\w*|сдач\w*|работ\w*)|"
    r"всех\s+участник\w*\s+программ\w*)\b"
)
REFERENCE = re.compile(
    rf"{AMONG_PRIOR}|\b(?:они|этих|оставши\w*|отобранн\w*|предыдущ\w*|те\s+же|тех\s+же|"
    r"такой\s+же|тот\s+же|по\s+этому\s+кейсу|вместо|продли\w*\s+период|эти\s+дни|"
    r"(?:эту|ту)\s+же\s+статистику|(?:этого|того)\s+же\s+года|"
    r"измени\w*\s+(?:начало|конец)\s+периода|замени\w*(?=\s+[\x22«“])|(?:раздели|разбей)\s+их)\b"
)
FIELD_RESETS = {
    "city": r"\b(?:все\s+города|без\s+фильтра\s+по\s+городу|независимо\s+от\s+город\w*)\b",
    "team": r"\b(?:независимо\s+от\s+команды|без\s+фильтра\s+по\s+команде)\b",
    "original_case": r"\b(?:все\s+кейсы|без\s+фильтра\s+по\s+кейсу)\b",
}
# The v1 safety gate is shared. Only its operation/field restrictions move to
# capability checking here, so percentage requests can reach plan validation.
BLOCKED = re.compile(v1.UNSUPPORTED.pattern.replace(
    r"возраст\w*|оценк\w*|рейтинг\w*|эксперт\w*|выгруз\w*|список|", r"список|",
).replace(
    r"процент\w*|конверси\w*|средн\w*|долю|доля|", "",
).replace(
    r"|\b(?:по\s+(?:неделям|месяцам|кварталам|регионам|годам)|"
    r"без\s+регистрации|прошл(?:ый|ую|ые)\s+(?:год|месяц|неделю))\b", "",
), re.I)
UNAVAILABLE = re.compile(
    r"\b(?:образовани\w*|вуз\w*|возраст\w*|оценк\w*|рейтинг\w*|эксперт\w*|конверси\w*|"
    r"средн\w*|медиан\w*|сумм\w*|внутри\s+кажд\w*|(?:в|для)\s+кажд\w*\s+город\w*|"
    r"по\s+(?:неделям|месяцам|кварталам|регионам|годам)|без\s+регистрации|"
    r"где\s+жил\w*|город\w*\s+(?:тогда|на\s+момент)|до\s+первой\s+сдачи|"
    r"сравни\w*|топ|первые\s+\d+|между\s+период\w*)\b"
)
ASK = re.compile(
    r"\b(?:сколько|скольких|как\s+много|количеств(?:[аеоу]|ом)|в\s+штуках|число|итог[иа]?|сводк[ауи]|"
    r"покаж\w*|посчита\w*|сосчита\w*|вывед\w*|разбей|разбивк\w*|сгруппируй|"
    r"статистик\w*|динамик\w*|график|процент\w*|дол[яюеи]\w*)\b|%"
)
FILLER = re.compile(
    r"\b(?:а|и|в|во|из|на|по|с|от|за|до|без|или|либо|среди|тех|тем|кто|которые|которых|у|нас|"
    r"них|они|это|этих|таких|данной|текущей|программе|программы|программу|ее|их|если|"
    r"уже|вообще|было|есть|одновременно|московскому\s+времени|мск|"
    r"нуж(?:ен|на|но|ны)|общий|уникальн\w*|сохранивши\w*|пришло|пришли|занима\w*|приходится|"
    r"подскажите|подскажи|дай(?:те)?|сделай(?:те)?|"
    r"хочу|можно|давай|нужно|пожалуйста|теперь|потом|еще|числом|числ[аеу]|"
    r"всех|все|всего|общего|общее|составля\w*|состав\w*|люд\w*|человек\w*|"
    r"какой|какую|какая|каков\w*|какое|каким|для|здесь|сейчас|пока|жив\w*|"
    r"зарегистрирова\w*|зарегистрированных|посчитать|считать|только|вместе|отдельно|"
    r"сразу|запис\w*|сохранен\w*|добавь|оставь|период|новый\s+запрос)\b"
)
LIMIT = 600

METRIC_WORDS = (
    "участников", "участники", "участникам", "регистраций", "регистрации", "регистрацию",
    "решений", "решения", "сданных", "сданные",
)


def _one_edit(word, target):
    if len(word) == len(target):
        return sum(a != b for a, b in zip(word, target)) == 1
    if len(word) > len(target):
        word, target = target, word
    return len(target) == len(word) + 1 and any(
        word == target[:index] + target[index + 1:] for index in range(len(target))
    )


def _metric_spellings(message):
    # Never autocorrect names in quotes or infer filters from fuzzy matches.
    def correct(match):
        word = key(match[0])
        # Valid inflections can be a single edit away from another case,
        # e.g. "регистрацией" must not become "регистраций".
        if re.fullmatch(r"регистраци(?:я|и|ю|ей|ею|й|ям|ями|ях)|участник(?:а|у|ом|е|и|ов|ам|ами|ах)?", word):
            return match[0]
        if match["quoted"] or word in METRIC_WORDS or re.search(
            r"\b(?:кейс\w*|город\w*|из|по|только)\s+$", key(message[:match.start()]) + " ",
        ):
            return match[0]
        candidates = [term for term in METRIC_WORDS if word[:2] == term[:2] and _one_edit(word, term)]
        return candidates[0] if len(candidates) == 1 else match[0]

    return re.sub(rf"(?P<quoted>{v1.QUOTED})|\b[а-яё]{{6,12}}\b", correct, message, flags=re.I)


class Observation:
    """Track consumed spans so unmatched conditions can never be dropped silently."""

    def __init__(self, message):
        self.message = message
        self.plain = message.lower().replace("ё", "е")
        self.mask = self.plain
        self.terms = []

    def matches(self, pattern):
        return list(re.compile(pattern).finditer(self.mask))

    def remove(self, first, last):
        self.mask = self.mask[:first] + " " * (last - first) + self.mask[last:]

    def take(self, pattern):
        found = self.matches(pattern)
        for match in found:
            self.remove(*match.span())
        return found

    def add(self, field, operation, value, start, end):
        self.terms.append(([field, operation, value], start, end))
        self.remove(start, end)


def _fixed(observation):
    patterns = [
        ("city", "missing", None, MISSING_CITY),
        ("city", "present", None, PRESENT_CITY),
        ("original_case", "missing", None, MISSING_CASE),
        ("original_case", "eq", UNKNOWN_ORIGINAL_CASE, UNKNOWN_CASE),
        ("team", "eq", "without", TEAM_WITHOUT),
        ("team", "eq", "with", TEAM_WITH),
    ]
    for field, operation, value, pattern in patterns:
        for match in observation.matches(pattern):
            observation.add(field, operation, value, *match.span())


def _literals(observation, metric, previous):
    message = observation.message
    for match in observation.matches(CITY_PATTERN):
        if metric != "submissions":
            observation.add("city", "eq", city_name(message[match.start():match.end()]), *match.span())
    field = "original_case" if metric == "submissions" else "city"
    introducers = (
        r"по\s+(?:исходному\s+)?кейсу|кейс\w*|по|только|составля\w*|состав\w*|приходится\s+на"
        if field == "original_case"
        else r"города|городе|город|из|без|кроме|исключая|только|(?:живет|живут)\s+в"
    )
    # Unquoted unknown names must occupy the location/name position and comprise
    # a single word, or capitalized name components. Arbitrary trailing text is
    # left unconsumed even if a model proposes treating it as a place name.
    name = rf"{v1.QUOTED}|[А-ЯЁ][а-яё-]+(?: [А-ЯЁ][а-яё-]+)*|[а-яё-]+"
    patterns = [rf"\b(?:{introducers})[ ]{{1,3}}(?P<value>{name})\b"]
    patterns[0] = patterns[0][:-2] + r"(?!\w)"
    if field == "original_case":
        patterns.append(rf"(?P<value>{v1.QUOTED})")
    masked = {
        "них", "числа", "ста", "тех", "каких", "фильтра", "команды", "города",
        "программы", "процентов", "разбивки", "регистрации", "дням", "работ", "долю",
        "группировки", "цензуры", "всех", "этих",
    }
    for pattern in patterns:
        for match in observation.matches(pattern):
            first, last = match.span("value")
            value = message[first:last].strip('«»"“”')
            if key(value) in masked or FILLER.fullmatch(key(value)) or ASK.fullmatch(key(value)):
                continue
            introducer = key(message[match.start():first])
            if field == "city" and introducer in {"без", "только"} and not previous:
                continue
            observation.add(field, "eq", city_name(value) if field == "city" else value, first, last)
            if field == "original_case" and introducer in {"по кейсу", "по исходному кейсу", "кейсу"}:
                observation.remove(match.start(), first)


def _consolidate(observation):
    terms = []
    for field in DIMENSIONS:
        matches = sorted((item for item in observation.terms if item[0][0] == field), key=lambda item: item[1])
        if not matches:
            continue
        literal, first, last = matches[0]
        if len(matches) > 1:
            if field not in ("city", "original_case") or any(term[1] != "eq" for term, _, _ in matches):
                raise ValueError
            for (_, _, end), (_, start, _) in zip(matches, matches[1:]):
                if not re.fullmatch(r"[\s,]*(?:(?:и|или|либо)\s+)?(?:из\s+)?", observation.plain[end:start]):
                    raise ValueError
                observation.remove(end, start)
            last = matches[-1][2]
            literal = [field, "in", [term[2] for term, _, _ in matches]]
        if field in ("city", "original_case") and literal[1] in ("eq", "in"):
            prefix = observation.plain[:first]
            if re.search(r"\b(?:кроме|исключая|без|не\s+из)\s*$", prefix):
                literal = [field, "not_in", literal[2] if literal[1] == "in" else [literal[2]]]
                negation = re.search(r"\b(?:кроме|исключая|без|не\s+из)\s*$", prefix)
                observation.remove(*negation.span())
        terms.append((literal, first, last))
    ordered = sorted(terms, key=lambda row: row[1])
    for (_, _, end), (_, start, _) in zip(ordered, ordered[1:]):
        if re.search(r"\b(?:или|либо)\b", observation.plain[end:start]):
            raise ValueError
    return terms


REGISTRATION_ATTRIBUTE = r"\bс\s+регистрацией\b"


def _metrics(observation, previous, groups):
    found = set()
    for metric, definition in METRICS.items():
        if observation.matches(rf"\b(?:{definition.aliases})\b"):
            found.add(metric)
    if "registrations" in found and "participants" in found:
        # A registration timestamp belongs to the people being counted. A separate
        # request for records must instead go through the metric clarification.
        remainder = re.sub(REGISTRATION_ATTRIBUTE, "", observation.mask)
        if not re.search(rf"\b(?:{METRICS['registrations'].aliases})\b", remainder):
            found.discard("registrations")
    if previous and found == {"registrations"} and groups and not ASK.search(observation.mask):
        found.clear()
    if not found and not previous and re.search(r"\bзарегистрирова\w*\b", observation.mask):
        found.add("participants")
    for definition in METRICS.values():
        observation.take(rf"\b(?:{definition.aliases})\b")
    return found


def _unread(observation):
    remainder = FILLER.sub("", ASK.sub("", observation.mask))
    return bool(re.search(r"[\w%]", remainder) or re.search(r"\b(?:не|или|либо)\b", observation.mask))


def _base_terms(plain, terms):
    result = set()
    for start, end in denominator_spans(plain):
        result.update(term[0] for term, first, _ in terms if start < first < end)
    if not result and len(terms) > 1:
        part = re.search(r"\b(?:какая\s+доля|какой\s+процент)\b", plain)
        first_term, start, _ = min(terms, key=lambda item: item[1])
        if part and start >= part.end() and not plain[part.end():start].strip():
            result.add(first_term[0])
    return result


def _prepare(message, previous):
    obs = Observation(message)
    periods = obs.take(PERIOD_MENTION)
    period = message[slice(*periods[0].span())] if len(periods) == 1 else None
    repeated = obs.take(SAME_PERIOD)
    if repeated and (
        period or not previous.get("start") or len(repeated) != 1
        or (repeated[0][1] == "день" and previous["start"] != previous["end"])
    ):
        raise ValueError
    if period:
        obs.take(r"\bвключительно\b")
    if not period and looks_temporal(obs.plain):
        raise ValueError
    groups = [group for group, expression in GROUPS.items() if obs.take(expression)]
    if groups:
        # A conjunction can inherit the preposition of the first grouping.
        following = {
            "day": r"(?:дням|датам)(?:\s+регистрации)?", "city": "городам", "original_case": "кейсам",
            "team": r"наличию\s+команды|командам",
        }
        groups.extend(group for group, words in following.items()
                      if group not in groups and obs.take(rf"\b(?:и|или)\s+(?:{words})\b"))
    measure = "count" if obs.take(COUNT_ONLY) else ("share" if obs.take(SHARE) else "")
    resets = [field for field, expression in FIELD_RESETS.items() if obs.take(expression)]
    # Base cues may contain metric words, which are still needed to identify the metric.
    metrics = _metrics(obs, previous, groups)
    metric = next(iter(metrics)) if len(metrics) == 1 else previous.get("metric")
    _fixed(obs)
    _literals(obs, metric, previous)
    terms = _consolidate(obs)
    # A city and team membership together describe people even when the
    # organizer omits the word "participants". Never infer this across turns.
    if not previous and not metrics and {term[0] for term, _, _ in terms} == {"city", "team"}:
        metrics.add("participants")
    return obs, period, groups, measure, resets, metrics, terms


def _apply(previous, metric, terms, resets, measure, groups, plain):
    switched = not previous or metric != previous.get("metric") or bool(re.match(r"^новый\s+запрос\b", plain))
    plan = new_plan(metric) if switched else deepcopy(previous)
    if switched and previous and metric == previous.get("metric"):
        previous = {}
    if measure == "share":
        plan["measures"] = ["count", "share"]
    elif measure == "count":
        dialog.count_only(plan)
    for field in resets:
        dialog.reset(plan, field)
    relative = bool(re.search(AMONG_PRIOR, plain))
    all_base = bool(re.search(ALL_BASE, plain))
    base = _base_terms(plain, terms)
    if relative:
        for term in list(plan["subset"]):
            dialog.replace(plan, term, "filters")
        plan["subset"] = []
    if all_base or (base and "share" in plan["measures"] and not switched):
        # A named denominator can be narrower than the whole population.
        # Keep the numerator's other restrictions when changing the base.
        for term in list(plan["filters"]):
            if not any(item[0] == term[0] for item in plan["subset"]):
                dialog.replace(plan, term, "subset")
        plan["filters"] = []
    for term, _, _ in terms:
        scope = None
        if term[0] in base or (
            previous and term[1] == "present" and re.search(r"\b(?:считать|среди|от)\b", plain)
        ):
            scope = "filters"
            if "share" in plan["measures"] and term[0] in base:
                dialog.reset(plan, term[0])
        if scope is None and (not previous or relative or all_base):
            scope = "subset" if "share" in plan["measures"] else "filters"
        dialog.replace(plan, term, scope)
    if measure == "share" and not terms and not all_base and not relative and previous and not groups and not (
        plan["subset"] or previous.get("group_by")
    ) and not switched:
        # A count-only selection becomes the numerator, retaining its period.
        plan["subset"], plan["filters"] = plan["filters"], []
    ambiguous = "share" in plan["measures"] and switched and len(plan["subset"]) > 1 and not (base or all_base)
    return plan, switched, ambiguous


def _case_share(plain, previous, competitive):
    match = re.fullmatch(
        r"(?:а )?(?:доля|процент) (?:работ|сдач|решений) по этому кейсу от всех "
        r"(?:сданных )?(?:работ|сдач|решений)(?: за тот же (месяц|период|день))?", plain.strip(" .?!"),
    )
    if not match:
        return None
    terms = previous["filters"] + previous["subset"]
    if len(terms) != 1 or terms[0][:2] != ["original_case", "eq"] or terms[0][2] == UNKNOWN_ORIGINAL_CASE:
        return dialog.result("clarify", message="Для какого кейса посчитать долю?")
    start, end = previous["start"], previous["end"]
    if match[1] == "месяц" and start:
        first = date.fromisoformat(start)
        if first.day != 1 or first.replace(day=monthrange(first.year, first.month)[1]).isoformat() != end:
            return dialog.result("clarify", message="Укажите месяц и год для расчета доли.")
    if match[1] and (not start or (match[1] == "день" and start != end)):
        return dialog.result("clarify", message="За какой период посчитать долю?")
    plan = deepcopy(previous)
    plan.update(measures=["count", "share"], filters=[], subset=terms, group_by=None)
    return dialog.finish(plan, competitive)


def _edit_period(plain, previous, today, years, competitive):
    edit = re.fullmatch(
        r"(?:(?:измени|поменяй) (начало|конец) периода на|продли период до) (.+)", plain.strip(" .?!"),
    )
    if not edit:
        return None
    plan = deepcopy(previous)
    options = calendar_options(edit[2], today, years)
    if not plan["start"] or len(options) != 1:
        return dialog.result("clarify", message="Укажите начало и конец периода с годом.")
    first, last = next(iter(options.values()))
    if not first or first != last or (not edit[1] and last < plan["end"]):
        return dialog.result("clarify", message="Укажите одну дату для изменения границы периода.")
    plan["start" if edit[1] == "начало" else "end"] = first
    if not "1900" <= plan["start"] <= plan["end"] <= "9998-12-31":
        return dialog.result("clarify", message="Проверьте даты начала и конца периода.")
    return dialog.finish(plan, competitive)


def _edit_case(message, previous, competitive):
    """Only replace a single case or narrow a selection with a known case."""
    replace = re.fullmatch(
        rf"замени\s+({v1.QUOTED})\s+на\s+({v1.QUOTED})(?:,?\s+даты\s+оставь\s+как\s+были)?",
        message.strip(" .?!"), re.I,
    )
    select = re.fullmatch(
        rf"(?:из|среди)\s+(?:этих\s+(?:работ|сдач|решений)|них)\s+сколько\s+"
        rf"(?:относятся\s+к|по)\s+(?:кейсу\s+)?({v1.QUOTED})", message.strip(" .?!"), re.I,
    )
    if not replace and not select:
        return None
    plan = deepcopy(previous)
    terms = plan["filters"] + plan["subset"]
    if plan["metric"] != "submissions" or len(terms) > 1:
        return dialog.result("clarify", message="Для каких сдач изменить кейс?")
    if replace:
        if not terms or terms[0][1] != "eq" or not inflected(terms[0][2], replace[1][1:-1]):
            return dialog.result("clarify", message="Какой кейс заменить в предыдущем отчете?")
        terms[0][2] = replace[2][1:-1]
    else:
        if terms and (
            terms[0][1] != "present" or key(select[1][1:-1]) in {
                key(UNKNOWN_ORIGINAL_CASE), key(DIMENSIONS["original_case"].missing),
            }
        ):
            return dialog.result("clarify", message="Сохранить прежнее условие по кейсу или заменить его?")
        dialog.replace(plan, ["original_case", "eq", select[1][1:-1]])
        dialog.count_only(plan)
    return dialog.finish(plan, competitive)


def _context_action(plain, previous, competitive):
    """Only complete commands on a known selection. Free text still goes to Alice."""
    metric = previous["metric"]
    if re.fullmatch(
        r"(?:оставь |покажи )?(?:только )?(?:общий )?итог за эти дни(?: и (?:его|это))?", plain.strip(" .?!"),
    ) and previous["group_by"] == "day":
        return dialog.finish({**previous, "group_by": None, "measures": ["count"]}, competitive)
    if metric == "submissions" and "по этому кейсу" in plain:
        return _case_share(plain, previous, competitive)
    if "вместо" in plain and re.search(CITY_PATTERN, plain):
        replacement = re.fullmatch(
            rf"(?:а )?(?:теперь )?(?:такой же (?:подсчет|отчет) )?(?:для |из )?"
            rf"({CITY_PATTERN}) вместо ({CITY_PATTERN})", plain.strip(" .?!"),
        )
        plan = deepcopy(previous)
        cities = [term for term in plan["filters"] + plan["subset"] if term[0] == "city"]
        if not replacement or len(cities) != 1 or cities[0][1:] != ["eq", city_name(replacement[2])]:
            return dialog.result("clarify", message="Какой город оставить в отчете?")
        cities[0][2] = city_name(replacement[1])
        return dialog.finish(plan, competitive)
    obs = Observation(plain)
    if obs.take(AMONG_PRIOR) and metric == "participants":
        share = bool(obs.take(SHARE))
        _fixed(obs)
        if len(obs.terms) == 1 and obs.terms[0][0][0] == "team" and not _unread(obs):
            term = obs.terms[0][0]
            plan = deepcopy(previous)
            population = plan["filters"] + plan["subset"]
            if any(item[0] == "team" for item in population):
                return dialog.result("clarify", message="Сохранить прежнее условие по команде или заменить его?")
            plan["filters"], plan["subset"] = population, [term]
            plan["measures"] = ["count", "share"] if share else ["count"]
            return dialog.finish(plan, competitive)

    obs = Observation(plain)
    groups = [name for name, pattern in GROUPS.items() if obs.take(pattern)]
    if metric == "participants" and obs.take(r"\bпо дате регистрации\b"):
        groups.append("day")
    if metric == "participants" and obs.take(r"\bпо каждому из этих городов\b"):
        groups.append("city")
    if not groups and obs.take(r"\b(?:за|на)\s+каждый\s+день\b"):
        groups = ["day"]
    if len(groups) != 1:
        return None
    requested_share = obs.take(r"\b(?:нужны )?(?:проценты|доли)\s+от общего числа этих участников\b")
    obs.take(r"\b(?:разложи|увидеть|те\s+же|тех\s+же|оставши\w*|отобранн\w*|эту же статистику|"
             r"раздели их|каждый день отдельной строкой|отдельное количество таких)\b")
    if metric == "participants":
        obs.take(r"\bребят\w*\b")
    obs.take(rf"\b(?:{METRICS[metric].aliases})\b")
    obs.take(r"\b(?:покаж\w*|разбей|сгруппируй|этих|хочу|отдельно|теперь|а|пожалуйста)\b")
    if re.search(r"[\w%]", obs.mask):
        return None
    plan = deepcopy(previous)
    if requested_share:
        population = plan["filters"] + plan["subset"]
        if metric != "participants" or len({t[0] for t in population}) != len(population):
            return None
        plan["filters"] = population
        plan["subset"] = []
        plan["measures"] = ["count", "share"]
    return dialog.resolve(
        plan, previous, None, groups, competitive=competitive, switched=False,
        ambiguous=False, has_terms=True,
    )


def _generic_count(plain, today, years, competitive):
    # A period does not identify a population. Keep it through the answer to the metric question.
    match = re.fullmatch(
        r"(?:сколько|посчитай(?:те)?|покажи(?:те)?\s+итог|какое\s+количество)"
        r"(?:\s+(?:у нас|всего|было|в программе|за период))*"
        r"(?:\s+(?:за|в|на)\s+(.+))?", plain.strip(" .!?"),
    )
    if match:
        options = calendar_options(match[1], today, years) if match[1] else None
        if options != {}:
            return dialog.ask_metric(options, competitive)
    return None


def parse_message(message, previous, pending, *, today, years, competitive, infer=None, as_file=False):
    message = message.strip()
    if not 1 <= len(message) <= LIMIT:
        return unsupported()
    plain = message.lower().replace("ё", "е")
    unquoted = re.sub(v1.QUOTED, '""', message)
    # A predicate after "в программе" does not name another program.
    guarded = re.sub(r"\bв программе (?=не име\w* (?:выбранного )?кейса\b)", "", unquoted, flags=re.I)
    if not unquoted.strip(' "') or BLOCKED.search(guarded) or v1.CONTACT.search(message):
        return unsupported()
    if v1.OTHER_ZONE.search(plain):
        return dialog.result("clarify", message="Укажите даты по московскому времени (МСК, UTC+3).")
    if report_intent.disallowed(message):
        return unsupported("unavailable")
    if "участник" in plain and re.search(r"\bпо\s+москве\b", plain) and PERIOD_MENTION.search(plain):
        return dialog.result(
            "clarify", message="Уточните запрос. Нужны участники из Москвы или все участники по московскому времени?",
        )
    if not infer and UNAVAILABLE.search(re.sub(v1.QUOTED, "", plain)):
        return unsupported("unavailable")
    chosen = dialog.choose(message, pending)
    if chosen:
        answer = dialog.next_question(chosen, pending.get("remaining"), competitive)
        if pending.get("as_file"):
            answer["as_file"] = True
        return answer
    plain = key(unquoted)
    if re.match(r"^новый\s+запрос\b", plain):
        previous = {}
        pending = None
        plain = re.sub(r"^новый\s+запрос\b[\s:,.]*", "", plain)
    refers_to_previous = bool(REFERENCE.search(plain))
    if refers_to_previous:
        if pending:
            return dialog.result(
                "clarify", pending=pending, message="Сначала уточните условия предыдущего отчета.",
                choices=[item[0] for item in pending["options"]], slot=pending["slot"],
            )
        if not previous:
            return dialog.result("clarify", message="Какая группа нужна? Сначала укажите, кого или что посчитать.")
        if unquoted != message:
            action = _edit_case(message, previous, competitive)
        else:
            action = _edit_period(plain, previous, today, years, competitive)
            if not action:
                action = _context_action(plain, previous, competitive)
        if action:
            return action
    if not previous:
        question = _generic_count(plain, today, years, competitive)
        if question:
            return question
    message = _metric_spellings(message)
    if infer:
        return report_intent.interpret(
            message, previous, infer, today=today, years=years, competitive=competitive,
            refers_to_previous=refers_to_previous,
        )
    plain = key(message)
    try:
        obs, period, groups, measure, resets, metrics, terms = _prepare(message, previous)
    except ValueError:
        return unsupported("unavailable")
    if len(metrics) > 1:
        if terms or groups or resets:
            return unsupported("unavailable")
        options = period_options(period, today, years) if period else None
        if options == {}:
            return unsupported("unavailable")
        return dialog.ask_metric(options, competitive, metrics)
    metric = next(iter(metrics), previous.get("metric"))
    if refers_to_previous and (resets or metric != previous["metric"]):
        return dialog.result("clarify", message="Сохранить прежнюю выборку или начать новый отчет?")
    if not metric and period and not (terms or groups or resets or measure or _unread(obs)):
        options = period_options(period, today, years)
        if options and ASK.search(plain):
            return dialog.ask_metric(options, competitive)
    if not metric or not (
        as_file or previous or ASK.search(plain) or (metrics and groups)
    ):
        return unsupported()
    if _unread(obs):
        return unsupported("unavailable" if ASK.search(plain) else "out_of_scope")
    if not (metrics or terms or groups or measure or period or resets or re.search(ALL_BASE, plain)):
        return unsupported()
    plan, switched, ambiguous = _apply(previous, metric, terms, resets, measure, groups, plain)
    return dialog.resolve(
        plan, previous, period_options(period, today, years) if period else None, groups,
        competitive=competitive, switched=switched, ambiguous=ambiguous, has_terms=bool(terms),
    )
