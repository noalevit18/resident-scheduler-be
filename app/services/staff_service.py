import logging

from app.models.models import ExternalOnCallPhysician, StaffMember, StaffType
from app.repositories.staff_repository import StaffRepository, is_active_in_month
from app.services.additional_staff_type_service import AdditionalStaffTypeService
from app.services.user_service import UserService
from app.schemas.schemas import StaffCreate
from app.context import get_current_user_label
from typing import Optional
from uuid import UUID

logger = logging.getLogger(__name__)


class StaffTypeError(Exception):
    """A staff type change that isn't allowed (400)."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


class StaffService:
    def __init__(
        self, repository: StaffRepository, user_service: UserService, additional_type_service: AdditionalStaffTypeService,
    ):
        self.repository = repository
        self.additional_type_service = additional_type_service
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

    def get_residents(self, unit_id: UUID) -> list[StaffMember]:
        """The unit's own residents: the staff who take on-call shifts and submit on-call constraints."""
        return [member for member in self.repository.get_all(unit_id) if member.staff_type == StaffType.RESIDENT]

    def get_rotational_residents(self, unit_id: UUID, month: str) -> list[StaffMember]:
        """In a nurtured unit, the other units' residents rotating into it in `month`, active that month."""
        return [
            member for member in self.repository.get_rotational_residents(unit_id, month)
            if member.staff_type == StaffType.RESIDENT
            and is_active_in_month(member.active_since, member.archived_since, month)
        ]

    def get_rotated_out_ids(self, unit_id: UUID, month: str) -> set[UUID]:
        """The unit's own staff members who work in a nurtured unit in `month`, by their rotation."""
        return set(self.get_rotated_out_units(unit_id, month))

    def get_rotated_out_units(self, unit_id: UUID, month: str) -> dict[UUID, set[UUID]]:
        """The staff members of get_rotated_out_ids, with the nurtured units each one works in."""
        return self.repository.get_rotated_out_units(unit_id, month)

    def is_rotated_out(self, member: StaffMember, month: str) -> bool:
        """Whether a unit's resident works in a nurtured unit instead of their own in `month`."""
        return (
            member.staff_type == StaffType.RESIDENT
            and is_active_in_month(member.active_since, member.archived_since, month)
            and member.id in self.get_rotated_out_ids(member.unit_id, month)
        )

    def get_attached_on_call_external_physicians(self, unit_id: UUID, month: str) -> list[ExternalOnCallPhysician]:
        """In a nurtured unit, the other units' external physicians on call in `month` in an on-call station
        attached to it: they work its schedule on those shifts' days, like the attached on-call residents."""
        return self.repository.get_attached_on_call_external_physicians(unit_id, month)

    def get_pulled_members(self, unit_id: UUID, month: str) -> list[StaffMember]:
        """The other units' staff members a nurtured unit's schedule may hold in `month` because its stations pull them
        from their units' schedules."""
        return self.repository.get_pulled_members(unit_id, month)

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
        that month in an on-call station attached to it, any active resident
        of its nurturing units (an admin may place them by hand) and those its
        stations pull from other units' schedules."""
        member_ids = self.get_unit_member_ids(ids, unit_id, month)
        others = [i for i in ids if i not in member_ids]
        member_ids |= self.repository.get_attached_on_call_resident_ids(others, unit_id, month)
        others = [i for i in others if i not in member_ids]
        member_ids |= self.repository.get_nurturing_unit_resident_ids(others, unit_id, month)
        others = [i for i in others if i not in member_ids]
        return member_ids | self.repository.get_pulled_member_ids(others, unit_id, month)

    def is_logged_in_user_a_staff_member(self, unit_id: UUID, current_user: dict):
        """The logged-in user's resident record in the unit (only residents submit on-call constraints)."""
        user_id = self.user_service.get_logged_in_user_id(current_user)
        staff_member = self.repository.get_resident_by_user_id(user_id, unit_id) if user_id else None
        if not staff_member:
            raise ValueError("Logged-in user has no staff member record in this unit")
        return staff_member

    def find_logged_in_member(self, unit_id: UUID, month: str, current_user: dict) -> Optional[StaffMember]:
        """The logged-in user's own staff record in the unit, of any staff type: the one covering `month` when they were
        moved between residents and non-resident staff, else the latest."""
        user_id = self.user_service.get_logged_in_user_id(current_user)
        if not user_id:
            return None
        return max(
            self.repository.get_by_user_id(user_id, unit_id),
            key=lambda member: (
                is_active_in_month(member.active_since, member.archived_since, month),
                member.archived_since is None, member.archived_since or "", member.active_since or "",
            ),
            default=None,
        )

    def find_logged_in_rotational_resident(
        self, unit_id: UUID, month: str, current_user: dict,
    ) -> Optional[StaffMember]:
        """The logged-in user's resident record of another unit, when it rotates into nurtured unit `unit_id` in `month`."""
        user_id = self.user_service.get_logged_in_user_id(current_user)
        return self.repository.get_rotational_resident_by_user_id(user_id, unit_id, month) if user_id else None

    def _check_additional_type(self, staff_type: StaffType, type_id: Optional[int], unit_id: UUID) -> None:
        """One of the unit's own staff types goes only with the type ADDITIONAL, and must be the unit's."""
        if type_id is None:
            return
        if staff_type != StaffType.ADDITIONAL:
            raise StaffTypeError("additional_staff_type_not_allowed", "Only additional staff can have one of the unit's own types")
        if not self.additional_type_service.exists(type_id, unit_id):
            raise StaffTypeError("additional_staff_type_not_found", "The staff type doesn't exist in this unit")

    def create_member(self, staff_data: StaffCreate):
        self._check_additional_type(StaffType(staff_data.staff_type), staff_data.additional_staff_type_id, staff_data.unit_id)
        staff_member = self.repository.create(staff_data)
        logger.info("Created staff member %s (unit_id=%s) by %s", staff_member.name, staff_data.unit_id, get_current_user_label())
        return staff_member

    def update_member(self, member_id: UUID, unit_id: UUID, update_data: dict):
        if "staff_type" in update_data:
            current = self.get_staff_member(member_id, unit_id)
            new_type = update_data["staff_type"]
            if new_type is None or (new_type == StaffType.RESIDENT) != (current.staff_type == StaffType.RESIDENT):
                raise StaffTypeError(
                    "staff_type_change_requires_move", "A resident becomes another staff type, or back, only by moving them",
                )
            update_data = {**update_data, "staff_type": StaffType(new_type)}
            if new_type != StaffType.ADDITIONAL:
                update_data.setdefault("additional_staff_type_id", None)
        if update_data.get("additional_staff_type_id") is not None:
            current = self.get_staff_member(member_id, unit_id)
            staff_type = update_data.get("staff_type", current.staff_type)
            # The type they already have may stay, even if it was deleted since.
            if staff_type != StaffType.ADDITIONAL or update_data["additional_staff_type_id"] != current.additional_staff_type_id:
                self._check_additional_type(staff_type, update_data["additional_staff_type_id"], unit_id)
        if "archived_since" in update_data:
            self._check_restorable(self.get_staff_member(member_id, unit_id), update_data["archived_since"])
        staff_member = self.repository.update(member_id, unit_id, update_data)
        if not staff_member:
            raise ValueError("Staff member not found")
        logger.info(
            "Updated staff member %s (unit_id=%s, fields=%s) by %s",
            staff_member.name, unit_id, sorted(update_data.keys()), get_current_user_label(),
        )
        return staff_member

    def get_inactive_ids(self, member_ids: set[UUID], month: str) -> set[UUID]:
        """Of these staff members (any type), those not active in `month`: archived by then, or not active yet."""
        if not member_ids:
            return set()
        return {
            member.id for member in self.repository.get_by_ids(member_ids)
            if not is_active_in_month(member.active_since, member.archived_since, month)
        }

    def get_members_by_ids(self, member_ids: set[UUID]) -> list[StaffMember]:
        """The staff members of these ids that exist, in any unit."""
        return self.repository.get_by_ids(member_ids) if member_ids else []

    def get_members_units(self, member_ids: set[UUID]) -> set[UUID]:
        """The units of these staff members; raises when one of them doesn't exist."""
        members = self.repository.get_by_ids(member_ids)
        if {member.id for member in members} != member_ids:
            raise ValueError("Staff member not found")
        return {member.unit_id for member in members}

    def set_preferred_on_call_stations(self, month: str, station_ids_by_member: dict[UUID, list[int]]) -> None:
        self.repository.set_preferred_on_call_stations(
            month, {member_id: sorted(set(station_ids)) for member_id, station_ids in station_ids_by_member.items()},
        )
        logger.info(
            "Set the preferred on-call stations of %d staff members (month=%s) by %s",
            len(station_ids_by_member), month, get_current_user_label(),
        )

    def set_preferred_on_call_shift_count(self, month: str, shift_count_by_member: dict[UUID, Optional[int]]) -> None:
        self.repository.set_preferred_on_call_shift_count(month, shift_count_by_member)
        logger.info(
            "Set the preferred number of on-call shifts of %d staff members (month=%s) by %s",
            len(shift_count_by_member), month, get_current_user_label(),
        )

    def _check_restorable(self, member: StaffMember, archived_since: Optional[str]) -> None:
        """Refuses to bring an archived member back (or archive them later) into months another record of the same
        person covers: moving someone archives one record and adds another, so restoring the first duplicates them."""
        current = member.archived_since
        if current is None or (archived_since is not None and archived_since <= current):
            return
        for other in self.repository.get_all(member.unit_id):
            same_person = other.name.strip() == member.name.strip() or (other.user_id and other.user_id == member.user_id)
            starts = max(other.active_since or "", current)
            regained = archived_since is None or starts < archived_since
            if other.id != member.id and same_person and regained and (other.archived_since is None or other.archived_since > starts):
                raise StaffTypeError(
                    "staff_member_already_active", "This person already has another active staff record in the unit",
                )

    def delete_staff(self, member_id: UUID, unit_id: UUID):
        name = self.repository.delete(member_id, unit_id)
        logger.info("Deleted staff member %s (unit_id=%s) by %s", name or member_id, unit_id, get_current_user_label())
        return True
