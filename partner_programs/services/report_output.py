"""Recognize a request for an aggregate workbook independently of the calculation."""

import re

from .report_parser import QUOTED

# Do not interpret case names in quotes as commands. The normal safety and
# capability checks still run on the entire remainder, including conjunctions.
FORMAT = re.compile(
    rf"(?P<quoted>{QUOTED})|"
    r"\b(?:(?:в\s+(?:формате\s+)?)?(?:excel|эксел[ьея]|xlsx)(?:[- ]файл)?|"
    r"(?:в\s+)?файл(?:ом|е)?|выгруз(?:и(?:те)?|ить|к[ауи])|"
    r"скача(?:й(?:те)?|ть)|экспортируй(?:те)?)\b", re.I,
)
PREFIX = re.compile(
    r"^(?:(?:а|можно|давай|пожалуйста|теперь|мне|это|этот|тот же|этот же|"
    r"сделай(?:те)?|сформируй(?:те)?|подготовь(?:те)?|пришли(?:те)?|дай(?:те)?|покажи(?:те)?|"
    r"отч[её]т|сводку|результат|для скачивания)\b[\s,.!?]*)+", re.I,
)


def split_output(message):
    """Return the question and its output mode. An empty question reuses a ready report."""
    explicit = False

    def remove_format(match):
        nonlocal explicit
        if match["quoted"]:
            return match[0]
        explicit = True
        return " "

    question = FORMAT.sub(remove_format, message)
    if not explicit:
        return message, False
    question = PREFIX.sub("", question.strip(" \t\r\n,.!?")).strip()
    # Do not let an export-only continuation silently discard new conditions.
    return question, True
