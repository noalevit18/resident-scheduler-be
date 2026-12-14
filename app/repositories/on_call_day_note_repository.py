from datetime import date
from uuid import UUID

from sqlalchemy.orm import Query, Session

from app.models.models import OnCallDayNote


class OnCallDayNoteRepository:
    """The notes on days of an on-call roster: the division's (`unit_id` None) or, when on-call is handled per unit,
    a unit's. Not versioned: a month's notes are replaced as a whole on every save."""

    def __init__(self, db: Session):
        self.db = db

    # `start`..`end` is half-open: `end` is the next month's first day.

    def _month_query(self, division_id: UUID, unit_id: UUID | None, start: date, end: date) -> Query:
        unit_filter = OnCallDayNote.unit_id.is_(None) if unit_id is None else OnCallDayNote.unit_id == unit_id
        return self.db.query(OnCallDayNote).filter(
            OnCallDayNote.division_id == division_id, unit_filter, OnCallDayNote.date >= start, OnCallDayNote.date < end,
        )

    def get_monthly_notes(self, division_id: UUID, unit_id: UUID | None, start: date, end: date) -> list[OnCallDayNote]:
        return self._month_query(division_id, unit_id, start, end).order_by(OnCallDayNote.date).all()

    def delete_month(self, division_id: UUID, unit_id: UUID | None, start: date, end: date) -> None:
        self._month_query(division_id, unit_id, start, end).delete(synchronize_session=False)

    def add_all(self, rows: list[OnCallDayNote]) -> None:
        self.db.add_all(rows)
