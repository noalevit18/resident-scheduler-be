import logging
from datetime import date
from typing import Optional
from uuid import UUID

from app.context import get_current_user_label
from app.models.models import AdditionalStaffType
from app.repositories.additional_staff_type_repository import AdditionalStaffTypeRepository

logger = logging.getLogger(__name__)


class AdditionalStaffTypeError(Exception):
    """A change to a unit's staff types that isn't allowed (409)."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


class AdditionalStaffTypeService:
    """The kinds of non-resident staff a unit defines for itself, beside the built-in ones."""

    def __init__(self, repository: AdditionalStaffTypeRepository):
        self.repository = repository

    def get_all(self, unit_id: UUID) -> list[AdditionalStaffType]:
        return self.repository.get_all(unit_id)

    def exists(self, type_id: int, unit_id: UUID) -> bool:
        """Whether the unit has the type and it isn't deleted."""
        return self.repository.get_active(type_id, unit_id) is not None

    def create(self, unit_id: UUID, name: str) -> AdditionalStaffType:
        self._check_name_is_free(name, unit_id)
        created = self.repository.create(unit_id, name)
        logger.info("Created additional staff type %s (id=%s, unit_id=%s) by %s", name, created.id, unit_id, get_current_user_label())
        return created

    def rename(self, type_id: int, unit_id: UUID, name: str) -> AdditionalStaffType:
        staff_type = self._get_or_raise(type_id, unit_id)
        self._check_name_is_free(name, unit_id, type_id)
        renamed = self.repository.rename(staff_type, name)
        logger.info("Renamed additional staff type id=%s to %s (unit_id=%s) by %s", type_id, name, unit_id, get_current_user_label())
        return renamed

    def delete(self, type_id: int, unit_id: UUID) -> None:
        staff_type = self._get_or_raise(type_id, unit_id)
        if self.repository.is_in_use(type_id, unit_id, date.today()):
            raise AdditionalStaffTypeError(
                "additional_staff_type_in_use", "The staff type still has active staff members or stations",
            )
        self.repository.soft_delete(staff_type)
        logger.info("Deleted additional staff type %s (id=%s, unit_id=%s) by %s", staff_type.name, type_id, unit_id, get_current_user_label())

    def _get_or_raise(self, type_id: int, unit_id: UUID) -> AdditionalStaffType:
        staff_type = self.repository.get_active(type_id, unit_id)
        if staff_type is None:
            raise ValueError("Additional staff type not found")
        return staff_type

    def _check_name_is_free(self, name: str, unit_id: UUID, own_id: Optional[int] = None) -> None:
        existing = self.repository.find_active_by_name(name, unit_id)
        if existing is not None and existing.id != own_id:
            raise AdditionalStaffTypeError("additional_staff_type_name_taken", "The unit already has a staff type with this name")
