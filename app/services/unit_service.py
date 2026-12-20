import logging
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from app.context import get_current_user_label
from app.models.models import Unit, UnitMode
from app.repositories.unit_repository import UnitRepository
from app.schemas.schemas import UnitSettingsResponse, UnitSettingsWrite

logger = logging.getLogger(__name__)


class UnitSettingsError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


class UnitNameConflictError(UnitSettingsError):
    """Another unit of the division has this name."""


class UnitService:
    def __init__(self, repository: UnitRepository):
        self.repository = repository

    def get_active_resident_mode_unit_ids(self, division_id: UUID) -> list[UUID]:
        """The division's active residents units — whose data the on-call pages load in one request."""
        unit_ids = self.repository.get_division_unit_ids(division_id, active=True, mode=UnitMode.RESIDENTS)
        logger.info("Resolved %d active resident units (division_id=%s)", len(unit_ids), division_id)
        return unit_ids

    def get_nurtured_by_unit(self, division_id: UUID) -> dict[UUID, bool]:
        """Whether each of the division's units is nurtured."""
        return self.repository.get_nurtured_by_unit(division_id)

    def get_active_nurtured_unit_ids(self, division_id: UUID) -> set[UUID]:
        return self.repository.get_active_nurtured_unit_ids(division_id)

    def get_private_schedule_units(self, division_id: UUID) -> dict[UUID, set[UUID]]:
        """The division's units in privacy mode -> the units permitted to view their daily schedule."""
        return self.repository.get_private_schedule_units(division_id)

    def get_settings(self, unit_id: UUID) -> UnitSettingsResponse:
        return self._to_settings_response(self._get_unit_or_raise(unit_id))

    def update_settings(self, unit_id: UUID, data: UnitSettingsWrite) -> UnitSettingsResponse:
        unit = self._get_unit_or_raise(unit_id)
        permitted_unit_ids = set(data.permitted_unit_ids)
        self._validate_settings(unit, data, permitted_unit_ids)
        unit.name = data.name
        unit.on_call_color = data.on_call_color
        unit.min_rotational_residents = data.min_rotational_residents
        unit.is_schedule_private = data.is_schedule_private
        try:
            self.repository.replace_permitted_units(unit_id, permitted_unit_ids)
            self.repository.db.commit()
        except IntegrityError as e:
            self.repository.db.rollback()
            raise UnitNameConflictError("unit_duplicate_name", "A unit with this name already exists") from e
        logger.info(
            "Updated unit settings (unit_id=%s, is_schedule_private=%s, permitted_units=%d) by %s",
            unit_id, data.is_schedule_private, len(permitted_unit_ids), get_current_user_label(),
        )
        return self._to_settings_response(unit)

    def _get_unit_or_raise(self, unit_id: UUID) -> Unit:
        unit = self.repository.get_by_id(unit_id)
        if not unit:
            raise ValueError("Unit not found")
        return unit

    def _validate_settings(self, unit: Unit, data: UnitSettingsWrite, permitted_unit_ids: set[UUID]) -> None:
        if unit.is_nurtured and (data.is_schedule_private or permitted_unit_ids):
            raise UnitSettingsError("unit_privacy_not_supported", "A nurtured unit can't use privacy mode")
        if not unit.is_nurtured and data.min_rotational_residents is not None:
            raise UnitSettingsError(
                "unit_min_residents_not_supported", "Only a nurtured unit has a minimum of rotating residents",
            )
        if permitted_unit_ids - (self.repository.get_active_regular_unit_ids(unit.division_id) - {unit.id}):
            raise UnitSettingsError(
                "unit_invalid_permitted_units", "Permitted units must be other active regular units of the division",
            )

    def _to_settings_response(self, unit: Unit) -> UnitSettingsResponse:
        return UnitSettingsResponse(
            unit_id=unit.id,
            is_nurtured=unit.is_nurtured,
            name=unit.name,
            on_call_color=unit.on_call_color,
            min_rotational_residents=unit.min_rotational_residents,
            is_schedule_private=unit.is_schedule_private,
            permitted_unit_ids=self.repository.get_permitted_unit_ids(unit.id),
        )

    def get_unit_details(self, unit_id: UUID):
        unit = self.repository.get_by_id(unit_id)
        if not unit:
            return None
        
        unit_name = unit.name
        division_name = unit.division.name if unit.division else None
        hospital_name = unit.division.account.hospital_name if unit.division and unit.division.account else None
        account_id = unit.division.account_id if unit.division else None

        return {
            "unit_id": unit.id,
            "unit_name": unit_name,
            "division_id": unit.division_id,
            "division_name": division_name,
            "hospital_name": hospital_name,
            "account_id": account_id,
            "is_nurtured": unit.is_nurtured,
        }
