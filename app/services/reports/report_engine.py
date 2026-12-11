"""Deterministic report computation: a `ReportSpec` plus a `ReportDataset`
in, a table out. No LLM involved, so saved reports rerun exactly."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Callable, Iterable, Optional
from uuid import UUID

from app.schemas.report_schemas import (
    RelativePeriod,
    ReportCell,
    ReportColumn,
    ReportDateRange,
    ReportDimension,
    ReportLanguage,
    ReportMetric,
    ReportResult,
    ReportSpec,
)
from app.services.reports.labels import NO_STATION_LABEL, WEEKDAY_LABELS
from app.services.reports.report_data import Assignment, ReportDataset, months_between

MAX_REPORT_MONTHS = 24
FRIDAY, SATURDAY = 4, 5

ResidentLabeler = Callable[[UUID], str]


@dataclass(frozen=True)
class _Fact:
    """One countable event for a metric."""
    date: date
    staff_id: UUID
    station_id: Optional[int]


def _add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _month_end(year: int, month: int) -> date:
    next_year, next_month = _add_months(year, month, 1)
    return date.fromordinal(date(next_year, next_month, 1).toordinal() - 1)


def resolve_date_range(date_range: ReportDateRange, today: date) -> tuple[date, date]:
    """Inclusive (start, end). "last N months" are the N calendar months up
    to and including the current one."""
    if date_range.relative is None:
        start, end = date_range.date_from, date_range.date_to
        assert start is not None and end is not None  # guaranteed by ReportDateRange
    else:
        months_back = {
            RelativePeriod.current_month: (0, 0),
            RelativePeriod.previous_month: (-1, -1),
            RelativePeriod.next_month: (1, 1),
            RelativePeriod.last_3_months: (-2, 0),
            RelativePeriod.last_6_months: (-5, 0),
            RelativePeriod.last_12_months: (-11, 0),
        }
        if date_range.relative == RelativePeriod.year_to_date:
            start, end = date(today.year, 1, 1), today
        else:
            first, last = months_back[date_range.relative]
            start_year, start_month = _add_months(today.year, today.month, first)
            end_year, end_month = _add_months(today.year, today.month, last)
            start, end = date(start_year, start_month, 1), _month_end(end_year, end_month)
    span_months = (end.year - start.year) * 12 + end.month - start.month + 1
    if span_months > MAX_REPORT_MONTHS:
        raise ValueError(f"A report can cover at most {MAX_REPORT_MONTHS} months")
    return start, end


def _metric_facts(metric: ReportMetric, data: ReportDataset) -> Iterable[_Fact]:
    assignments = data.assignments
    blocked = {(c.date, c.staff_id) for c in data.constraints if c.kind == "blocking"}
    assigned_station = {(a.date, a.staff_id): a.station_id for a in assignments}

    def from_assignments(keep: Callable[[Assignment], bool]) -> Iterable[_Fact]:
        return (_Fact(a.date, a.staff_id, a.station_id) for a in assignments if keep(a))

    if metric == ReportMetric.shifts:
        return from_assignments(lambda a: True)
    if metric == ReportMetric.weekend_shifts:
        return from_assignments(lambda a: a.date.weekday() in (FRIDAY, SATURDAY))
    if metric == ReportMetric.friday_shifts:
        return from_assignments(lambda a: a.date.weekday() == FRIDAY)
    if metric == ReportMetric.saturday_shifts:
        return from_assignments(lambda a: a.date.weekday() == SATURDAY)
    if metric == ReportMetric.holiday_shifts:
        return from_assignments(lambda a: a.date in data.holidays)
    if metric == ReportMetric.constraint_violations:
        return from_assignments(lambda a: (a.date, a.staff_id) in blocked)
    if metric == ReportMetric.blocking_constraints:
        return (_Fact(c.date, c.staff_id, None) for c in data.constraints if c.kind == "blocking")
    wants = [c for c in data.constraints if c.kind == "preference" and c.preference == 1]
    if metric == ReportMetric.want_requests:
        return (_Fact(c.date, c.staff_id, None) for c in wants)
    # wants_fulfilled: a wanted date the resident is actually on call.
    return (
        _Fact(c.date, c.staff_id, assigned_station[(c.date, c.staff_id)])
        for c in wants if (c.date, c.staff_id) in assigned_station
    )


def _dimension_value(dimension: ReportDimension, fact: _Fact) -> object:
    if dimension == ReportDimension.resident:
        return fact.staff_id
    if dimension == ReportDimension.station:
        return fact.station_id
    if dimension == ReportDimension.month:
        return fact.date.strftime("%Y-%m")
    return fact.date.weekday()


def _seed_keys(spec: ReportSpec, data: ReportDataset) -> list[tuple]:
    """With a single dimension, every resident / station / month / weekday
    gets a row, zeros included, so imbalance shows."""
    if len(spec.dimensions) != 1:
        return []
    dimension = spec.dimensions[0]
    if dimension == ReportDimension.resident:
        ids = spec.staff_member_ids or list(data.staff_names)
        return [(staff_id,) for staff_id in ids]
    if dimension == ReportDimension.station:
        return [(station_id,) for station_id in (spec.station_ids or sorted({a.station_id for a in data.assignments}))]
    if dimension == ReportDimension.month:
        return [(month,) for month in months_between(data.start, data.end)]
    return [(weekday,) for weekday in range(7)]


def run_report(
    spec: ReportSpec,
    data: ReportDataset,
    language: ReportLanguage,
    resident_label: Optional[ResidentLabeler] = None,
) -> ReportResult:
    label_resident = resident_label or (lambda staff_id: data.staff_names.get(staff_id, str(staff_id)))
    staff_filter = set(spec.staff_member_ids)
    station_filter = set(spec.station_ids)

    counts: dict[tuple, dict[str, int]] = defaultdict(lambda: {m.value: 0 for m in spec.metrics})
    for key in _seed_keys(spec, data):
        counts[key]  # noqa: B018 - touching the defaultdict creates the zero row
    for metric in spec.metrics:
        for fact in _metric_facts(metric, data):
            if staff_filter and fact.staff_id not in staff_filter:
                continue
            if station_filter and fact.station_id not in station_filter:
                continue
            key = tuple(_dimension_value(d, fact) for d in spec.dimensions)
            counts[key][metric.value] += 1

    def render(dimension: ReportDimension, value: object) -> ReportCell:
        if dimension == ReportDimension.resident:
            return label_resident(value)  # type: ignore[arg-type]
        if dimension == ReportDimension.station:
            return data.station_names.get(value, f"#{value}") if value is not None else NO_STATION_LABEL  # type: ignore[arg-type]
        if dimension == ReportDimension.weekday:
            return WEEKDAY_LABELS[language][value]  # type: ignore[index]
        return value  # type: ignore[return-value]

    def labels(key: tuple) -> tuple:
        return tuple(str(render(d, v)) for d, v in zip(spec.dimensions, key))

    # Stable sorts: label order first, so ties stay alphabetical.
    items = sorted(counts.items(), key=lambda item: labels(item[0]))
    sort_key = spec.sort_by or spec.metrics[0].value
    sort_index = next((i for i, d in enumerate(spec.dimensions) if d.value == sort_key), None)
    if sort_index is None:
        items.sort(key=lambda item: item[1][sort_key], reverse=spec.sort_desc)
    else:
        dimension = spec.dimensions[sort_index]

        def natural(item: tuple[tuple, dict[str, int]]) -> object:
            raw = item[0][sort_index]
            if dimension == ReportDimension.weekday:
                return (raw + 1) % 7  # weeks start on Sunday
            if dimension == ReportDimension.month:
                return raw
            return str(render(dimension, raw))

        items.sort(key=natural, reverse=spec.sort_desc)
    if spec.limit:
        items = items[: spec.limit]

    rows = [
        {**{d.value: render(d, v) for d, v in zip(spec.dimensions, key)}, **values}
        for key, values in items
    ]
    columns = [ReportColumn(key=d.value, kind="dimension") for d in spec.dimensions] + [
        ReportColumn(key=m.value, kind="metric") for m in spec.metrics
    ]
    return ReportResult(columns=columns, rows=rows, date_from=data.start, date_to=data.end)
