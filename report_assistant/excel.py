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
    share_requested = report.get("share_requested")
    base = report.get("base_total")
    if share_requested:
        sheet.column_dimensions["C"].width = 18
        append("Основание доли", report["base_label"], base)
    append(*report["columns"], accent=True)
    sheet.freeze_panes = f"A{sheet.max_row + 1}"
    for row in report["rows"]:
        if share_requested:
            append(*row[:-1], row[-2] / base if base else None)
            sheet.cell(sheet.max_row, len(row)).number_format = "0.0%"
        else:
            append(*row)
    if share_requested:
        append("Итого", report["total"], report["total"] / base if base else None, accent=True)
        sheet.cell(sheet.max_row, len(report["columns"])).number_format = "0.0%"
    else:
        append("Итого", report["total"], accent=True)
    for note in report["notes"]:
        append("Примечание", note)
    stream = BytesIO()
    workbook.save(stream)
    name = report.get("file_name", report["title"]).removesuffix(".xlsx")
    return build_xlsx_download_response(stream.getvalue(), base_name=name)
