import json
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.report_schemas import RelativePeriod, ReportChartType, ReportDimension, ReportMetric

METRIC_DESCRIPTIONS: dict[ReportMetric, str] = {
    ReportMetric.shifts: "Number of on-call shifts.",
    ReportMetric.weekend_shifts: "On-call shifts on Friday or Saturday.",
    ReportMetric.friday_shifts: "On-call shifts on Friday.",
    ReportMetric.saturday_shifts: "On-call shifts on Saturday.",
    ReportMetric.holiday_shifts: "On-call shifts on holidays (special dates: partial_day or sabbatical).",
    ReportMetric.blocking_constraints: "Days a resident has a blocking constraint (cannot be on call).",
    ReportMetric.want_requests: "Days a resident asked to be on call (preference constraint with preference 1).",
    ReportMetric.wants_fulfilled: "Requested days on which the resident is actually on call.",
    ReportMetric.constraint_violations: "On-call shifts on a day the resident has a blocking constraint.",
}

DIMENSION_DESCRIPTIONS: dict[ReportDimension, str] = {
    ReportDimension.resident: "One row per resident.",
    ReportDimension.station: "One row per on-call station (constraint metrics have no station).",
    ReportDimension.month: "One row per month (YYYY-MM).",
    ReportDimension.weekday: "One row per weekday.",
}

PERIOD_DESCRIPTIONS: dict[RelativePeriod, str] = {
    RelativePeriod.current_month: "This calendar month.",
    RelativePeriod.previous_month: "Last calendar month.",
    RelativePeriod.next_month: "Next calendar month.",
    RelativePeriod.last_3_months: "The 3 calendar months up to and including this one.",
    RelativePeriod.last_6_months: "The 6 calendar months up to and including this one.",
    RelativePeriod.last_12_months: "The 12 calendar months up to and including this one.",
    RelativePeriod.year_to_date: "From January 1st of this year until today.",
}


def report_options() -> dict[str, Any]:
    """The report catalog, as shown to the model in the spec system prompt."""
    return {
        "metrics": {metric.value: text for metric, text in METRIC_DESCRIPTIONS.items()},
        "dimensions": {dimension.value: text for dimension, text in DIMENSION_DESCRIPTIONS.items()},
        "relative_periods": {period.value: text for period, text in PERIOD_DESCRIPTIONS.items()},
        "charts": [chart.value for chart in ReportChartType],
        "limits": {"metrics": "1 to 4", "dimensions": "1 or 2", "max_period_months": 24},
    }


SPEC_SYSTEM_PROMPT = f"""You turn a hospital scheduling admin's free-text report request into a report \
definition for one unit's on-call data. You never compute numbers yourself: the app computes the report from \
your definition.

Report catalog:
{json.dumps(report_options(), indent=2)}

How to work:
- Pick the metrics and dimensions that answer the request. "Fairness" or "distribution" questions usually mean \
the resident dimension with shifts plus the weekend/holiday metrics.
- Prefer a relative period when the request is relative ("last month", "this year"), so a saved report stays \
current. Use date_from/date_to (YYYY-MM-DD) only for explicit dates.
- Residents appear only as aliases (R1, R2, ...); names in the request were already replaced. Use the tools \
(get_staff, get_stations, get_calendar) when you need to resolve which residents or station ids the request \
refers to. Filter residents or stations only when the request asks for specific ones.
- sort_by is one of the chosen metric or dimension names, or null for the first metric. Use "line" charts for \
month-over-month trends, "bar" for comparisons, "none" when a chart would not help.
- Write the title in the language of the request, short (under 60 characters)."""


class LlmReportDateRange(BaseModel):
    relative: Optional[RelativePeriod] = None
    date_from: Optional[str] = Field(None, description="YYYY-MM-DD, only with date_to")
    date_to: Optional[str] = Field(None, description="YYYY-MM-DD, only with date_from")


class LlmReportSpec(BaseModel):
    title: str
    metrics: list[ReportMetric]
    dimensions: list[ReportDimension]
    date_range: LlmReportDateRange
    resident_aliases: list[str] = Field(description="Empty unless the request names specific residents")
    station_ids: list[int] = Field(description="Empty unless the request names specific stations")
    sort_by: Optional[str]
    sort_direction: Literal["desc", "asc"]
    limit: Optional[int] = Field(description="Top-N rows, or null for all rows")
    chart: ReportChartType


def build_spec_user_content(today_iso: str, request: str) -> str:
    return f"<context>Today: {today_iso}.</context>\n\n<request>\n{request}\n</request>"


SUMMARY_SYSTEM_PROMPT = """You summarize a computed scheduling report for a hospital admin in 2 to 4 short \
sentences of plain text (no markdown). Point out what stands out: the highest and lowest values, imbalance between \
residents, and anything that looks like a problem (for example shifts on blocked days). Use only numbers that \
appear in the table. Residents appear as aliases (R1, R2, ...); refer to them by alias. Write in the requested \
language."""


class LlmReportSummary(BaseModel):
    summary: str


def build_summary_user_content(language: str, title: str, table: dict[str, Any]) -> str:
    return (
        f"<language>{'Hebrew' if language == 'he' else 'English'}</language>\n"
        f"<title>{title}</title>\n<table>\n{json.dumps(table, ensure_ascii=False)}\n</table>"
    )
