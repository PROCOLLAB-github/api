from io import BytesIO

from django.utils.cache import add_never_cache_headers
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from core.utils import build_xlsx_download_response, sanitize_excel_value
from project_rates.workspace import expert_roster

ROSTER_STATUSES = {
    "joined": "Доступ предоставлен",
    "pending": "Ожидает принятия",
    "expired": "Приглашение истекло",
    "revoked": "Приглашение отозвано",
}
DELIVERY_STATUSES = {
    "queued": "Письмо в очереди",
    "sent": "Письмо отправлено · ждем принятия",
    "failed": "Не удалось отправить письмо",
}
COLUMNS = (
    "№",
    "Эксперт",
    "Почта",
    "Кейсы",
    "Статус",
    "Отправка приглашения",
    "Назначено",
    "Оценено",
    "Осталось",
)


def filter_experts(rows, *, q="", status="all"):
    query = q.strip().lower()
    return (
        row
        for row in rows
        if (status == "all" or row["status"] == status)
        and query in f'{row["name"] or ""} {row["email"]}'.lower()
    )


def roster_excel_response(program, filters):
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Эксперты")
    for index, width in enumerate((6, 32, 36, 42, 28, 45, 14, 14, 14), start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    header = [WriteOnlyCell(sheet, value=name) for name in COLUMNS]
    for cell in header:
        cell.font = Font(bold=True)
    sheet.append(header)
    for index, row in enumerate(
        filter_experts(expert_roster(program), **filters), start=1
    ):
        cases = (
            "Все кейсы"
            if row["all_cases"]
            else ", ".join(
                "Без кейса" if name is None else name for name in row["case_names"]
            )
            or "—"
        )
        status = (
            "Доступ организатора"
            if row.get("is_organizer")
            else ROSTER_STATUSES[row["status"]]
        )
        delivery = (
            DELIVERY_STATUSES.get(
                row.get("delivery_status"), "Статус отправки неизвестен"
            )
            if row["status"] == "pending"
            else ""
        )
        values = (
            index,
            row["name"],
            row["email"],
            cases,
            status,
            delivery,
            row["assigned"],
            row["completed"],
            row["remaining"],
        )
        cells = []
        for value in values:
            if value is None:
                cells.append(None)
                continue
            cell = WriteOnlyCell(sheet, value=sanitize_excel_value(value))
            if isinstance(value, str):
                cell.data_type = "s"
            cells.append(cell)
        sheet.append(cells)
    with BytesIO() as buffer:
        book.save(buffer)
        response = build_xlsx_download_response(
            buffer.getvalue(), base_name=f"program-{program.pk}-experts"
        )
    add_never_cache_headers(response)
    return response
