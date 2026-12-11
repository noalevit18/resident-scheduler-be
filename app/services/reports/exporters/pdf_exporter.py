"""PDF export with ReportLab. ReportLab lays text out left-to-right only, so
Hebrew strings are reordered with the Unicode bidi algorithm (python-bidi)
and, for Hebrew reports, the column order is mirrored so the table reads
right-to-left."""
import io
import os
from functools import lru_cache
from typing import Optional
from xml.sax.saxutils import escape

from bidi import get_display
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.schemas.report_schemas import ReportLanguage, ReportResult
from app.services.reports.exporters.csv_exporter import header_and_rows
from app.services.reports.labels import PERIOD_LABEL

FONT_NAME = "ReportFont"
# First existing file wins. REPORT_PDF_FONT_PATH overrides; the Docker image
# installs DejaVu Sans (fonts-dejavu-core), which covers Hebrew.
_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
)


class PdfFontUnavailableError(RuntimeError):
    pass


@lru_cache
def _register_font() -> str:
    candidates = [os.getenv("REPORT_PDF_FONT_PATH", ""), *_FONT_CANDIDATES]
    path = next((p for p in candidates if p and os.path.exists(p)), None)
    if path is None:
        raise PdfFontUnavailableError("No Hebrew-capable font found for PDF export; set REPORT_PDF_FONT_PATH")
    pdfmetrics.registerFont(TTFont(FONT_NAME, path))
    return FONT_NAME


def _visual(text: object, language: ReportLanguage) -> str:
    value = "" if text is None else str(text)
    return get_display(value, base_dir="R" if language == ReportLanguage.he else "L")


def export_pdf(title: str, result: ReportResult, language: ReportLanguage, summary: Optional[str]) -> bytes:
    font = _register_font()
    rtl = language == ReportLanguage.he
    alignment = 2 if rtl else 0  # TA_RIGHT / TA_LEFT
    title_style = ParagraphStyle("title", fontName=font, fontSize=16, leading=20, alignment=alignment)
    body_style = ParagraphStyle("body", fontName=font, fontSize=10, leading=14, alignment=alignment)

    header, rows = header_and_rows(result, language)
    table_rows = [header, *rows]
    if rtl:
        table_rows = [list(reversed(row)) for row in table_rows]
    data = [[_visual(cell, language) for cell in row] for row in table_rows]

    table = Table(data, repeatRows=1, hAlign="RIGHT" if rtl else "LEFT")
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E3F2FD")),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#B0BEC5")),
        ("ALIGN", (0, 0), (-1, -1), "RIGHT" if rtl else "LEFT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7F9FA")]),
    ]))

    period = f"{PERIOD_LABEL[language]}: {result.date_from.isoformat()} – {result.date_to.isoformat()}"
    story = [
        Paragraph(escape(_visual(title, language)), title_style),
        Spacer(1, 3 * mm),
        Paragraph(escape(_visual(period, language)), body_style),
    ]
    if summary:
        # Paragraph wraps lines itself, so each line is reordered separately.
        for line in summary.splitlines():
            if line.strip():
                story += [Spacer(1, 2 * mm), Paragraph(escape(_visual(line, language)), body_style)]
    story += [Spacer(1, 5 * mm), table]

    buffer = io.BytesIO()
    page = landscape(A4) if len(header) > 4 else A4
    SimpleDocTemplate(
        buffer, pagesize=page, title=title, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
    ).build(story)
    return buffer.getvalue()
