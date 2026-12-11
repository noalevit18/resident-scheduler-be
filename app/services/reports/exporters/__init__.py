from dataclasses import dataclass
from typing import Callable, Optional

from app.schemas.report_schemas import ReportFormat, ReportLanguage, ReportResult
from app.services.reports.exporters.csv_exporter import export_csv
from app.services.reports.exporters.excel_exporter import export_xlsx
from app.services.reports.exporters.pdf_exporter import export_pdf


@dataclass(frozen=True)
class ExportedFile:
    content: bytes
    media_type: str
    extension: str


_EXPORTERS: dict[ReportFormat, tuple[Callable[[str, ReportResult, ReportLanguage, Optional[str]], bytes], str, str]] = {
    ReportFormat.csv: (export_csv, "text/csv; charset=utf-8", "csv"),
    ReportFormat.xlsx: (export_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    ReportFormat.pdf: (export_pdf, "application/pdf", "pdf"),
}


def export_report(
    file_format: ReportFormat, title: str, result: ReportResult, language: ReportLanguage, summary: Optional[str],
) -> ExportedFile:
    exporter, media_type, extension = _EXPORTERS[file_format]
    return ExportedFile(exporter(title, result, language, summary), media_type, extension)
