"""Read the same program membership as the organizer dashboard, with explicit MSK dates."""

from collections import Counter
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Count, F, Q
from django.db.models.functions import Trim, TruncDate

from partner_programs.services.analytics import _participant_profiles

from .errors import Clarification, ReportError

MSK = ZoneInfo("Europe/Moscow")
DAY = timedelta(days=1)
NO_CITY = "Город не указан"
WITH, WITHOUT = "С командой", "Без команды"
GROUP_NAMES = {
    "case": "Кейс на момент сдачи",
    "city": "Город",
    "team": "Наличие команды",
    "day": "Дата регистрации",
    "none": "Без разбивки",
}
TITLES = {"submissions": "Сданные решения", "participants": "Участники", "registrations": "Регистрации"}


def bounds(state):
    if not state.get("start") and not state.get("end"):
        return None, None, "За все время (МСК)"
    try:
        first = date.fromisoformat(state["start"])
        last = date.fromisoformat(state["end"])
        if last < first or first.year < 1900 or last.year > 9998:
            raise ValueError
        start = datetime.combine(first, time.min, tzinfo=MSK)
        end = datetime.combine(last + DAY, time.min, tzinfo=MSK)
    except (TypeError, KeyError, ValueError, OverflowError):
        raise ReportError("Укажите обе даты периода по московскому времени.") from None
    label = first.strftime("%d.%m.%Y")
    if last != first:
        label += last.strftime(" – %d.%m.%Y")
    return start, end, label + " (МСК)"


def _key(value):
    return " ".join(value.casefold().split())


def _match(value, options, prompt):
    if value in options:
        return value
    matches = [item for item in options if _key(item) == _key(value)]
    if len(matches) == 1:
        return matches[0]
    prefix = "Город" if "город" in prompt else "Только"
    raise Clarification(prompt, [f"{prefix} «{label}»" for label in (matches or list(options))[:6]])


def _submissions(program, state, start, end, filters, notes):
    from partner_programs.services.report_cases import (
        NO_CASE_AT_SUBMISSION,
        UNKNOWN_ORIGINAL_CASE,
        submission_counts,
    )

    if not program.is_competitive:
        raise Clarification("В этой программе сдача решений не предусмотрена.", ["Сколько участников?"])
    if state.get("city") or state.get("team") or state["group_by"] not in ("case", "none"):
        raise ReportError("Для сданных решений доступны период и кейс на момент сдачи.")
    counts, undated = submission_counts(program, start, end)
    if undated and start:
        notes.append(f"Без даты сдачи, не включены в период — {undated}.")
    unknown = counts.get(UNKNOWN_ORIGINAL_CASE, 0)
    if state.get("case"):
        name = _match(state["case"], counts, "Уточните название кейса в этой программе.")
        filters.append(f"Кейс на момент сдачи — {name}")
        counts = {name: counts[name]}
        if name != UNKNOWN_ORIGINAL_CASE and unknown:
            if not counts[name]:
                notes.append("Подтвержденных сдач по этому кейсу нет.")
            notes.append(
                f"Еще у {unknown} работ за этот период исходный кейс неизвестен. Они не включены в итог."
            )
    elif state["group_by"] == "case" and not set(counts) - {UNKNOWN_ORIGINAL_CASE, NO_CASE_AT_SUBMISSION}:
        notes.append("Именованных кейсов не найдено. Можно запросить общий итог.")
    return counts


def _people(program, state, start, end, filters, notes):
    group = state["group_by"]
    registrations = state["report"] == "registrations"
    if group not in ("none", "day", "team", "city") or state.get("case"):
        raise ReportError("Для участников доступны период, город и наличие команды.")
    if registrations and (state.get("city") or state.get("team") or group not in ("none", "day")):
        raise ReportError("Для регистраций доступна разбивка по дням.")
    profiles = _participant_profiles(program.pk).order_by()
    if start:
        profiles = profiles.filter(datetime_created__gte=start, datetime_created__lt=end)
    if registrations:
        count = Count("pk")
        notes.append("Учтены сохранившиеся регистрации, включая записи без аккаунта.")
    else:
        profiles = profiles.filter(user_id__isnull=False)
        count = Count("user_id", distinct=True)
        notes.append(
            "Учтены уникальные участники с сохранившейся регистрацией. Город и команда — на момент расчета."
        )
    in_team = Q(is_project_leader=True) | Q(is_project_collaborator=True)
    if state.get("team"):
        if state["team"] not in ("with", "without"):
            raise ReportError("Уточните наличие команды.")
        has_team = state["team"] == "with"
        filters.append(WITH if has_team else WITHOUT)
        profiles = profiles.filter(in_team if has_team else ~in_team)
    profiles = profiles.annotate(city_label=Trim("user__city"))
    if state.get("city"):
        # Python casefold also works with Cyrillic on SQLite.
        cities = _participant_profiles(program.pk).filter(user_id__isnull=False).order_by()
        values = cities.values_list(Trim("user__city"), flat=True).distinct()
        available = sorted({city or NO_CITY for city in values})
        name = _match(state["city"], available, "Уточните город участника этой программы.")
        filters.append(f"Город — {name}")
        if name == NO_CITY:
            profiles = profiles.filter(Q(city_label__isnull=True) | Q(city_label="") | Q(city_label=name))
        else:
            profiles = profiles.filter(city_label=name)
    if group == "none":
        return {"Итого": profiles.aggregate(n=count)["n"]}
    if group == "team":
        totals = profiles.aggregate(
            yes=Count("user_id", distinct=True, filter=in_team),
            no=Count("user_id", distinct=True, filter=~in_team),
        )
        return {WITH: totals["yes"], WITHOUT: totals["no"]}
    if group == "city":
        counts = Counter()
        for row in profiles.values(label=F("city_label")).annotate(n=count):
            counts[row["label"] or NO_CITY] += row["n"]
        return dict(sorted(counts.items(), key=lambda item: (item[0] == NO_CITY, -item[1], item[0])))
    events = {
        row["day"]: row["n"]
        for row in profiles.values(day=TruncDate("datetime_created", tzinfo=MSK)).annotate(n=count)
    }
    if start:
        first, last = start.date(), end.date() - DAY
    elif events:
        first, last = min(events), max(events)
        notes.append("Показаны дни от первой до последней подходящей регистрации.")
    else:
        return {}
    if (last - first).days > 3660:
        raise Clarification("Для разбивки по дням укажите период до десяти лет.")
    return {
        day.strftime("%d.%m.%Y"): events.get(day, 0)
        for day in (first + DAY * i for i in range((last - first).days + 1))
    }


def calculate(program, state, now, result_id):
    start, end, period = bounds(state)
    metric, group = state.get("report"), state.get("group_by")
    if metric not in TITLES or group not in GROUP_NAMES:
        raise ReportError("Уточните вид отчета и разбивку.")
    title = TITLES[metric]
    filters = []
    notes = []
    compute = _submissions if metric == "submissions" else _people
    counts = compute(program, state, start, end, filters, notes)
    total = sum(counts.values())
    if not total:
        notes.append("По выбранным условиям нет данных.")
    if group == "none":
        columns, rows = ["Показатель", "Количество"], [[title, total]]
    else:
        columns = [GROUP_NAMES[group], title]
        rows = [list(pair) for pair in counts.items()]
    return {
        "id": str(result_id),
        "program": program.name,
        "title": title,
        "period": period,
        "generated_at": now.astimezone(MSK).strftime("%d.%m.%Y, %H:%M:%S МСК"),
        "filters": filters,
        "columns": columns,
        "rows": rows,
        "total": total,
        "notes": notes,
    }
