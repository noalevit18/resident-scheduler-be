from datetime import date

import pytest

from app.schemas.report_schemas import (
    RelativePeriod, ReportDateRange, ReportDimension, ReportLanguage, ReportMetric, ReportSpec,
)
from app.services.reports.report_data import Assignment, ConstraintMark, ReportDataset
from app.services.reports.report_engine import resolve_date_range, run_report

from tests.ai_fakes import DANA, ER_STATION_ID, ICU_STATION_ID, NOA, YOSSI

# December 2026: the 4th and 25th are Fridays, the 5th a Saturday.
DATASET = ReportDataset(
    start=date(2026, 12, 1),
    end=date(2026, 12, 31),
    staff_names={DANA: "Dana", YOSSI: "Yossi", NOA: "Noa"},
    station_names={ER_STATION_ID: "ER", ICU_STATION_ID: "ICU"},
    assignments=[
        Assignment(date(2026, 12, 1), DANA, ER_STATION_ID),
        Assignment(date(2026, 12, 4), DANA, ER_STATION_ID),
        Assignment(date(2026, 12, 5), YOSSI, ICU_STATION_ID),
        Assignment(date(2026, 12, 25), YOSSI, ER_STATION_ID),
    ],
    constraints=[
        ConstraintMark(date(2026, 12, 25), YOSSI, "blocking", 0),
        ConstraintMark(date(2026, 12, 4), DANA, "preference", 1),
        ConstraintMark(date(2026, 12, 9), NOA, "preference", 1),
        ConstraintMark(date(2026, 12, 10), NOA, "preference", -1),
    ],
    holidays={date(2026, 12, 25)},
)

ALL_RANGE = ReportDateRange(date_from=date(2026, 12, 1), date_to=date(2026, 12, 31))


def _spec(**overrides) -> ReportSpec:
    values = {
        "title": "t", "metrics": [ReportMetric.shifts], "dimensions": [ReportDimension.resident], "date_range": ALL_RANGE,
    }
    values.update(overrides)
    return ReportSpec(**values)


def test_per_resident_counts_include_zero_rows_sorted_by_first_metric() -> None:
    spec = _spec(metrics=[ReportMetric.shifts, ReportMetric.weekend_shifts, ReportMetric.holiday_shifts])
    result = run_report(spec, DATASET, ReportLanguage.en)
    assert [c.key for c in result.columns] == ["resident", "shifts", "weekend_shifts", "holiday_shifts"]
    assert result.rows == [
        {"resident": "Dana", "shifts": 2, "weekend_shifts": 1, "holiday_shifts": 0},
        {"resident": "Yossi", "shifts": 2, "weekend_shifts": 2, "holiday_shifts": 1},
        {"resident": "Noa", "shifts": 0, "weekend_shifts": 0, "holiday_shifts": 0},
    ]


def test_constraint_metrics() -> None:
    spec = _spec(metrics=[ReportMetric.want_requests, ReportMetric.wants_fulfilled, ReportMetric.constraint_violations],
                 sort_by="resident", sort_desc=False)
    rows = {row["resident"]: row for row in run_report(spec, DATASET, ReportLanguage.en).rows}
    assert rows["Dana"] == {"resident": "Dana", "want_requests": 1, "wants_fulfilled": 1, "constraint_violations": 0}
    assert rows["Noa"]["want_requests"] == 1 and rows["Noa"]["wants_fulfilled"] == 0
    assert rows["Yossi"]["constraint_violations"] == 1


def test_station_and_weekday_dimensions_with_filters_and_limit() -> None:
    by_station = run_report(_spec(dimensions=[ReportDimension.station]), DATASET, ReportLanguage.en)
    assert by_station.rows == [{"station": "ER", "shifts": 3}, {"station": "ICU", "shifts": 1}]

    friday_only = run_report(
        _spec(dimensions=[ReportDimension.weekday], sort_by="weekday", sort_desc=False), DATASET, ReportLanguage.he,
    )
    assert [r["weekday"] for r in friday_only.rows][:2] == ["ראשון", "שני"]  # weeks start on Sunday
    assert next(r for r in friday_only.rows if r["weekday"] == "שישי")["shifts"] == 2  # Dec 4 and Dec 25

    filtered = run_report(_spec(staff_member_ids=[YOSSI], station_ids=[ER_STATION_ID], limit=1), DATASET, ReportLanguage.en)
    assert filtered.rows == [{"resident": "Yossi", "shifts": 1}]


def test_two_dimensions_and_custom_resident_labels() -> None:
    spec = _spec(dimensions=[ReportDimension.month, ReportDimension.resident])
    rows = run_report(spec, DATASET, ReportLanguage.en, resident_label=lambda staff_id: "R?").rows
    assert rows == [{"month": "2026-12", "resident": "R?", "shifts": 2}, {"month": "2026-12", "resident": "R?", "shifts": 2}]


@pytest.mark.parametrize("period, expected", [
    (RelativePeriod.current_month, (date(2026, 11, 1), date(2026, 11, 30))),
    (RelativePeriod.previous_month, (date(2026, 10, 1), date(2026, 10, 31))),
    (RelativePeriod.next_month, (date(2026, 12, 1), date(2026, 12, 31))),
    (RelativePeriod.last_3_months, (date(2026, 9, 1), date(2026, 11, 30))),
    (RelativePeriod.last_12_months, (date(2025, 12, 1), date(2026, 11, 30))),
    (RelativePeriod.year_to_date, (date(2026, 1, 1), date(2026, 11, 24))),
])
def test_relative_periods_resolve_at_run_time(period: RelativePeriod, expected: tuple[date, date]) -> None:
    assert resolve_date_range(ReportDateRange(relative=period), date(2026, 11, 24)) == expected


def test_january_previous_month_and_max_span() -> None:
    assert resolve_date_range(ReportDateRange(relative=RelativePeriod.previous_month), date(2027, 1, 10)) == (
        date(2026, 12, 1), date(2026, 12, 31),
    )
    with pytest.raises(ValueError):
        resolve_date_range(ReportDateRange(date_from=date(2024, 1, 1), date_to=date(2026, 12, 31)), date(2026, 11, 24))


def test_spec_validation() -> None:
    with pytest.raises(ValueError):
        ReportDateRange(relative=RelativePeriod.current_month, date_from=date(2026, 1, 1), date_to=date(2026, 1, 2))
    with pytest.raises(ValueError):
        _spec(sort_by="station")
    assert _spec(metrics=[ReportMetric.shifts, ReportMetric.shifts]).metrics == [ReportMetric.shifts]
