import csv
import io
from typing import Optional

from app.schemas.report_schemas import ReportLanguage, ReportResult
from app.services.reports.labels import COLUMN_LABELS


def header_and_rows(result: ReportResult, language: ReportLanguage) -> tuple[list[str], list[list[object]]]:
    labels = COLUMN_LABELS[language]
    header = [labels.get(column.key, column.key) for column in result.columns]
    rows = [[row.get(column.key) for column in result.columns] for row in result.rows]
    return header, rows


def export_csv(title: str, result: ReportResult, language: ReportLanguage, summary: Optional[str]) -> bytes:
    """UTF-8 with a BOM, so Excel opens Hebrew text correctly."""
    header, rows = header_and_rows(result, language)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows(rows)
    return ("﻿" + buffer.getvalue()).encode("utf-8")
