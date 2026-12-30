"""Recognize a request for an aggregate workbook independently of the calculation."""

import re

from .report_parser import QUOTED

# Do not interpret case names in quotes as commands. The normal safety and
# capability checks still run on the entire remainder, including conjunctions.
FORMAT = re.compile(
    rf"(?P<quoted>{QUOTED})|"
    r"\b(?:(?:в\s+(?:формате\s+)?)?(?:excel|эксел[ьея]|xlsx)(?:[- ]файл(?:ом|е)?)?|"
    r"(?:в\s+)?файл(?:ом|е)?|выгруз(?:и(?:те)?|ить|к[ауи])|"
    r"скача(?:й(?:те)?|ть)|экспортируй(?:те)?)\b", re.I,
)
PREFIX = re.compile(
    r"^(?:(?:а|можно|давай|пожалуйста|теперь|мне|это|этот|тот же|этот же|"
    r"сделай(?:те)?|сформируй(?:те)?|подготовь(?:те)?|пришли(?:те)?|дай(?:те)?|покажи(?:те)?|"
    r"сохрани(?:те)?|эту(?: же)?|этот же|ту же|сводн(?:ый|ую)|предыдущ(?:ий|ую|ие)|"
    r"бы это|последн(?:ий|юю|ие)|эти|те же строки|те же|данные|таблицу|результаты|"
    r"отч[её]т|сводку|результат|для скачивания|срез|скачиваемым|хочу(?: получить)?|цифру)\b[\s,.!?]*)+", re.I,
)
INLINE = re.compile(
    rf"(?P<quoted>{QUOTED})|\b(?:файл|excel)\s+(?:уже\s+)?не\s+нужен\b|\bбез\s+файла\b", re.I,
)
SAME_VALUE = re.compile(r"с\s+(?:этим|тем\s+же)\s+(процентом|количеством|результатом)[!.?]*", re.I)


def split_output(message, previous=None):
    """Return the question and its output mode. An empty question reuses a ready report."""
    explicit = False

    def remove_format(match):
        nonlocal explicit
        if match["quoted"]:
            return match[0]
        explicit = True
        return " "

    message = INLINE.sub(lambda match: match[0] if match["quoted"] else " ", message)
    question = FORMAT.sub(remove_format, message)
    if not explicit:
        return message, False
    question = PREFIX.sub("", question.strip(" \t\r\n,.!?")).strip()
    if question.casefold() == "как":
        return "", True
    same = SAME_VALUE.fullmatch(question)
    if same and previous and (
        same[1].lower() != "процентом" or "share" in previous.get("measures", [])
    ):
        return "", True
    # Do not let an export-only continuation silently discard new conditions.
    return question, True
