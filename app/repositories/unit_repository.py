from sqlalchemy.orm import Session, joinedload
from app.models.models import Unit, Division, UnitMode
from uuid import UUID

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
