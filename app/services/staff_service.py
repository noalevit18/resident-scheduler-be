import logging

from app.models.models import ExternalOnCallPhysician
from app.repositories.staff_repository import StaffRepository
from app.services.user_service import UserService
from app.schemas.schemas import StaffCreate
from app.context import get_current_user_label
from typing import Optional
from uuid import UUID

logger = logging.getLogger(__name__)


class StaffService:
    def __init__(self, repository: StaffRepository, user_service: UserService):
        self.repository = repository
        self.user_service = user_service

    def get_all_members(self, unit_id: UUID, month: Optional[str] = None):
        """The unit's own staff; with `month` ("YYYY-MM"), in a nurtured unit,
        plus the residents rotating into it that month and the other residents
        on call that month in an on-call station attached to it."""
        members = self.repository.get_all(unit_id)
        if month is None:
            return members
        rotational = self.repository.get_rotational_residents(unit_id, month)
        listed = {member.id for member in members} | {member.id for member in rotational}
        on_call = [m for m in self.repository.get_attached_on_call_residents(unit_id, month) if m.id not in listed]
        if rotational or on_call:
            logger.info(
                "Added %d rotational and %d attached on-call residents to the staff of unit_id=%s for month=%s",
                len(rotational), len(on_call), unit_id, month,
            )
        return members + rotational + on_call

    def get_attached_on_call_external_physicians(self, unit_id: UUID, month: str) -> list[ExternalOnCallPhysician]:
        """In a nurtured unit, the other units' external physicians on call in `month` in an on-call station
        attached to it: they work its schedule on those shifts' days, like the attached on-call residents."""
        return self.repository.get_attached_on_call_external_physicians(unit_id, month)

    def get_staff_member(self, member_id: UUID, unit_id: UUID):
        staff_member = self.repository.get_by_id(member_id, unit_id)
        if not staff_member:
            raise ValueError("Staff member not found")
        return staff_member

    def get_unit_member_ids(self, ids: list[UUID], unit_id: UUID, month: Optional[str] = None) -> set[UUID]:
        """Which of `ids` are the unit's staff; with `month`, residents rotating
        into it that month count too (nurtured units)."""
        member_ids = self.repository.get_existing_ids(ids, unit_id)
        if month is None:
            return member_ids
        others = [i for i in ids if i not in member_ids]
        return member_ids | self.repository.get_rotational_resident_ids(others, unit_id, month)

    def get_schedule_member_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        """Which of `ids` the unit's schedule may hold in `month`: its members
        (get_unit_member_ids) and, in a nurtured unit, the residents on call
        that month in an on-call station attached to it."""
        member_ids = self.get_unit_member_ids(ids, unit_id, month)
        others = [i for i in ids if i not in member_ids]
        return member_ids | self.repository.get_attached_on_call_resident_ids(others, unit_id, month)

    def is_logged_in_user_a_staff_member(self, unit_id: UUID, current_user: dict):
        user_id = self.user_service.get_logged_in_user_id(current_user)
        staff_member = self.repository.get_by_user_id(user_id, unit_id) if user_id else None
        if not staff_member:
            raise ValueError("Logged-in user has no staff member record in this unit")
        return staff_member

    def create_member(self, staff_data: StaffCreate):
        staff_member = self.repository.create(staff_data)
        logger.info("Created staff member %s (unit_id=%s) by %s", staff_member.name, staff_data.unit_id, get_current_user_label())
        return staff_member

    def update_member(self, member_id: UUID, unit_id: UUID, update_data: dict):
        staff_member = self.repository.update(member_id, unit_id, update_data)
        if not staff_member:
            raise ValueError("Staff member not found")
        logger.info(
            "Updated staff member %s (unit_id=%s, fields=%s) by %s",
            staff_member.name, unit_id, sorted(update_data.keys()), get_current_user_label(),
        )
        return staff_member

    def delete_staff(self, member_id: UUID, unit_id: UUID):
        name = self.repository.delete(member_id, unit_id)
        logger.info("Deleted staff member %s (unit_id=%s) by %s", name or member_id, unit_id, get_current_user_label())
        return True
