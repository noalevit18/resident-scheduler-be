"""Schemas for free-language reports. A `ReportSpec` is the reusable,
deterministic definition of a report (what saved reports store); the LLM only
ever produces a spec, never numbers."""
import enum
from datetime import date, datetime
from typing import Dict, List, Literal, Optional, Union
from uuid import UUID

from pydantic import ConfigDict, Field, field_validator, model_validator

from app.schemas.schemas import SnakeCaseModel


class ReportMetric(str, enum.Enum):
    shifts = "shifts"
    weekend_shifts = "weekend_shifts"
    friday_shifts = "friday_shifts"
    saturday_shifts = "saturday_shifts"
    holiday_shifts = "holiday_shifts"
    blocking_constraints = "blocking_constraints"
    want_requests = "want_requests"
    wants_fulfilled = "wants_fulfilled"
    constraint_violations = "constraint_violations"


class ReportDimension(str, enum.Enum):
    resident = "resident"
    station = "station"
    month = "month"
    weekday = "weekday"


class ReportChartType(str, enum.Enum):
    bar = "bar"
    line = "line"
    none = "none"


class RelativePeriod(str, enum.Enum):
    current_month = "current_month"
    previous_month = "previous_month"
    next_month = "next_month"
    last_3_months = "last_3_months"
    last_6_months = "last_6_months"
    last_12_months = "last_12_months"
    year_to_date = "year_to_date"


class ReportFormat(str, enum.Enum):
    csv = "csv"
    xlsx = "xlsx"
    pdf = "pdf"


class ReportLanguage(str, enum.Enum):
    he = "he"
    en = "en"


def _dedupe(values: list) -> list:
    return list(dict.fromkeys(values))


class ReportDateRange(SnakeCaseModel):
    """Either a rolling `relative` period (resolved when the report runs, so
    a saved "last month" report stays current) or fixed `date_from`/`date_to`."""
    relative: Optional[RelativePeriod] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None

    @model_validator(mode="after")
    def _one_kind(self):
        fixed = self.date_from is not None or self.date_to is not None
        if (self.relative is None) == (not fixed):
            raise ValueError("Give either a relative period or date_from and date_to")
        if fixed and (self.date_from is None or self.date_to is None):
            raise ValueError("Both date_from and date_to are required")
        if fixed and self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to")
        return self


class ReportSpec(SnakeCaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    metrics: List[ReportMetric] = Field(..., min_length=1, max_length=4)
    dimensions: List[ReportDimension] = Field(..., min_length=1, max_length=2)
    date_range: ReportDateRange
    staff_member_ids: List[UUID] = Field(default_factory=list)
    station_ids: List[int] = Field(default_factory=list)
    # A metric or dimension of this spec; defaults to the first metric.
    sort_by: Optional[str] = None
    sort_desc: bool = True
    limit: Optional[int] = Field(None, ge=1, le=200)
    chart: ReportChartType = ReportChartType.bar

    @field_validator("metrics", "dimensions", "staff_member_ids", "station_ids")
    @classmethod
    def _unique(cls, value: list) -> list:
        return _dedupe(value)

    @model_validator(mode="after")
    def _valid_sort(self):
        keys = {m.value for m in self.metrics} | {d.value for d in self.dimensions}
        if self.sort_by is not None and self.sort_by not in keys:
            raise ValueError("sort_by must be one of the report's metrics or dimensions")
        return self


class ReportColumn(SnakeCaseModel):
    key: str
    kind: Literal["dimension", "metric"]


ReportCell = Union[str, int, None]


class ReportResult(SnakeCaseModel):
    columns: List[ReportColumn]
    rows: List[Dict[str, ReportCell]]
    date_from: date
    date_to: date
    summary: Optional[str] = None


class ReportGenerateRequest(SnakeCaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    language: ReportLanguage = ReportLanguage.he


class ReportGenerateResponse(SnakeCaseModel):
    spec: ReportSpec
    result: ReportResult


class ReportRunRequest(SnakeCaseModel):
    spec: ReportSpec
    language: ReportLanguage = ReportLanguage.he


class ReportExportRequest(SnakeCaseModel):
    spec: ReportSpec
    language: ReportLanguage = ReportLanguage.he
    # The AI summary shown on screen, included in the file as-is.
    summary: Optional[str] = Field(None, max_length=4000)


class SavedReportWrite(SnakeCaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    spec: ReportSpec


class SavedReportResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    name: str
    spec: ReportSpec
    created_at: datetime
    created_by: Optional[UUID] = None
    updated_at: datetime
