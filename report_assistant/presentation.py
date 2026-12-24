"""Present only calculated values and resolved labels, without another model call."""

from partner_programs.services.report_catalog import DIMENSIONS
from partner_programs.services.report_values import CITY_GENITIVE, city_origin, condition_label

UNITS = {
    "participants": ("участник", "участника", "участников"),
    "submissions": ("решение", "решения", "решений"),
    "registrations": ("регистрация", "регистрации", "регистраций"),
}


def _unit(metric, value, *, denominator=False):
    one, few, many = UNITS[metric]
    if 11 <= value % 100 <= 14:
        return many
    if value % 10 == 1:
        return few if denominator else one
    if not denominator and value % 10 in (2, 3, 4):
        return few
    return many


def _label(term):
    field, operation, value = term
    if operation == "eq" and field in ("city", "original_case"):
        return value
    return condition_label(term)


def _file_name(title, group, conditions):
    # Keep arbitrary profile values and names of cases out of download headers.
    if group:
        title += " " + DIMENSIONS[group].group_label.lower()
    elif len(conditions) == 1:
        field, operation, value = conditions[0]
        if field == "city" and operation == "eq" and value in CITY_GENITIVE:
            title += " " + city_origin(value)
        elif field == "team":
            title += " " + condition_label(conditions[0]).lower()
    return title + ".xlsx"


def describe(report, plan, *, as_file):
    metric, group = plan["metric"], plan["group_by"]
    total, base = report["total"], report["base_total"]
    conditions = plan["filters"] + plan["subset"]
    selected = plan["subset"] if report["share_requested"] else conditions
    label = ", ".join(map(_label, selected)) or report["title"]
    count = f"{total} {_unit(metric, total)}"
    if base:
        count = f"{total} из {base} {_unit(metric, base, denominator=True)}"
    if group:
        mode = "table"
        answer = f"В отчете {DIMENSIONS[group].group_label.lower()} — {total} {_unit(metric, total)}."
    elif base == 0:
        mode = "share"
        answer = f"{label} — {count}."
    else:
        mode = "share" if base is not None else "count"
        prefix = "Всего"
        if selected:
            prefix = label
            if len(selected) == 1 and selected[0][:2] == ["city", "eq"]:
                prefix = "Из " + city_origin(selected[0][2]).removeprefix("из ")
        percentage = f' ({report["rows"][0][-1]})' if base else ""
        answer = f"{prefix} — {count}{percentage}."
    return {
        "presentation": "file" if as_file else mode,
        "answer_text": answer,
        "share_label": label,
        "count_label": count,
        "file_name": _file_name(report["title"], group, conditions),
    }
