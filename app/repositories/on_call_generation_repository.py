from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Optional
from uuid import UUID

from sqlalchemy import and_
from sqlalchemy.orm import Session

from app.models.models import (
    Constraint,
    ConstraintType,
    ConstraintTypeKind,
    MonthlyConstraintsVersion,
    OnCallDistributionMode,
    OnCallStation,
    StaffMember,
    StaffRotation,
    StaffType,
    Unit,
    UnitMode,
)
from app.repositories.constraint_repository import month_bounds


@dataclass(frozen=True)
class GenerationUnit:
    id: UUID
    is_nurtured: bool
    min_rotational_residents: Optional[int]


@dataclass(frozen=True)
class GenerationStaffMember:
    id: UUID
    unit_id: UUID
    month_rotation: dict
    active_since: Optional[str]
    archived_since: Optional[str]


class OnCallGenerationRepository:
    """What the on-call generator reads of a division besides its on-call data: its residents units, their staff's
    monthly rotations, which nurtured unit each rotation staffs, who's out of the daily schedule on which days, and
    which on-call stations are distributed by turns."""

    def __init__(self, db: Session):
        self.db = db

    def residents_units(self, division_id: UUID) -> list[GenerationUnit]:
        """The division's active residents units."""
        rows = (
            self.db.query(Unit.id, Unit.is_nurtured, Unit.min_rotational_residents)
            .filter(Unit.division_id == division_id, Unit.active.is_(True), Unit.mode == UnitMode.RESIDENTS)
            .all()
        )
        return [GenerationUnit(row.id, row.is_nurtured, row.min_rotational_residents) for row in rows]

    def staff_members(self, unit_ids: list[UUID]) -> list[GenerationStaffMember]:
        """The units' residents: the rest of their staff is never generated."""
        if not unit_ids:
            return []
        rows = (
            self.db.query(
                StaffMember.id, StaffMember.unit_id, StaffMember.month_rotation,
                StaffMember.active_since, StaffMember.archived_since,
            )
            .filter(StaffMember.unit_id.in_(unit_ids), StaffMember.staff_type == StaffType.RESIDENT)
            .all()
        )
        return [
            GenerationStaffMember(row.id, row.unit_id, row.month_rotation or {}, row.active_since, row.archived_since)
            for row in rows
        ]

    def non_resident_ids(self, member_ids: list[UUID]) -> set[UUID]:
        """Those of `member_ids` who are staff other than residents: assigned by hand, never generated."""
        if not member_ids:
            return set()
        rows = (
            self.db.query(StaffMember.id)
            .filter(StaffMember.id.in_(member_ids), StaffMember.staff_type != StaffType.RESIDENT)
            .all()
        )
        return {row.id for row in rows}

    def blocked_days(self, unit_ids: list[UUID], month: str) -> dict[date, set[UUID]]:
        """Per day, the staff members out of the daily schedule: a blocking constraint (vacation, army…) in the
        current constraints version of any of the units."""
        if not unit_ids:
            return {}
        start, end = month_bounds(month)
        rows = (
            self.db.query(Constraint.date, Constraint.staff_member_ids)
            .join(ConstraintType, ConstraintType.id == Constraint.type_id)
            .join(
                MonthlyConstraintsVersion,
                and_(
                    MonthlyConstraintsVersion.unit_id == Constraint.unit_id,
                    MonthlyConstraintsVersion.month == month,
                    MonthlyConstraintsVersion.version == Constraint.version,
                ),
            )
            .filter(
                Constraint.unit_id.in_(unit_ids), Constraint.date >= start, Constraint.date < end,
                ConstraintType.kind == ConstraintTypeKind.BLOCKING,
            )
            .all()
        )
        blocked: dict[date, set[UUID]] = defaultdict(set)
        for row in rows:
            blocked[row.date].update(row.staff_member_ids or [])
        return dict(blocked)

    def rotation_names(self, division_id: UUID) -> dict[int, str]:
        """The division's rotations' names by id (deleted ones are gone)."""
        rows = self.db.query(StaffRotation.id, StaffRotation.name).filter(StaffRotation.division_id == division_id).all()
        return {row.id: row.name for row in rows}

    def nurtured_unit_by_rotation(self, division_id: UUID) -> dict[int, UUID]:
        """Rotation id -> the nurtured unit it staffs, for the division's rotations mapped to one."""
        rows = (
            self.db.query(StaffRotation.id, StaffRotation.unit_id)
            .filter(StaffRotation.division_id == division_id, StaffRotation.unit_id.is_not(None))
            .all()
        )
        return {row.id: row.unit_id for row in rows}

    def turns_station_ids(self, division_id: UUID) -> set[int]:
        """The division's on-call stations distributed by turns (deleted ones included: a month may still have them)."""
        rows = (
            self.db.query(OnCallStation.id)
            .filter(
                OnCallStation.division_id == division_id,
                OnCallStation.distribution_mode == OnCallDistributionMode.TURNS,
            )
            .all()
        )
        return {row.id for row in rows}
