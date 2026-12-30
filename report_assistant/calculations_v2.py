"""Evaluate one validated plan against a single aggregate input snapshot."""

from calendar import monthrange
from collections import Counter
from copy import deepcopy
from difflib import get_close_matches

from partner_programs.models import PartnerProgramUserProfile
from partner_programs.services.analytics import _participant_profiles
from partner_programs.services.report_cases import UNKNOWN_ORIGINAL_CASE, submission_counts
from partner_programs.services.report_catalog import (
    DIMENSIONS,
    MAX_RECORDS,
    MAX_ROWS,
    METRICS,
    WITH_TEAM,
    WITHOUT_TEAM,
    validate_plan,
)
from partner_programs.services.report_language import MONTHS
from partner_programs.services.report_values import (
    CITY_ALIASES, city_name, city_origin, condition_label, inflected, key,
)

from .calculations import DAY, MSK, bounds
from .errors import Clarification
from .presentation import describe


def _registrations(program, start, end, plan, warnings):
    rows = PartnerProgramUserProfile.objects.filter(partner_program=program).order_by()
    if start:
        rows = rows.filter(datetime_created__gte=start, datetime_created__lt=end)
    if plan["group_by"] is None:
        return [({}, rows.count())]
    return _dated_records(rows.values_list("datetime_created"), "day")


def _dated_records(rows, field):
    counts = Counter()
    for (created,) in rows[:MAX_RECORDS + 1].iterator(chunk_size=1000):
        counts[created.astimezone(MSK).date()] += 1
    if counts.total() > MAX_RECORDS:
        raise Clarification("Сузьте период, чтобы получить отчет по дням.")
    return [({field: value}, count) for value, count in counts.items()]


def _participants(program, start, end, plan, warnings):
    rows = _participant_profiles(program.pk).filter(user_id__isnull=False)
    if start:
        rows = rows.filter(datetime_created__gte=start, datetime_created__lt=end)
    fields = {condition[0] for name in ("filters", "subset") for condition in plan[name]}
    if plan["group_by"]:
        fields.add(plan["group_by"])
    if not fields:
        return [({}, rows.order_by().values("user_id").distinct().count())]
    columns = {
        "city": ("user__city",), "team": ("is_project_leader", "is_project_collaborator"),
        "day": ("datetime_created",),
    }
    dimensions = sorted(fields)
    payload = rows.order_by("user_id", "datetime_created", "pk").values_list(
        "user_id", *(column for name in dimensions for column in columns[name])
    )
    normalize = {
        "city": lambda city: city_name(city) if city and city.strip() else None,
        "team": lambda leader, member: "with" if leader or member else "without",
        "day": lambda created: created.astimezone(MSK).date(),
    }
    counts = Counter()
    previous_user = None
    for index, (user_id, *values) in enumerate(payload[:MAX_RECORDS + 1].iterator(chunk_size=1000)):
        if index == MAX_RECORDS:
            raise Clarification("Сузьте период, чтобы получить отчет с выбранными условиями.")
        if user_id == previous_user:
            continue
        previous_user = user_id
        items = iter(values)
        counts[tuple(normalize[field](*(next(items) for _ in columns[field])) for field in dimensions)] += 1
    return [(dict(zip(dimensions, values)), count) for values, count in counts.items()]


def _submissions(program, start, end, plan, warnings):
    counts, undated = submission_counts(program, start, end)
    if undated:
        warnings.append(f"Без даты сдачи, не включены в период — {undated}.")
    return [({"original_case": case}, count) for case, count in counts.items()]


READERS = {"participants": _participants, "registrations": _registrations, "submissions": _submissions}


def _present(field, value):
    return value not in (None, DIMENSIONS[field].missing, UNKNOWN_ORIGINAL_CASE)


def _values(condition):
    value = condition[2]
    return value if isinstance(value, list) else [value]


def _matches(dimensions, condition):
    field, operation, value = condition
    candidate = dimensions[field]
    if operation in ("present", "missing"):
        if operation == "missing":
            return candidate in (None, DIMENSIONS[field].missing)
        return _present(field, candidate)
    found = candidate is not None and key(candidate) in {key(name) for name in _values(condition)}
    return not found if operation == "not_in" else found


def _resolve(records, plan, program):
    """Resolve literal/grammatical variants; suggested spellings require a choice."""
    plan = deepcopy(plan)
    historical = None
    for scope in ("filters", "subset"):
        for condition in plan[scope]:
            field, operation, value = condition
            if field not in ("city", "original_case") or operation in ("present", "missing"):
                continue
            known = {dims[field] for dims, _ in records if dims[field] is not None}
            catalog = known | (set(CITY_ALIASES) if field == "city" else {UNKNOWN_ORIGINAL_CASE})
            by_key = {}
            for label in sorted(catalog):
                by_key.setdefault(key(label), []).append(label)
            resolved = []
            for name in _values(condition):
                direct = by_key.get(key(name), [])
                if len(direct) == 1:
                    resolved.extend(direct)
                    continue
                if not direct:
                    variants = [label for label in catalog if inflected(label, name)]
                    if not variants and field == "original_case" and plan["start"]:
                        # A case can be known in this program but have no submissions in the
                        # selected interval. Never use out-of-period counts or suggestions.
                        if historical is None:
                            historical = set(submission_counts(program)[0])
                        exact = [label for label in historical if key(label) == key(name)]
                        candidates = exact or [label for label in historical if inflected(label, name)]
                        if len(candidates) == 1:
                            variants = candidates
                    if len(variants) == 1:
                        resolved.extend(variants)
                        continue
                    direct = sorted(variants)
                options = direct
                if not options:
                    similar = get_close_matches(key(name), by_key.keys(), n=4, cutoff=0.63)
                    options = [label for item in similar for label in by_key[item]]
                prompt = (
                    "Уточните город участника этой программы."
                    if field == "city" else "Уточните название кейса в этой программе."
                )
                choices = options or sorted(known)[:6]
                raise Clarification(prompt, choices, slot=field, replacing=name)
            condition[2] = resolved if isinstance(value, list) else resolved[0]
    return plan


def _group_counts(records, group, start, end):
    if group == "team":
        counts = Counter({"with": 0, "without": 0})
    else:
        counts = Counter()
    for dimensions, count in records:
        counts[dimensions[group]] += count
        if len(counts) > MAX_ROWS:
            raise Clarification("Сузьте период, чтобы уменьшить число строк в отчете.")
    if group == "day" and (start or counts):
        first = start.date() if start else min(counts)
        last = end.date() - DAY if end else max(counts)
        length = (last - first).days + 1
        if length > MAX_ROWS:
            raise Clarification("Для разбивки по дням укажите период до десяти лет.")
        return [(day.strftime("%d.%m.%Y"), counts[day]) for day in (first + DAY * i for i in range(length))]
    if group == "team":
        return [(WITH_TEAM, counts["with"]), (WITHOUT_TEAM, counts["without"])]
    if group == "city":
        order = sorted(counts, key=lambda city: (city is None, -counts[city], city or ""))
        return [(city or DIMENSIONS[group].missing, counts[city]) for city in order]
    return list(counts.items())


def _base_label(metric, conditions, start, end, period, base_total):
    if not base_total:
        empty = {
            "participants": "Нет участников", "registrations": "Нет регистраций", "submissions": "Нет сдач",
        }[metric]
        return f"{empty} за период" if start else f"{empty} в основании доли"
    labels = []
    for field, operation, value in conditions:
        if field == "city" and operation == "eq":
            labels.append(f"Участники {city_origin(value)}")
        elif field == "city" and operation == "present":
            labels.append("Участники с указанным городом")
        else:
            labels.append(condition_label([field, operation, value]))
    if not labels:
        labels.append(METRICS[metric].population)
    if start:
        last = end.date() - DAY
        is_month = last.month == start.month and last.year == start.year and (
            start.day == 1 and last.day == monthrange(last.year, last.month)[1]
        )
        when = f"в {MONTHS[start.month - 1][2]} {start.year} года" if is_month else period
        date_kind = "сдача" if metric == "submissions" else "регистрация"
        labels.append(f"{date_kind} {when}")
    return ", ".join(labels)


def percent(count, base):
    if not base:
        return None
    # Round half up to one decimal using integer arithmetic.
    return ((2000 * count + base) // (2 * base)) / 10


def percent_text(count, base):
    value = percent(count, base)
    return "—" if value is None else f"{value:g}".replace(".", ",") + " %"


def _summary(title, total, base, subset, group):
    if base == 0:
        return "В основании доли нет записей. Доля не определена."
    if group and not subset:
        return f"{title} — {total}"
    label = ", ".join(map(condition_label, subset)) or title
    if len(subset) == 1 and subset[0][0] in ("city", "original_case") and subset[0][1] == "eq":
        label = subset[0][2]
    return f"{label} — {total} из {base} ({percent_text(total, base)})"


def calculate_v2(program, plan, now, result_id, *, as_file=False):
    validate_plan(plan)
    metric, group = plan["metric"], plan["group_by"]
    definition = METRICS[metric]
    start, end, period = bounds(plan)
    notes = [definition.note] if definition.note else []
    warnings = []
    records = READERS[metric](program, start, end, plan, warnings)
    # Persist the verified spelling in the signed dialog state for later edits.
    plan.update(_resolve(records, plan, program))
    base = [(dims, n) for dims, n in records if all(_matches(dims, term) for term in plan["filters"])]
    selected = [(dims, n) for dims, n in base if all(_matches(dims, term) for term in plan["subset"])]
    total = sum(n for _, n in selected)
    base_total = sum(n for _, n in base)
    share_requested = "share" in plan["measures"]
    if metric == "submissions" and (plan["subset"] or plan["filters"]):
        unknown = sum(n for dims, n in base if dims["original_case"] == UNKNOWN_ORIGINAL_CASE)
        if not share_requested and plan["filters"]:
            unknown = sum(n for dims, n in records if dims["original_case"] == UNKNOWN_ORIGINAL_CASE)
        if unknown:
            ending = " в основании доли" if share_requested else " за выбранный период"
            warnings.append(f"У {unknown} работ{ending} исходный кейс неизвестен.")
    if share_requested and metric == "participants" and any(term[0] == "city" for term in plan["subset"]):
        without_city = sum(n for dims, n in base if dims["city"] is None)
        if without_city:
            warnings.append(f"Без города — {without_city}. Они входят в общее число участников.")
    if not total:
        notes.append("По выбранным условиям нет данных.")
    if share_requested and not base_total:
        warnings.append("В основании доли нет записей. Доля не определена.")
    filters = [condition_label(term) for term in plan["filters"] + plan["subset"]]
    columns = [DIMENSIONS[group].label if group else "Показатель", "Количество"]
    pairs = _group_counts(selected, group, start, end) if group else [(definition.title, total)]
    rows = [list(pair) for pair in pairs]
    report = {
        "id": str(result_id), "program": program.name, "title": definition.title,
        "period": period, "generated_at": now.astimezone(MSK).strftime("%d.%m.%Y, %H:%M:%S МСК"),
        "filters": filters, "columns": columns, "rows": rows, "total": total,
        "notes": notes + warnings, "warnings": warnings,
        "share_requested": share_requested, "share": None, "base_total": None, "base_label": None,
        "summary": f"{definition.title} — {total}",
    }
    if share_requested:
        columns.append("Доля")
        for row in rows:
            row.append(percent_text(row[1], base_total))
        report.update(
            base_total=base_total,
            base_label=_base_label(metric, plan["filters"], start, end, period, base_total),
            share=percent(total, base_total),
            summary=_summary(definition.title, total, base_total, plan["subset"], group),
        )
    report.update(describe(report, plan, as_file=as_file))
    return report
