"""Names and labels for supported report dimensions."""

import re

from .report_catalog import DIMENSIONS, WITH_TEAM, WITHOUT_TEAM


def key(value):
    return " ".join(value.casefold().replace("ё", "е").split())


def inflected(label, value):
    """Conservative ending match. Callers must require a unique candidate."""
    def stem(text):
        return re.sub(r"(?<=\w{4})(?:а|у|е|ы|я|ю|и|ь)$", "", key(text))

    return stem(label) == stem(value)


# Endonyms, demonyms and irregular case forms. Other names are matched against
# the data by literal spelling, including names with more than one word.
CITY_ALIASES = {
    "Москва": r"москв[ауыое]|москвич(?:[аеиуя]|ами|ей|ом|ам|ах|ка|ки|ек)?|московск(?:их|ие|им|ими)",
    "Московская область": r"московск(?:ая|ой|ую)\s+област[ьи]",
    "Казань": r"казан[ьи]|казанц(?:ы|ев|ам|ами|ах)|казанск(?:их|ие|им|ими)",
    "Санкт-Петербург": r"санкт[-‑ ]петербург[аеу]?|петербург[аеу]?|петербуржц\w*",
    "Нижний Новгород": r"нижн(?:ий|его|ем)\s+новгород[ае]?",
    "Екатеринбург": r"екатеринбург[аеу]?",
    "Новосибирск": r"новосибирск[аеу]?",
    "Владивосток": r"владивосток[аеу]?",
}
CITY_PATTERN = r"\b(?:" + "|".join(CITY_ALIASES.values()) + r")\b"
CITY_GENITIVE = {
    "Москва": "Москвы", "Московская область": "Московской области", "Казань": "Казани",
    "Санкт-Петербург": "Санкт-Петербурга", "Нижний Новгород": "Нижнего Новгорода",
    "Екатеринбург": "Екатеринбурга", "Новосибирск": "Новосибирска", "Владивосток": "Владивостока",
}


def city_name(value):
    normalized = key(value)
    for label, pattern in CITY_ALIASES.items():
        if re.fullmatch(pattern, normalized):
            return label
    return value.strip()


def city_origin(value):
    return f"из {CITY_GENITIVE.get(value, f'города {value}')}"


def condition_label(condition):
    field, operation, value = condition
    if field == "team":
        return WITH_TEAM if value == "with" else WITHOUT_TEAM
    if operation == "present":
        return {"city": "С указанным городом", "original_case": "С известным исходным кейсом"}[field]
    if operation == "missing":
        return DIMENSIONS[field].missing
    names = ", ".join(value) if isinstance(value, list) else value
    prefix = "Кроме" if operation == "not_in" else DIMENSIONS[field].label
    return f"{prefix} — {names}"
