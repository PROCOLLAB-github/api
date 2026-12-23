"""Recognize report dates in Russian and resolve missing years from program data."""

import re
from calendar import monthrange
from datetime import date, timedelta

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
NAMED = rf"\d{{1,2}}\s+{MONTH_WORD}(?:\s+{YEAR})?"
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
    return int(day), MONTH_NUMBER[month], int(year[0][:4]) if year else None


def period_options(period, today, years):
    """Return inclusive bounds keyed by year, with key None for an unambiguous date."""
    if period is None or re.fullmatch(ALL_TIME, period.lower()):
        return {None: (None, None)}
    period = re.sub(r"^(?:за|в|на)\s+", "", period.lower().strip())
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
