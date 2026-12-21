from uuid import UUID

from sqlalchemy.orm import Session, joinedload

from app.models.models import Division, Unit, UnitMode, UnitSchedulePermission


class UnitRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, unit_id: UUID):
        return (
            self.db.query(Unit)
            .options(joinedload(Unit.division).joinedload(Division.account))
            .filter(Unit.id == unit_id)
            .first()
        )

    def get_nurtured_by_unit(self, division_id: UUID) -> dict[UUID, bool]:
        """Whether each of the division's units is nurtured."""
        rows = self.db.query(Unit.id, Unit.is_nurtured).filter(Unit.division_id == division_id).all()
        return {row.id: row.is_nurtured for row in rows}

    def get_division_unit_ids(self, division_id: UUID, active: bool, mode: UnitMode) -> list[UUID]:
        """The division's units matching the given active flag and mode, by name."""
        rows = (
            self.db.query(Unit.id)
            .filter(Unit.division_id == division_id, Unit.active.is_(active), Unit.mode == mode)
            .order_by(Unit.name)
            .all()
        )
        return [row.id for row in rows]

    def get_active_regular_unit_ids(self, division_id: UUID) -> set[UUID]:
        """The division's active units that aren't nurtured, of every mode."""
        rows = (
            self.db.query(Unit.id)
            .filter(Unit.division_id == division_id, Unit.active.is_(True), Unit.is_nurtured.is_(False))
            .all()
        )
        return {row.id for row in rows}

    def get_active_nurtured_unit_ids(self, division_id: UUID) -> set[UUID]:
        rows = (
            self.db.query(Unit.id)
            .filter(Unit.division_id == division_id, Unit.active.is_(True), Unit.is_nurtured.is_(True))
            .all()
        )
        return {row.id for row in rows}

    def get_private_schedule_units(self, division_id: UUID) -> dict[UUID, set[UUID]]:
        """The division's regular (not nurtured) units in privacy mode -> the units permitted to view their daily
        schedule."""
        rows = (
            self.db.query(Unit.id, UnitSchedulePermission.permitted_unit_id)
            .outerjoin(UnitSchedulePermission, UnitSchedulePermission.unit_id == Unit.id)
            .filter(Unit.division_id == division_id, Unit.is_schedule_private.is_(True), Unit.is_nurtured.is_(False))
            .all()
        )
        permitted_by_unit: dict[UUID, set[UUID]] = {}
        for row in rows:
            permitted = permitted_by_unit.setdefault(row.id, set())
            if row.permitted_unit_id is not None:
                permitted.add(row.permitted_unit_id)
        return permitted_by_unit

    def get_permitted_unit_ids(self, unit_id: UUID) -> list[UUID]:
        """The active regular units permitted to view the unit's daily schedule, by name (the nurtured ones always may)."""
        rows = (
            self.db.query(Unit.id)
            .join(UnitSchedulePermission, UnitSchedulePermission.permitted_unit_id == Unit.id)
            .filter(UnitSchedulePermission.unit_id == unit_id, Unit.active.is_(True), Unit.is_nurtured.is_(False))
            .order_by(Unit.name)
            .all()
        )
        return [row.id for row in rows]

    def replace_permitted_units(self, unit_id: UUID, permitted_unit_ids: set[UUID]) -> None:
        """Doesn't commit: saved together with the unit's other settings."""
        self.db.query(UnitSchedulePermission).filter(UnitSchedulePermission.unit_id == unit_id).delete()
        self.db.add_all(
            UnitSchedulePermission(unit_id=unit_id, permitted_unit_id=permitted_id) for permitted_id in permitted_unit_ids
        )
