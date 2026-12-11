import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Optional
from uuid import UUID

from app.models.models import SpecialDateType
from app.services.constraint_service import ConstraintService
from app.services.constraint_type_service import ConstraintTypeService
from app.services.llm.tools import SchedulingScope
from app.services.on_call_shift_service import OnCallShiftService
from app.services.on_call_station_service import OnCallStationService
from app.services.special_date_service import SpecialDateService
from app.services.staff_service import StaffService

logger = logging.getLogger(__name__)

HOLIDAY_TYPES = {SpecialDateType.PARTIAL_DAY, SpecialDateType.SABBATICAL}


@dataclass(frozen=True)
class Assignment:
    date: date
    staff_id: UUID
    station_id: int


@dataclass(frozen=True)
class ConstraintMark:
    date: date
    staff_id: UUID
    kind: str  # "blocking" | "preference"
    preference: int


@dataclass
class ReportDataset:
    """Everything a report over [start, end] needs, with real ids."""
    start: date
    end: date
    staff_names: dict[UUID, str]
    station_names: dict[int, str]
    assignments: list[Assignment] = field(default_factory=list)
    constraints: list[ConstraintMark] = field(default_factory=list)
    holidays: set[date] = field(default_factory=set)


def months_between(start: date, end: date) -> list[str]:
    months, year, month = [], start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months


class ReportDataLoader:
    """Loads one unit's on-call roster, constraints and holidays for a date
    range through the existing services (the latest saved version of each
    month)."""

    def __init__(
        self,
        scope: SchedulingScope,
        staff_service: StaffService,
        on_call_shift_service: OnCallShiftService,
        constraint_service: ConstraintService,
        constraint_type_service: ConstraintTypeService,
        on_call_station_service: OnCallStationService,
        special_date_service: SpecialDateService,
    ):
        self.scope = scope
        self._staff_service = staff_service
        self._on_call_shift_service = on_call_shift_service
        self._constraint_service = constraint_service
        self._constraint_type_service = constraint_type_service
        self._on_call_station_service = on_call_station_service
        self._special_date_service = special_date_service

    def load(self, start: date, end: date) -> ReportDataset:
        staff_names = {m.id: m.name for m in self._staff_service.get_all_members(self.scope.unit_id)}
        # Deleted stations are included: past shifts may still reference them.
        station_names = {
            s.id: s.name for s in self._on_call_station_service.get_all(self.scope.division_id, include_deleted=True)
        }
        types = {
            t.id: (t.kind.value, t.preference)
            for t in self._constraint_type_service.get_all(self.scope.account_id, include_deleted=True)
        }
        dataset = ReportDataset(start=start, end=end, staff_names=staff_names, station_names=station_names)

        for month in months_between(start, end):
            for shift in self._on_call_shift_service.get_monthly(self.scope.unit_id, month).shifts:
                if start <= shift.date <= end:
                    dataset.assignments.extend(
                        Assignment(shift.date, staff_id, station_id) for staff_id, station_id in shift.station_assignments.items()
                    )
            for row in self._constraint_service.get_monthly_constraints(self.scope.unit_id, month)["constraints"]:
                kind_and_preference: Optional[tuple[str, int]] = types.get(row.type_id) if row.type_id is not None else None
                if kind_and_preference is None or not start <= row.date <= end:
                    continue
                kind, preference = kind_and_preference
                dataset.constraints.extend(ConstraintMark(row.date, staff_id, kind, preference) for staff_id in row.staff_member_ids)

        end_exclusive = date.fromordinal(end.toordinal() + 1)
        special = self._special_date_service.get_types_for_unit(self.scope.unit_id, start, end_exclusive)
        dataset.holidays = {d for d, special_type in special.items() if special_type in HOLIDAY_TYPES}
        logger.info(
            "Loaded report data: %d assignments, %d constraint marks (unit_id=%s, %s..%s)",
            len(dataset.assignments), len(dataset.constraints), self.scope.unit_id, start, end,
        )
        return dataset
