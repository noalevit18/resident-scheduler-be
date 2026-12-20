from typing import Iterable, Optional

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session
from app.models.models import (
    ExternalOnCallPhysician, OnCallStation, OnCallStationMapping, ScheduleAssignment, ScheduleStation, ScheduleVersion,
    StaffMember, StaffRotation, StaffType, Station, StationVersion, Unit, UnitMode,
)
from app.repositories.on_call_shift_repository import OnCallShiftRepository
from app.schemas.schemas import StaffCreate
from uuid import UUID


def rotation_ids_in_effect(month_rotation: Optional[dict[str, list[int]]], month: str) -> list[int]:
    """The rotation ids a member is on in `month` ("YYYY-MM"). month_rotation
    holds only the months a rotation was set in, so a month without an entry
    keeps the latest earlier one; an empty list (the department) ends it."""
    set_months = [m for m in (month_rotation or {}) if m <= month]
    if not month_rotation or not set_months:
        return []
    return list(month_rotation[max(set_months)] or [])


def staff_on_call_in_stations(station_assignments: list[Optional[dict]], station_ids: set[int]) -> set[UUID]:
    """The staff members on call in one of `station_ids`, from on-call rows'
    {"<staff_member_id>": <on_call_station_id>} maps."""
    return {
        UUID(staff_member_id)
        for assignments in station_assignments
        for staff_member_id, station_id in (assignments or {}).items()
        if station_id in station_ids
    }


def is_active_in_month(active_since: Optional[str], archived_since: Optional[str], month: str) -> bool:
    """Whether a staff record with these bounds ("YYYY-MM") covers `month`: from active_since, until archived_since."""
    return (not active_since or active_since[:7] <= month) and (not archived_since or month < archived_since[:7])


class StaffRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_all(self, unit_id: UUID):
        return self.db.query(StaffMember).filter(StaffMember.unit_id == unit_id).all()

    def get_by_id(self, member_id: UUID, unit_id: UUID):
        return self.db.query(StaffMember).filter(StaffMember.id == member_id, StaffMember.unit_id == unit_id).first()

    def get_existing_ids(self, ids: list[UUID], unit_id: UUID) -> set[UUID]:
        """Batch existence check: which of `ids` belong to this unit.
        One round trip regardless of how many ids are passed."""
        if not ids:
            return set()
        rows = (
            self.db.query(StaffMember.id)
            .filter(StaffMember.id.in_(ids), StaffMember.unit_id == unit_id)
            .all()
        )
        return {r.id for r in rows}

    def _nurtured_rotations(self, unit_id: UUID) -> Optional[tuple[UUID, set[int]]]:
        """(division id, ids of the rotations mapped to it) for nurtured unit
        `unit_id`; None when the unit isn't nurtured or no rotation maps to it."""
        unit = self.db.query(Unit.division_id, Unit.is_nurtured).filter(Unit.id == unit_id).first()
        if not unit or not unit.is_nurtured:
            return None
        rotation_ids = {
            row.id for row in self.db.query(StaffRotation.id).filter(
                StaffRotation.unit_id == unit_id, StaffRotation.division_id == unit.division_id,
            )
        }
        return (unit.division_id, rotation_ids) if rotation_ids else None

    def _rotational_member_ids(
        self, unit_id: UUID, month: str, candidate_ids: Optional[list[UUID]] = None,
    ) -> set[UUID]:
        """The staff members rotating into nurtured unit `unit_id` in `month`
        ("YYYY-MM"): the division's other units' members whose rotation in effect
        that month (see rotation_ids_in_effect) is mapped to the unit. Empty when
        the unit isn't nurtured or no rotation maps to it. `candidate_ids`
        narrows the members checked."""
        nurtured = self._nurtured_rotations(unit_id)
        if nurtured is None:
            return set()
        division_id, rotation_ids = nurtured
        query = self.db.query(StaffMember.id, StaffMember.month_rotation).filter(
            StaffMember.unit_id != unit_id,
            StaffMember.unit_id.in_(select(Unit.id).where(Unit.division_id == division_id)),
        )
        if candidate_ids is not None:
            query = query.filter(StaffMember.id.in_(candidate_ids))
        return {
            row.id for row in query
            if rotation_ids.intersection(rotation_ids_in_effect(row.month_rotation, month))
        }

    def get_rotational_residents(self, unit_id: UUID, month: str) -> list[StaffMember]:
        ids = self._rotational_member_ids(unit_id, month)
        if not ids:
            return []
        return self.db.query(StaffMember).filter(StaffMember.id.in_(ids)).all()

    def get_rotational_resident_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        """Which of `ids` rotate into nurtured unit `unit_id` in `month`."""
        if not ids:
            return set()
        return self._rotational_member_ids(unit_id, month, ids)

    def get_nurturing_unit_resident_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        """Which of `ids` are residents active in `month` of a nurturing unit of nurtured unit `unit_id`: the
        division's other active residents units that aren't nurtured. Empty when `unit_id` isn't nurtured."""
        if not ids:
            return set()
        unit = self.db.query(Unit.division_id, Unit.is_nurtured).filter(Unit.id == unit_id).first()
        if not unit or not unit.is_nurtured:
            return set()
        nurturing_unit_ids = select(Unit.id).where(
            Unit.division_id == unit.division_id, Unit.id != unit_id, Unit.active.is_(True),
            Unit.is_nurtured.is_(False), Unit.mode == UnitMode.RESIDENTS,
        )
        residents = self.db.query(StaffMember).filter(
            StaffMember.id.in_(ids), StaffMember.staff_type == StaffType.RESIDENT,
            StaffMember.unit_id.in_(nurturing_unit_ids),
        )
        return {member.id for member in residents if is_active_in_month(member.active_since, member.archived_since, month)}

    def get_rotational_resident_by_user_id(self, user_id: UUID, unit_id: UUID, month: str) -> Optional[StaffMember]:
        """The user's resident record in another unit that rotates into nurtured unit `unit_id` in `month`, if any."""
        records = [
            member for member in self.db.query(StaffMember).filter(
                StaffMember.user_id == user_id, StaffMember.unit_id != unit_id, StaffMember.staff_type == StaffType.RESIDENT,
            )
            if is_active_in_month(member.active_since, member.archived_since, month)
        ]
        rotating_ids = self.get_rotational_resident_ids([member.id for member in records], unit_id, month)
        return next((member for member in records if member.id in rotating_ids), None)

    def get_rotated_out_units(self, unit_id: UUID, month: str) -> dict[UUID, set[UUID]]:
        """The unit's own staff members whose rotation in effect in `month` is in another, nurtured unit, with the
        unit (or units) each one rotates into."""
        unit_by_rotation = {
            row.id: row.unit_id for row in self.db.query(StaffRotation.id, StaffRotation.unit_id)
            .join(Unit, Unit.id == StaffRotation.unit_id)
            .filter(
                Unit.id != unit_id, Unit.is_nurtured.is_(True), Unit.active.is_(True),
                Unit.division_id == StaffRotation.division_id,
                Unit.division_id == select(Unit.division_id).where(Unit.id == unit_id).scalar_subquery(),
            )
        }
        if not unit_by_rotation:
            return {}
        members = self.db.query(StaffMember.id, StaffMember.month_rotation).filter(StaffMember.unit_id == unit_id)
        units_by_member = {
            row.id: {
                unit_by_rotation[rotation_id] for rotation_id in rotation_ids_in_effect(row.month_rotation, month)
                if rotation_id in unit_by_rotation
            }
            for row in members
        }
        return {member_id: unit_ids for member_id, unit_ids in units_by_member.items() if unit_ids}

    def _attached_on_call_station_ids(self, unit_id: UUID) -> Optional[tuple[UUID, set[int]]]:
        """(division id, ids of the on-call stations attached to nurtured unit
        `unit_id`): those whose staff rotation is mapped to the unit, and those
        linked to one of the unit's stations (e.g. its ER station's ER1 and
        ER2). None when the unit isn't nurtured or nothing is attached."""
        unit = self.db.query(Unit.division_id, Unit.is_nurtured).filter(Unit.id == unit_id).first()
        if not unit or not unit.is_nurtured:
            return None
        nurtured = self._nurtured_rotations(unit_id)
        by_rotation = {
            row.id for row in self.db.query(OnCallStation.id).filter(
                OnCallStation.division_id == unit.division_id, OnCallStation.staff_rotation_id.in_(nurtured[1]),
            )
        } if nurtured is not None else set()
        linked = {
            row.on_call_station_id for row in self.db.query(OnCallStationMapping.on_call_station_id)
            .join(Station, Station.id == OnCallStationMapping.station_id)
            .filter(OnCallStationMapping.unit_id == unit_id, Station.is_deleted.is_(False))
        }
        station_ids = by_rotation | linked
        return (unit.division_id, station_ids) if station_ids else None

    def _attached_on_call_member_ids(self, unit_id: UUID, month: str) -> set[UUID]:
        """The division's other units' staff members on call in `month` in an
        on-call station attached to nurtured unit `unit_id` (see
        _attached_on_call_station_ids), by each unit's latest roster."""
        attached = self._attached_on_call_station_ids(unit_id)
        if attached is None:
            return set()
        division_id, station_ids = attached
        shifts_repository = OnCallShiftRepository(self.db)
        other_unit_ids = [
            row.id for row in self.db.query(Unit.id).filter(Unit.division_id == division_id, Unit.id != unit_id)
        ]
        return staff_on_call_in_stations(
            [shift.station_assignments for other in other_unit_ids for shift in shifts_repository.get_by_month(other, month)],
            station_ids,
        )

    def get_attached_on_call_residents(self, unit_id: UUID, month: str) -> list[StaffMember]:
        ids = self._attached_on_call_member_ids(unit_id, month)
        if not ids:
            return []
        return self.db.query(StaffMember).filter(StaffMember.id.in_(ids)).all()

    def get_attached_on_call_external_physicians(self, unit_id: UUID, month: str) -> list[ExternalOnCallPhysician]:
        """The division's other units' external physicians on call in `month` in an on-call station attached to
        nurtured unit `unit_id` (see _attached_on_call_station_ids), archived ones included."""
        ids = self._attached_on_call_member_ids(unit_id, month)
        if not ids:
            return []
        return (
            self.db.query(ExternalOnCallPhysician)
            .filter(ExternalOnCallPhysician.id.in_(ids), ExternalOnCallPhysician.unit_id != unit_id)
            .order_by(ExternalOnCallPhysician.name)
            .all()
        )

    def get_attached_on_call_resident_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        """Which of `ids` are on call in `month` in an on-call station attached to nurtured unit `unit_id`."""
        if not ids:
            return set()
        return set(ids) & self._attached_on_call_member_ids(unit_id, month)

    def _pulled_member_ids(self, unit_id: UUID, month: str) -> set[UUID]:
        """The other units' staff members nurtured unit `unit_id`'s stations may hold in `month` by pulling them: those
        in a connected station in any published schedule of the month, and those the unit's own schedules already pulled
        (their unit may have changed or unpublished its schedule since)."""
        rows = (
            self.db.query(StationVersion.station_id, StationVersion.pulled_station_ids)
            .join(Station, Station.id == StationVersion.station_id)
            .filter(Station.unit_id == unit_id, StationVersion.pull_from_units.is_(True))
            .all()
        )
        if not rows:
            return set()
        pulling_ids = {row.station_id for row in rows}
        connected_ids = {station_id for row in rows for station_id in row.pulled_station_ids}
        assigned = (
            self.db.query(ScheduleAssignment.staff_member_id)
            .join(ScheduleStation, ScheduleStation.id == ScheduleAssignment.schedule_station_id)
            .join(ScheduleVersion, ScheduleVersion.id == ScheduleStation.schedule_version_id)
            .join(StaffMember, StaffMember.id == ScheduleAssignment.staff_member_id)
            .filter(
                ScheduleVersion.month == month, StaffMember.unit_id != unit_id,
                or_(
                    and_(ScheduleStation.station_id.in_(connected_ids), ScheduleVersion.is_published.is_(True)),
                    ScheduleStation.station_id.in_(pulling_ids),
                ),
            )
            .distinct()
            .all()
        )
        return {row.staff_member_id for row in assigned}

    def get_pulled_members(self, unit_id: UUID, month: str) -> list[StaffMember]:
        ids = self._pulled_member_ids(unit_id, month)
        return self.get_by_ids(ids) if ids else []

    def get_pulled_member_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        """Which of `ids` nurtured unit `unit_id`'s stations may hold in `month` by pulling them from their unit."""
        return set(ids) & self._pulled_member_ids(unit_id, month) if ids else set()

    def get_by_user_id(self, user_id: UUID, unit_id: UUID) -> list[StaffMember]:
        """The unit's staff records linked to the user, of any staff type: one moved between residents and
        non-resident staff has a record per period."""
        return self.db.query(StaffMember).filter(StaffMember.user_id == user_id, StaffMember.unit_id == unit_id).all()

    def get_resident_by_user_id(self, user_id: UUID, unit_id: UUID):
        """The unit's resident linked to the user. One who was moved to non-resident staff and back has a record per
        period: the one still active wins, then the latest."""
        return self.db.query(StaffMember).filter(
            StaffMember.user_id == user_id, StaffMember.unit_id == unit_id, StaffMember.staff_type == StaffType.RESIDENT,
        ).order_by(StaffMember.archived_since.desc().nulls_first(), StaffMember.active_since.desc()).first()

    def create(self, staff_data: StaffCreate):
        db_staff = StaffMember(**staff_data.model_dump())
        self.db.add(db_staff)
        self.db.commit()
        return db_staff

    def update(self, member_id: UUID, unit_id: UUID, data: dict):
        obj = self.db.query(StaffMember).filter(StaffMember.id == member_id, StaffMember.unit_id == unit_id).first()
        if obj:
            for key, value in data.items():
                if hasattr(obj, key):
                    setattr(obj, key, value)
            self.db.commit()
            return obj
        return None

    def get_by_ids(self, member_ids: Iterable[UUID]) -> list[StaffMember]:
        return self.db.query(StaffMember).filter(StaffMember.id.in_(list(member_ids))).all()

    def set_preferred_on_call_stations(self, month: str, station_ids_by_member: dict[UUID, list[int]]) -> None:
        """Sets the month's list of each member, their other months kept, all at once. The rows are locked and reread,
        so a change to another month saved meanwhile isn't lost."""
        members = (
            self.db.query(StaffMember)
            .filter(StaffMember.id.in_(list(station_ids_by_member)))
            .order_by(StaffMember.id)
            .populate_existing()
            .with_for_update()
            .all()
        )
        for member in members:
            member.month_preferred_on_call_stations = {
                **(member.month_preferred_on_call_stations or {}), month: station_ids_by_member[member.id],
            }
        self.db.commit()

    def set_preferred_on_call_shift_count(self, month: str, shift_count_by_member: dict[UUID, Optional[int]]) -> None:
        """Sets (or, with None, clears) the month's number of each member, their other months kept, all at once —
        locked and reread like set_preferred_on_call_stations."""
        members = (
            self.db.query(StaffMember)
            .filter(StaffMember.id.in_(list(shift_count_by_member)))
            .order_by(StaffMember.id)
            .populate_existing()
            .with_for_update()
            .all()
        )
        for member in members:
            counts = {**(member.month_preferred_on_call_shift_count or {})}
            if shift_count_by_member[member.id] is None:
                counts.pop(month, None)
            else:
                counts[month] = shift_count_by_member[member.id]
            member.month_preferred_on_call_shift_count = counts
        self.db.commit()

    def delete(self, member_id: UUID, unit_id: UUID):
        obj = self.db.query(StaffMember).filter(StaffMember.id == member_id, StaffMember.unit_id == unit_id).first()
        if not obj:
            return None
        name = obj.name
        self.db.delete(obj)
        self.db.commit()
        return name
