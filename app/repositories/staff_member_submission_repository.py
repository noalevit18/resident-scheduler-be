from datetime import datetime, timezone
from typing import List
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.models import StaffMemberSubmission
from app.schemas.schemas import StaffMemberSubmissionEntry


class StaffMemberSubmissionRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_member_month(self, unit_id: UUID, staff_member_id: UUID, month: str):
        return self.db.query(StaffMemberSubmission).filter(
            StaffMemberSubmission.unit_id == unit_id,
            StaffMemberSubmission.staff_member_id == staff_member_id,
            StaffMemberSubmission.month == month,
        ).order_by(StaffMemberSubmission.date).all()

    def get_by_unit_month(self, unit_id: UUID, month: str):
        return self.db.query(StaffMemberSubmission).filter(
            StaffMemberSubmission.unit_id == unit_id,
            StaffMemberSubmission.month == month,
        ).all()

    def get_on_call_shifts(self, unit_id: UUID, month: str):
        """The unit+month's dated rows that carry a submitted on-call shift."""
        return self.db.query(StaffMemberSubmission).filter(
            StaffMemberSubmission.unit_id == unit_id,
            StaffMemberSubmission.month == month,
            StaffMemberSubmission.date.isnot(None),
            StaffMemberSubmission.on_call_station_id.isnot(None),
        ).order_by(StaffMemberSubmission.date).all()

    def get_submitted_staff_ids(self, unit_id: UUID, month: str):
        rows = self.db.query(StaffMemberSubmission.staff_member_id).filter(
            StaffMemberSubmission.unit_id == unit_id,
            StaffMemberSubmission.month == month,
        ).distinct().all()
        return {r[0] for r in rows}

    def has_member_submitted(self, unit_id: UUID, staff_member_id: UUID, month: str) -> bool:
        return self.db.query(StaffMemberSubmission.id).filter(
            StaffMemberSubmission.unit_id == unit_id,
            StaffMemberSubmission.staff_member_id == staff_member_id,
            StaffMemberSubmission.month == month,
        ).first() is not None

    def upsert_many(
        self, unit_id: UUID, staff_member_id: UUID, month: str, entries: List[StaffMemberSubmissionEntry],
        submitted_empty: bool = False,
    ):
        existing_rows = self.get_by_member_month(unit_id, staff_member_id, month)
        rows_by_date = {row.date: row for row in existing_rows if row.date is not None}
        comment_row = next((row for row in existing_rows if row.date is None), None)

        seen_dates = set()
        results = []
        for entry in entries:
            if entry.date is None:
                comment_text = entry.comment or None
                if comment_row:
                    comment_row.comment = comment_text
                    results.append(comment_row)
                elif comment_text:
                    comment_row = StaffMemberSubmission(
                        unit_id=unit_id, staff_member_id=staff_member_id, month=month,
                        date=None, constraint_type_id=None, comment=comment_text,
                    )
                    self.db.add(comment_row)
                    results.append(comment_row)
                continue

            seen_dates.add(entry.date)
            row = rows_by_date.get(entry.date)
            if row:
                # Full-row replace each call.
                row.constraint_type_id = entry.constraint_type_id
                row.on_call_station_id = entry.on_call_station_id
                row.comment = entry.comment or None
                row.rank = entry.rank
            else:
                row = StaffMemberSubmission(
                    unit_id=unit_id, staff_member_id=staff_member_id, month=month,
                    date=entry.date, constraint_type_id=entry.constraint_type_id,
                    on_call_station_id=entry.on_call_station_id, comment=entry.comment or None, rank=entry.rank,
                )
                self.db.add(row)
                rows_by_date[entry.date] = row
            results.append(row)

        for date_key, row in rows_by_date.items():
            if date_key in seen_dates:
                continue
            self.db.delete(row)
            if row in results:
                results.remove(row)

        # Every call leaves at least the general-comment row (date IS NULL) behind.
        # That marks that this member submitted the form for this month, even if all the dates are empty.
        if comment_row is None:
            comment_row = StaffMemberSubmission(
                unit_id=unit_id, staff_member_id=staff_member_id, month=month,
                date=None, constraint_type_id=None, comment=None,
            )
            self.db.add(comment_row)
        comment_row.submitted_empty = submitted_empty
        if comment_row not in results:
            results.append(comment_row)

        now = datetime.now(timezone.utc)
        for row in results:
            row.updated_at = now

        self.db.commit()
        return results
