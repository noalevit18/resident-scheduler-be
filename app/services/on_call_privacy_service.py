import logging
from collections import Counter
from uuid import UUID

from app.schemas.schemas import (
    MonthlyOnCallShiftsResponse,
    OnCallSchedulingScope,
    OnCallShiftResponse,
    UserResponse,
    UserRole,
)
from app.services.authorization_service import AuthorizationError
from app.services.on_call_settings_service import OnCallSettingsService
from app.services.unit_service import UnitService

logger = logging.getLogger(__name__)


class OnCallPrivacyService:
    """Hides units' on-call rosters from the division's other units when on-call is handled per unit and its
    `units_can_view_each_other` setting is off. Only for what read endpoints return: saves and validation work on the
    full rosters."""

    def __init__(self, settings_service: OnCallSettingsService, unit_service: UnitService):
        self.settings_service = settings_service
        self.unit_service = unit_service

    def _hidden_units(self, user: UserResponse, division_id: UUID) -> set[UUID]:
        """The division's units hidden from `user`.

        Nothing is hidden when on-call is handled for the whole division, or units may view each other, nor from
        division admins and owners, nor from a nurtured unit's users (its residents come from every unit). Otherwise
        every unit but the user's own is hidden, nurtured ones included."""
        if user.role not in (UserRole.user, UserRole.unit_admin):
            return set()
        settings = self.settings_service.get_general_settings(division_id)
        if settings.scheduling_scope != OnCallSchedulingScope.UNIT or settings.units_can_view_each_other:
            return set()
        nurtured_by_unit = self.unit_service.get_nurtured_by_unit(division_id)
        if user.unit_id is not None and nurtured_by_unit.get(user.unit_id):
            return set()
        return {unit_id for unit_id in nurtured_by_unit if unit_id != user.unit_id}

    def require_visible(self, user: UserResponse, unit_id: UUID, division_id: UUID) -> None:
        if unit_id in self._hidden_units(user, division_id):
            raise AuthorizationError("Units can't view each other's on-call in this division")

    def filter_rosters(
        self, user: UserResponse, division_id: UUID, month: str, rosters: dict[UUID, MonthlyOnCallShiftsResponse],
    ) -> dict[UUID, MonthlyOnCallShiftsResponse]:
        """The rosters (by unit) as `user` may see them: a hidden unit's assignments are only counted, per station."""
        hidden = self._hidden_units(user, division_id) & rosters.keys()
        if not hidden:
            return rosters

        def filter_shift(shift: OnCallShiftResponse) -> OnCallShiftResponse:
            return shift.model_copy(update={
                "station_assignments": {},
                "submitted_assignments": {},
                "hidden_assignments": dict(Counter(shift.station_assignments.values())),
            })

        logger.info(
            "Filtered %d hidden units' on-call rosters (division_id=%s, month=%s, role=%s)",
            len(hidden), division_id, month, user.role.value,
        )
        return {
            unit_id: (
                roster.model_copy(update={"shifts": [filter_shift(shift) for shift in roster.shifts]})
                if unit_id in hidden else roster
            )
            for unit_id, roster in rosters.items()
        }
