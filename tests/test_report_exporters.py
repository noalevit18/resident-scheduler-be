import io
from datetime import date

from openpyxl import load_workbook

from app.schemas.report_schemas import ReportColumn, ReportFormat, ReportLanguage, ReportResult
from app.services.reports.exporters import export_report

RESULT = ReportResult(
    columns=[ReportColumn(key="resident", kind="dimension"), ReportColumn(key="shifts", kind="metric")],
    rows=[{"resident": "דנה כהן", "shifts": 4}, {"resident": "Yossi", "shifts": 2}],
    date_from=date(2026, 12, 1),
    date_to=date(2026, 12, 31),
)


def test_csv_has_bom_and_translated_headers() -> None:
    exported = export_report(ReportFormat.csv, "תורנויות", RESULT, ReportLanguage.he, None)
    assert exported.content.startswith("﻿".encode("utf-8"))
    text = exported.content.decode("utf-8-sig")
    assert text.splitlines() == ["מתמחה,תורנויות", "דנה כהן,4", "Yossi,2"]
    assert exported.extension == "csv"


def test_xlsx_is_right_to_left_for_hebrew_with_summary() -> None:
    exported = export_report(ReportFormat.xlsx, "Shifts: December", RESULT, ReportLanguage.he, "סיכום קצר")
    sheet = load_workbook(io.BytesIO(exported.content)).active
    assert sheet.sheet_view.rightToLeft is True
    assert sheet.title == "Shifts December"
    values = [[cell for cell in row if cell is not None] for row in sheet.iter_rows(values_only=True)]
    assert values[2] == ["סיכום קצר"]
    assert ["מתמחה", "תורנויות"] in values and ["דנה כהן", 4] in values


def test_pdf_renders_hebrew() -> None:
    exported = export_report(ReportFormat.pdf, "דוח תורנויות", RESULT, ReportLanguage.he, "שורה אחת\nשורה שתיים")
    assert exported.content.startswith(b"%PDF")
    assert exported.media_type == "application/pdf"
    assert len(exported.content) > 1000
