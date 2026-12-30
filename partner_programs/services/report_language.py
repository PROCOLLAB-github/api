"""Shared Russian report expressions and calendar resolution."""

import re
from calendar import monthrange
from datetime import date, timedelta

SAME_PERIOD = r"\b(?:за|в)\s+(?:этот|тот)\s+же\s+(день|период)\b"
AMONG_PRIOR = (
    r"\b(?:из|среди)\s+(?:них|этих|отобранных|оставшихся|этого\s+(?:числа|количества)|"
    r"этой\s+(?:группы|выборки))\b"
)
NO_TEAM = (
    r"\b(?:без\s+команды|не\s+(?:наш\w*|вступил\w*|состо\w*|вход\w*|вош\w*)\s+"
    r"(?:(?:ни\s+)?в\s+(?:одн\w+\s+)?)?команд\w*)\b"
)
BASE_START = re.compile(
    r"\b(?:среди|(?:от|для)\s+(?:тех|участник\w*|всех|общего\s+(?:числа|количества))|"
    r"из\s+(?:тех|числа|участник\w*))\b"
)
BASE_END = re.compile(
    r"\b(?:сколько|какой|какая|какую|каков\w*|составля\w*|занима\w*|покаж\w*|посчита\w*|"
    r"(?P<verb>имеют|имеет|живет|живут|состо\w*|приходится|уже))\b|[?!.;]|"
    r",(?!\s*(?:кто|котор\w*|у\s+котор\w*|указавш\w*)\b)"
)


def denominator_spans(plain):
    """Offsets of explicit reference populations in the supplied, quote-masked text."""
    for marker in BASE_START.finditer(plain):
        for end in BASE_END.finditer(plain, marker.end()):
            # A verb in "среди тех, кто состоит ..." qualifies the population.
            if end["verb"] and re.search(r"\b(?:кто|котор\w*)\b", plain[marker.end():end.start()]):
                continue
            yield marker.start(), end.start()
            break
        else:
            yield marker.start(), len(plain)


MONTHS = (
    ("январь", "января", "январе"),
    ("февраль", "февраля", "феврале"),
    ("март", "марта", "марте"),
    ("апрель", "апреля", "апреле"),
    ("май", "мая", "мае"),
    ("июнь", "июня", "июне"),
    ("июль", "июля", "июле"),
    ("август", "августа", "августе"),
    ("сентябрь", "сентября", "сентябре"),
    ("октябрь", "октября", "октябре"),
    ("ноябрь", "ноября", "ноябре"),
    ("декабрь", "декабря", "декабре"),
)
MONTH_NUMBER = {
    name: index for index, aliases in enumerate(MONTHS, 1) for name in aliases
}
MONTH_WORD = "(?:" + "|".join(MONTH_NUMBER) + ")"
YEAR = r"\d{4}(?:\s*г(?:\.|ода)?)?"
ISO = r"\d{4}-\d{2}-\d{2}"
NUMERIC = r"\d{1,2}\.\d{1,2}(?:\.\d{4})?"
NAMED = rf"\d{{1,2}}(?:-го)?\s+{MONTH_WORD}(?:\s+{YEAR})?"
ENDPOINT = rf"(?:{ISO}|{NUMERIC}|{NAMED}|\d{{1,2}})"
SEPARATOR = r"\s*(?:[-–—]|\s+по\s+|\s+до\s+)\s*"
RANGE = rf"(?:с\s+)?(?P<left>{ENDPOINT}){SEPARATOR}(?P<right>{ENDPOINT})"
NAMED_MONTH = rf"{MONTH_WORD}(?:\s+{YEAR})?"
ALL_TIME = r"(?:весь|все)\s+(?:период|время)(?:\s+программы)?"
RELATIVE = {"сегодня": 0, "вчера": 1, "позавчера": 2}
PERIOD_MENTION = re.compile(
    rf"(?<!\w)(?:{RANGE}|{ISO}|{NUMERIC}|{NAMED}|{NAMED_MONTH}|"
    rf"{ALL_TIME}|{'|'.join(RELATIVE)})(?!\w)",
    re.IGNORECASE,
)


def find_period(message):
    matches = list(PERIOD_MENTION.finditer(message))
    return matches[0].group() if len(matches) == 1 else None


def looks_temporal(message):
    return bool(
        PERIOD_MENTION.search(message)
        or re.search(
            r"\b(?:за|с|до|после)\s+(?:\d|прошл|текущ|последн|недел|месяц)",
            message,
        )
    )


def _parts(endpoint):
    if re.fullmatch(ISO, endpoint):
        parsed = date.fromisoformat(endpoint)
        return parsed.day, parsed.month, parsed.year
    if re.fullmatch(NUMERIC, endpoint):
        day, month, *year = map(int, endpoint.split("."))
        return day, month, year[0] if year else None
    day, *rest = endpoint.split()
    if not rest:
        return int(day), None, None
    month, *year = rest
    return int(day.removesuffix("-го")), MONTH_NUMBER[month], int(year[0][:4]) if year else None


def period_options(period, today, years):
    """Return inclusive bounds keyed by year, with key None for an unambiguous date."""
    if period is None:
        return {None: (None, None)}
    period = re.sub(r"^(?:за|в|на)\s+", "", period.lower().replace("ё", "е").strip())
    if re.fullmatch(ALL_TIME, period):
        return {None: (None, None)}
    if period in RELATIVE:
        selected = today - timedelta(days=RELATIVE[period])
        return {None: (selected.isoformat(), selected.isoformat())}

    span = re.fullmatch(RANGE, period)
    if span:
        try:
            first_day, first_month, first_year = _parts(span["left"])
            last_day, last_month, last_year = _parts(span["right"])
        except ValueError:
            return {}
        first_month, last_month = first_month or last_month, last_month or first_month
    elif re.fullmatch(rf"{ISO}|{NUMERIC}|{NAMED}", period):
        try:
            first_day, first_month, first_year = _parts(period)
        except ValueError:
            return {}
        last_day, last_month, last_year = first_day, first_month, first_year
    elif re.fullmatch(NAMED_MONTH, period):
        month, *year = period.split()
        first_month = last_month = MONTH_NUMBER[month]
        first_day, last_day = 1, None
        first_year = last_year = int(year[0][:4]) if year else None
    else:
        return {}

    if first_month is None:
        return {}
    crosses_year = first_month > last_month
    if first_year is not None or last_year is not None:
        anchors = [first_year if first_year is not None else last_year - crosses_year]
    else:
        anchors = sorted(set(years or [today.year]))
    options = {}
    for year in anchors:
        end_year = last_year if last_year is not None else year + crosses_year
        try:
            start = date(year, first_month, first_day)
            end = date(
                end_year,
                last_month,
                monthrange(end_year, last_month)[1] if last_day is None else last_day,
            )
        except ValueError:
            continue
        if start <= end:
            key = year if first_year is None and last_year is None else None
            options[key] = (start.isoformat(), end.isoformat())
    return options


DURATION = re.compile(
    r"\bза\s+(?:(\d+|два|три|четыре|пять|шесть|семь)\s+(?:дня|дней)|неделю)(?=\s+с\s+\d)", re.I,
)


def dated_span(text, options):
    """If a duration accompanies two dates, check it against the inclusive interval."""
    duration = DURATION.search(text)
    if not duration:
        return options
    words = {"два": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, None: 7}
    days = words.get(duration[1]) or int(duration[1])
    return {
        year: (start, end) for year, (start, end) in options.items()
        if start and end and (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 == days
    }


def calendar_options(quote, today, years):
    """Resolve a quoted interval in Moscow time. Never accept model-generated ISO bounds."""
    text = " ".join(quote.lower().replace("ё", "е").split()).strip(" .,")
    text = re.sub(r"^(?:(?:за|в|на|по|до|весь|всю|все)\s+)+", "", text)
    text = re.sub(r"\s+(?:включительно|целиком|по московскому времени|мск)$", "", text)
    text = re.sub(r"^последн\w+ квартал (?=\d{4}\b)", "четвертый квартал ", text)
    text = re.sub(r"^(?:(?:\d+|два|три|четыре|пять|шесть|семь) (?:дня|дней)|неделю) (?=с )", "", text)
    relative = re.fullmatch(rf"(?:день|сутки) до ({ISO}|{NUMERIC}|{NAMED})", text)
    if relative:
        options = {}
        for year, (first, _) in period_options(relative[1], today, years).items():
            if first > "1900-01-01":
                previous = (date.fromisoformat(first) - timedelta(days=1)).isoformat()
                options[year] = (previous, previous)
        return options
    options = period_options(quote, today, years) or period_options(text, today, years)
    if options:
        return options
    pair = re.fullmatch(rf"(\d{{1,2}})\s+и\s+(\d{{1,2}})\s+({NAMED_MONTH})", text)
    if pair and int(pair[1]) + 1 == int(pair[2]):
        return period_options(f"{pair[1]}–{pair[2]} {pair[3]}", today, years)
    calendar = re.fullmatch(
        r"(?:(перв\w*|втор\w*|трет\w*|четверт\w*|[1-4](?:-й|й)?|iv|iii|ii|i)\s+"
        r"(квартал\w*|полугоди\w*)\s+)?(\d{4})(?:\s*г(?:од[ау]?|\.)?)?", text,
    )
    if not calendar:
        return {}
    ordinal, unit, year = calendar.groups()
    year = int(year)
    if not 1900 <= year <= 9998:
        return {}
    first, last = 1, 12
    if ordinal:
        size = 3 if unit.startswith("квартал") else 6
        number = next(i for i, pattern in enumerate(
            ("перв|1|i$", "втор|2|ii$", "трет|3|iii$", "четверт|4|iv$"), 1,
        ) if re.match(pattern, ordinal))
        first, last = 1 + (number - 1) * size, number * size
        if last > 12:
            return {}
    return {None: (date(year, first, 1).isoformat(), date(year, last, monthrange(year, last)[1]).isoformat())}
