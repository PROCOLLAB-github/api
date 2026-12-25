"""Definitions shared by parsing, validation and execution of organizer reports."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    title: str
    aliases: str
    population: str
    unit: str
    timestamp: str
    fields: tuple[str, ...]
    groups: tuple[str, ...]
    note: str
    competitive_only: bool = False
    measures: tuple[str, ...] = ("count", "share")


METRICS = {
    "participants": Metric(
        "Участники", r"участник\w*|люд(?:ей|и)|человек[а-я]*|зарегистрировавши\w*",
        "Все участники", "уникальный аккаунт с регистрацией", "Дата регистрации",
        ("city", "team"), ("city", "team", "day"),
        "Учтены уникальные участники с сохранившейся регистрацией. Город и команда — на момент расчета.",
    ),
    "registrations": Metric(
        "Регистрации", r"регистраци\w*|запис\w*\s+(?:о\s+)?регистраци\w*",
        "Все регистрации", "сохранившаяся запись регистрации", "Дата регистрации",
        (), ("day",),
        "Учтены сохранившиеся регистрации, включая записи без аккаунта.",
    ),
    "submissions": Metric(
        "Сданные решения", r"решени[еяйю]\w*|сдач\w*|сда(?:ли|но|нные|нных)|работ[а-я]*",
        "Все сданные работы", "одна сданная работа", "Дата сдачи",
        ("original_case",), ("original_case",), "", competitive_only=True,
    ),
}


@dataclass(frozen=True)
class Dimension:
    label: str
    group_label: str
    operations: tuple[str, ...] = ()
    missing: str = ""


DIMENSIONS = {
    "city": Dimension("Город", "По городам", ("eq", "in", "not_in", "present", "missing"), "Город не указан"),
    "team": Dimension("Наличие команды", "По наличию команды", ("eq",)),
    "day": Dimension("Дата регистрации", "По дням"),
    "original_case": Dimension(
        "Кейс на момент сдачи", "По кейсам", ("eq", "in", "not_in", "present", "missing"),
        "Без кейса при сдаче",
    ),
}
WITH_TEAM = "С командой"
WITHOUT_TEAM = "Без команды"
UNKNOWN_ORIGINAL_CASE = "Исходный кейс неизвестен"
MAX_CONDITIONS = 6
MAX_VALUES = 8
MAX_ROWS = 3661
MAX_RECORDS = 100_000


def new_plan(metric):
    return {
        "v": 2, "metric": metric, "start": None, "end": None, "filters": [], "subset": [],
        "group_by": None, "measures": ["count"], "share_base": "filtered_population",
    }


def validate_plan(plan):
    if not isinstance(plan, dict) or set(plan) != set(new_plan(None)) or plan["v"] != 2:
        raise ValueError
    metric = METRICS.get(plan["metric"])
    if metric is None or plan["group_by"] not in (None, *metric.groups):
        raise ValueError
    if plan["measures"] not in (["count"], ["count", "share"]) or any(
        measure not in metric.measures for measure in plan["measures"]
    ) or plan["share_base"] != "filtered_population":
        raise ValueError
    for scope in ("filters", "subset"):
        conditions = plan[scope]
        if not isinstance(conditions, list) or len(conditions) > MAX_CONDITIONS:
            raise ValueError
        seen = set()
        for condition in conditions:
            if not isinstance(condition, list) or len(condition) != 3:
                raise ValueError
            field, operation, value = condition
            if not isinstance(field, str) or field not in metric.fields or field in seen:
                raise ValueError
            seen.add(field)
            if operation not in DIMENSIONS[field].operations:
                raise ValueError
            values = value if operation in ("in", "not_in") else [value]
            if operation in ("present", "missing"):
                if value is not None:
                    raise ValueError
                continue
            if not isinstance(values, list) or not 1 <= len(values) <= MAX_VALUES or any(
                not isinstance(item, str) or not 1 <= len(item) <= 120 or not item.isprintable()
                for item in values
            ):
                raise ValueError
            if field == "team" and value not in ("with", "without"):
                raise ValueError
