"""Выгрузка таблиц в Excel (.xlsx): результаты теста и экзаменационная ведомость."""
import io
import re

from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
THIN = Side(style="thin", color="999999")
FORMULA_START = ("=", "+", "-", "@")


def safe(value):
    """Защита от формул в ячейках: текст, начинающийся с «=», Excel не выполнит."""
    if isinstance(value, str) and value.startswith(FORMULA_START):
        return "'" + value
    return value


def workbook_response(filename: str, title: str, facts: list[tuple[str, str]], headers: list[str],
                      rows: list[list], signatures: list[str] = ()) -> HttpResponse:
    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\[\]:*?/\\]", " ", title)[:31] or "Адал"
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=14)
    for label, value in facts:
        ws.append([label, safe(value)])
        ws.cell(row=ws.max_row, column=1).font = Font(color="555555")
    ws.append([])
    head_row = ws.max_row + 1
    ws.append(headers)
    for cell in ws[head_row]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0F6B58")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
    for row in rows:
        ws.append([safe(v) for v in row])
        for cell in ws[ws.max_row]:
            cell.border = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
    for i, header in enumerate(headers, start=1):
        width = max([len(str(header))] + [len(str(r[i - 1])) for r in rows if i - 1 < len(r) and r[i - 1] is not None])
        ws.column_dimensions[get_column_letter(i)].width = min(max(8, width + 2), 45)
    ws.freeze_panes = ws.cell(row=head_row + 1, column=1)
    if signatures:
        ws.append([])
        for line in signatures:
            ws.append([line])
    ws.print_options.gridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    buf = io.BytesIO()
    wb.save(buf)
    response = HttpResponse(buf.getvalue(), content_type=XLSX)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
