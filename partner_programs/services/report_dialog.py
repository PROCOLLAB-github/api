"""Choices and validated plans shared by the local and Alice interpreters."""

import re
from copy import deepcopy

from .report_catalog import DIMENSIONS, METRICS, new_plan, validate_plan
from .report_values import city_name, city_origin, condition_label, key


def result(kind, plan=None, pending=None, message="", choices=(), **extra):
    return {
        "kind": kind, "plan": plan, "pending": pending,
        "message": message, "choices": list(choices), **extra,
    }


def unsupported(reason="out_of_scope"):
    messages = {
        "out_of_scope": "Могу посчитать участников, регистрации и сданные работы текущей программы.",
        "invalid_plan": "Не удалось подтвердить все условия запроса. Уточните формулировку или повторите запрос.",
        "unavailable": "Такого поля или способа расчета пока нет. Уточните запрос по доступным показателям.",
        "no_submissions": "В этой программе сдача решений не предусмотрена.",
    }
    return result("unsupported", message=messages[reason], reason=reason)


def pending(slot, plan, prompt, options, *, replacing=None, remaining=()):
    return result(
        "clarify",
        pending={"slot": slot, "plan": plan, "options": options, "replacing": replacing, "remaining": list(remaining)},
        message=prompt, choices=[option[0] for option in options], slot=slot,
    )


def value_clarification(plan, error):
    return pending(error.slot, plan, str(error), [[label, label] for label in error.choices],
                   replacing=error.replacing)


def ask_metric(options, competitive, metrics=()):
    plan = new_plan(None)
    choices = [[item.title, name] for name, item in METRICS.items()
               if (not metrics or name in metrics) and (competitive or not item.competitive_only)]
    remaining = []
    if options and len(options) == 1:
        plan["start"], plan["end"] = next(iter(options.values()))
    elif options:
        remaining.append(year_question(options))
    return pending("metric", plan, "Что посчитать за этот период?" if options else "Что посчитать?",
                   choices, remaining=remaining)


def year_question(options):
    return ["period", "За какой год показать отчет?", [[str(year), list(dates)] for year, dates in options.items()]]


def replace(plan, term, scope=None):
    field = term[0]
    target = scope
    for name in ("filters", "subset"):
        existing = [value for value in plan[name] if value[0] == field]
        if existing and (scope is None or scope == name):
            target = name
            plan[name] = [value for value in plan[name] if value[0] != field]
    plan[target or "subset"].append(term)


def reset(plan, field):
    for scope in ("filters", "subset"):
        plan[scope] = [term for term in plan[scope] if term[0] != field]


def count_only(plan):
    plan["measures"] = ["count"]


def choose(message, pending):
    if not pending:
        return None
    plain = key(message).strip(" .?!«»\"")
    plain = re.sub(r"^(?:(?:только|город|кейс)\s+)+", "", plain)
    plain = plain.strip(" «»\"")
    slot, plan = pending["slot"], deepcopy(pending["plan"])
    if slot == "metric":
        plain = re.sub(r"^(?:(?:меня\s+)?интересу\w*|нужн\w*|посчитай(?:те)?|давай(?:те)?)\s+", "", plain)
        plain = re.sub(r",?\s+пожалуйста$", "", plain)
        for _, name in pending["options"]:
            if re.fullmatch(METRICS[name].aliases, plain):
                return {**plan, "metric": name}
    for label, value in pending["options"]:
        generic = key(label).rstrip(".")
        # A typed answer may name the base with or without the preposition shown on the button.
        compare = re.sub(r"^(?:среди|от)\s+", "", plain)
        if slot == "share_base" and compare != generic:
            compare = re.sub(r"^(?:участник(?:ов|и)|все(?:х)?)\s+", "", compare)
            generic = re.sub(r"^(?:участник(?:ов|и)|все(?:х)?)\s+", "", generic)
            compare, generic = city_name(compare), city_name(generic)
        if key(compare) != key(generic):
            continue
        if slot == "metric":
            plan = {**plan, "metric": value}
        elif slot == "group_by":
            plan["group_by"] = value
        elif slot in ("period", "metric_period"):
            plan["start"], plan["end"] = value
        elif slot == "share_base":
            plan["filters"], plan["subset"] = value
        elif slot == "group_filter":
            if not value:
                reset(plan, plan["group_by"])
        elif slot in DIMENSIONS:
            for scope in ("filters", "subset"):
                for term in plan[scope]:
                    if term[0] == slot:
                        if term[2] == pending["replacing"]:
                            term[2] = value
                        elif isinstance(term[2], list):
                            term[2] = [value if name == pending["replacing"] else name for name in term[2]]
        return plan
    return None


def base_question(plan):
    options = [[METRICS[plan["metric"]].population, [[], plan["subset"]]]]
    for term in plan["subset"] if len(plan["subset"]) > 1 else []:
        field, operation, value = term
        if field == "city" and operation == "eq":
            label = f"Участники {city_origin(value)}"
        elif field == "team" and value == "without":
            label = "Все без команды"
        else:
            label = condition_label(term)
        options.append([label, [[term], [item for item in plan["subset"] if item != term]]])
    return ["share_base", "От какой группы считать долю?", options]


def finish(plan, competitive):
    try:
        validate_plan(plan)
    except (ValueError, TypeError):
        return unsupported("unavailable")
    if METRICS[plan["metric"]].competitive_only and not competitive:
        return unsupported("no_submissions")
    return result("report", plan=plan)


def next_question(plan, questions, competitive):
    if not questions:
        return finish(plan, competitive)
    (slot, prompt, options), *remaining = questions
    return pending(slot, plan, prompt, options, remaining=remaining)


def resolve(plan, previous, options, groups, *, competitive, switched, ambiguous, has_terms):
    metric = plan["metric"]
    if any(group not in (*METRICS[metric].groups, "none") for group in groups):
        return unsupported("unavailable")
    if METRICS[metric].competitive_only and not competitive:
        return unsupported("no_submissions")
    questions = []
    if options is not None:
        if not options:
            return unsupported("unavailable")
        if len(options) > 1:
            questions.append(year_question(options))
        else:
            plan["start"], plan["end"] = next(iter(options.values()))
    if switched and previous.get("start") and options is None:
        when = METRICS[metric].timestamp.lower()
        questions.append([
            "metric_period", f"Применить прежний период? Для этого показателя используется {when}.",
            [["Прежний период", [previous["start"], previous["end"]]], ["За все время", [None, None]]],
        ])
    if len(groups) > 1:
        labels = [[DIMENSIONS[group].group_label if group != "none" else "Без разбивки",
                   None if group == "none" else group] for group in groups]
        questions.append(["group_by", "Выберите одну разбивку для отчета.", labels])
    elif groups:
        plan["group_by"] = None if groups[0] == "none" else groups[0]
        if not has_terms and plan["group_by"] and any(
            term[0] == plan["group_by"] for term in plan["filters"] + plan["subset"]
        ):
            questions.append([
                "group_filter", "Оставить прежний фильтр по этому полю?",
                [["Оставить фильтр", True], ["Показать все значения", False]],
            ])
    if ambiguous:
        questions.append(base_question(plan))
    try:
        validate_plan(plan)
    except (ValueError, TypeError):
        return unsupported("unavailable")
    return next_question(plan, questions, competitive)
