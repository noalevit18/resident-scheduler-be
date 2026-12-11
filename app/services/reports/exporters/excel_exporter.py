import io
from typing import Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from app.schemas.report_schemas import ReportLanguage, ReportResult
from app.services.reports.exporters.csv_exporter import header_and_rows
from app.services.reports.labels import PERIOD_LABEL

_SHEET_TITLE_MAX = 31  # Excel's limit


def export_xlsx(title: str, result: ReportResult, language: ReportLanguage, summary: Optional[str]) -> bytes:
    header, rows = header_and_rows(result, language)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "".join(ch for ch in title if ch not in "[]:*?/\\")[:_SHEET_TITLE_MAX] or "Report"
    sheet.sheet_view.rightToLeft = language == ReportLanguage.he

    sheet.append([title])
    sheet["A1"].font = Font(bold=True, size=14)
    sheet.append([f"{PERIOD_LABEL[language]}: {result.date_from.isoformat()} – {result.date_to.isoformat()}"])
    if summary:
        sheet.append([summary])
        sheet.cell(row=sheet.max_row, column=1).alignment = Alignment(wrap_text=True, vertical="top")
    sheet.append([])

    header_row = sheet.max_row + 1
    sheet.append(header)
    for cell in sheet[header_row]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append(row)
    sheet.freeze_panes = sheet.cell(row=header_row + 1, column=1)

    for index, label in enumerate(header, start=1):
        width = max([len(str(label))] + [len(str(row[index - 1])) for row in rows if row[index - 1] is not None])
        sheet.column_dimensions[get_column_letter(index)].width = min(max(width + 2, 10), 40)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
