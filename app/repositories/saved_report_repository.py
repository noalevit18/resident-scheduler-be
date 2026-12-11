from typing import Any, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.models import SavedReport


class SavedReportRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_all(self, unit_id: UUID) -> list[SavedReport]:
        return self.db.query(SavedReport).filter(SavedReport.unit_id == unit_id).order_by(SavedReport.name).all()

    def get_by_id(self, report_id: int, unit_id: UUID) -> Optional[SavedReport]:
        return self.db.query(SavedReport).filter(SavedReport.id == report_id, SavedReport.unit_id == unit_id).first()

    def create(self, unit_id: UUID, name: str, spec: dict[str, Any], created_by: Optional[UUID]) -> SavedReport:
        obj = SavedReport(unit_id=unit_id, name=name, spec=spec, created_by=created_by)
        self.db.add(obj)
        self._commit()
        self.db.refresh(obj)
        return obj

    def update(self, obj: SavedReport, name: str, spec: dict[str, Any]) -> SavedReport:
        obj.name = name
        obj.spec = spec
        self._commit()
        self.db.refresh(obj)
        return obj

    def delete(self, obj: SavedReport) -> None:
        self.db.delete(obj)
        self._commit()

    def _commit(self) -> None:
        """Rolls back on failure so the session stays usable."""
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
