from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill

from core.utils import build_xlsx_download_response


def excel_response(report):
    """Render the stored result only. Never recalculate or interpret labels as formulas."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Отчет"
    sheet.column_dimensions["A"].width = 47
    sheet.column_dimensions["B"].width = 54

    def append(*values, accent=False):
        sheet.append(list(values))
        row = sheet.max_row
        for cell in sheet[row]:
            if isinstance(cell.value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", cell.value)
                cell.data_type = "s"
            cell.font = Font(name="Calibri", size=11, bold=accent, color="FFFFFF" if accent else "241F35")
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            if accent:
                cell.fill = PatternFill("solid", fgColor="5835B8")
        sheet.row_dimensions[row].height = 20 * (1 + max(len(str(value)) // 40 for value in values))

    append("Отчет", report["title"], accent=True)
    append("Программа", report["program"])
    append("Период", report["period"])
    append("Сформирован", report["generated_at"])
    append("Фильтры", ", ".join(report["filters"]) or "Все")
    append(*report["columns"], accent=True)
    sheet.freeze_panes = "A7"
    for row in report["rows"]:
        append(*row)
    append("Итого", report["total"], accent=True)
    for note in report["notes"]:
        append("Примечание", note)
    stream = BytesIO()
    workbook.save(stream)
    return build_xlsx_download_response(stream.getvalue(), base_name=report["title"])
