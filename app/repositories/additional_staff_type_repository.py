from datetime import date
from typing import Optional
from uuid import UUID

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.models import AdditionalStaffType, StaffMember, Station
from app.repositories.station_repository import StationRepository, version_in_effect


class AdditionalStaffTypeRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_all(self, unit_id: UUID) -> list[AdditionalStaffType]:
        """The unit's types, deleted ones included, by name."""
        return (
            self.db.query(AdditionalStaffType).filter(AdditionalStaffType.unit_id == unit_id)
            .order_by(AdditionalStaffType.name, AdditionalStaffType.id).all()
        )

    def get_active(self, type_id: int, unit_id: UUID) -> Optional[AdditionalStaffType]:
        return self.db.query(AdditionalStaffType).filter(
            AdditionalStaffType.id == type_id, AdditionalStaffType.unit_id == unit_id,
            AdditionalStaffType.is_deleted.is_(False),
        ).first()

    def find_active_by_name(self, name: str, unit_id: UUID) -> Optional[AdditionalStaffType]:
        return self.db.query(AdditionalStaffType).filter(
            AdditionalStaffType.unit_id == unit_id, AdditionalStaffType.is_deleted.is_(False),
            func.lower(AdditionalStaffType.name) == func.lower(name),
        ).first()

    def is_in_use(self, type_id: int, unit_id: UUID, today: date) -> bool:
        """Whether a staff member active this month or later has the type, or a station is assigned to it now or will be."""
        has_staff = self.db.query(StaffMember.id).filter(
            StaffMember.unit_id == unit_id, StaffMember.additional_staff_type_id == type_id,
            or_(StaffMember.archived_since.is_(None), StaffMember.archived_since > today.strftime("%Y-%m")),
        ).first()
        if has_staff:
            return True
        station_ids = [
            row.id for row in self.db.query(Station.id).filter(Station.unit_id == unit_id, Station.is_deleted.is_(False))
        ]
        for versions in StationRepository(self.db).get_versions(station_ids).values():
            current = version_in_effect(versions, today)
            relevant = [v for v in versions if v.effective_from > today] + ([current] if current else [])
            if any(
                v.additional_staff_type_id == type_id
                or any(ref.get("additional_staff_type_id") == type_id for ref in v.extra_assignee_types or [])
                for v in relevant
            ):
                return True
        return False

    def create(self, unit_id: UUID, name: str) -> AdditionalStaffType:
        staff_type = AdditionalStaffType(unit_id=unit_id, name=name, is_deleted=False)
        self.db.add(staff_type)
        self.db.commit()
        return staff_type

    def rename(self, staff_type: AdditionalStaffType, name: str) -> AdditionalStaffType:
        staff_type.name = name
        self.db.commit()
        return staff_type

    def soft_delete(self, staff_type: AdditionalStaffType) -> None:
        staff_type.is_deleted = True
        self.db.commit()
