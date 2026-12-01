"""Stream registration workbooks with the same answer labels as their readers."""

from datetime import datetime
from io import BytesIO
from zoneinfo import ZoneInfo

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.utils import sanitize_excel_value
from partner_programs.services.program_registrations import (
    registration_answer_rows,
    registration_participant_name,
    registration_question_labels,
)


MOSCOW = ZoneInfo("Europe/Moscow")
CABINET_HEADERS = (
    "№", "Участник", "Почта", "Регион", "Дата регистрации (МСК)", "Последняя активность (МСК)",
)
ADMIN_HEADERS = ("Имя", "Фамилия", "Отчество", "Почта", "Дата рождения")
ANSWER_HEADERS = ("Участник", "Почта", "Поле анкеты", "Ответ")
BOLD = Font(bold=True)
WRAPPED = Alignment(wrap_text=True)
CABINET_HEADER_FILL = PatternFill("solid", fgColor="EEE8FB")


def _append_row(sheet, values, *, header=False, fill=None):
    cells = []
    for value in values:
        if isinstance(value, datetime):
            if timezone.is_aware(value):
                value = value.astimezone(MOSCOW).replace(tzinfo=None)
            cell = WriteOnlyCell(sheet, value)
            cell.number_format = "dd.mm.yyyy hh:mm"
        else:
            clean_value = sanitize_excel_value(value)
            cell = WriteOnlyCell(sheet, clean_value)
            if isinstance(clean_value, str):
                cell.data_type = "s"
                if "\n" in clean_value:
                    cell.alignment = WRAPPED
        if header:
            cell.font = BOLD
        if fill is not None:
            cell.fill = fill
        cells.append(cell)
    sheet.append(cells)


def _legacy_admin_values(registration, labels, answers):
    user = registration.user
    identity = (
        (user.first_name, user.last_name, user.patronymic, user.email, str(user.birthday))
        if user else ("",) * len(ADMIN_HEADERS)
    )
    raw_answers = registration.partner_program_data
    if not isinstance(raw_answers, dict):
        return (*identity, *("",) * len(labels))
    return (
        *identity,
        *(answers.get(key, "") if raw_answers.get(key) not in (None, "", []) else "" for key in labels),
    )


def _workbook(registrations, *, legacy_program=None, include_answers=True):
    workbook = Workbook(write_only=True)
    legacy_admin = legacy_program is not None
    participants = workbook.create_sheet("Tablib Dataset" if legacy_admin else "Участники")
    participants.freeze_panes = "A2" if legacy_admin else "C2"
    labels = registration_question_labels(legacy_program.data_schema) if legacy_admin else None
    if legacy_admin:
        _append_row(participants, (*ADMIN_HEADERS, *labels.values()), header=True)
    else:
        for index, width in enumerate((6, 32, 38, 28, 24, 28), 1):
            participants.column_dimensions[get_column_letter(index)].width = width
        _append_row(participants, CABINET_HEADERS, header=True, fill=CABINET_HEADER_FILL)

    answers_sheet = workbook.create_sheet("Анкеты") if include_answers else None
    if answers_sheet is not None:
        _append_row(answers_sheet, ANSWER_HEADERS)

    number = 0
    for number, registration in enumerate(registrations.iterator(chunk_size=500), 1):
        user = registration.user
        name = registration_participant_name(registration)
        email = user.email if user else ""
        if labels is None:
            labels = registration_question_labels(registration.partner_program.data_schema)
        rows = registration_answer_rows(registration, labels=labels)
        if legacy_admin:
            answers = {row["key"]: row["text"] for row in rows}
            values = _legacy_admin_values(registration, labels, answers)
        else:
            region = ((user.city or "").strip() or (user.region or "").strip()) if user else ""
            values = (
                number, name, email or "—", region or "—", registration.datetime_created,
                (user.last_activity if user else None) or "—",
            )
        _append_row(participants, values)
        if answers_sheet is not None:
            for row in rows:
                _append_row(
                    answers_sheet, (name, email, row["label"] or row["key"] or "Ответ анкеты", row["text"])
                )
    if not legacy_admin:
        participants.auto_filter.ref = f"A1:F{number + 1}"
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def export_participant_workbook(registrations):
    return _workbook(registrations)


def export_admin_participant_workbook(program, registrations, *, include_answers=True):
    return _workbook(registrations, legacy_program=program, include_answers=include_answers)
