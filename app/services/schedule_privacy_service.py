from uuid import UUID

from app.schemas.schemas import UserResponse
from app.services.authorization_service import DIVISION_ADMIN_ROLES, AuthorizationError
from app.services.unit_service import UnitService


class SchedulePrivacyService:
    """Units' privacy mode: hides a unit's daily schedule and constraints from the division's other units, except the
    nurtured units and the ones it permits. On-call has its own setting (see OnCallPrivacyService)."""

    def __init__(self, unit_service: UnitService):
        self.unit_service = unit_service

    def get_hidden_unit_ids(self, user: UserResponse, division_id: UUID) -> set[UUID]:
        """The division's units whose daily schedule is hidden from `user`. Nothing is hidden from division admins,
        owners and the users of a nurtured unit, whose residents come from the other units; for the same reason, a
        nurtured unit is never hidden."""
        if user.role in DIVISION_ADMIN_ROLES:
            return set()
        private_units = self.unit_service.get_private_schedule_units(division_id)
        if not private_units:
            return set()
        if user.unit_id is not None and self.unit_service.get_nurtured_by_unit(division_id).get(user.unit_id):
            return set()
        return {
            unit_id for unit_id, permitted in private_units.items()
            if unit_id != user.unit_id and user.unit_id not in permitted
        }

    def require_visible(self, user: UserResponse, unit_id: UUID) -> None:
        unit = self.unit_service.get_unit_details(unit_id)
        if unit is not None and unit_id in self.get_hidden_unit_ids(user, unit["division_id"]):
            raise AuthorizationError("This unit's daily schedule is private")
