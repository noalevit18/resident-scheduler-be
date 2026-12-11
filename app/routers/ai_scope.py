from uuid import UUID

from fastapi import HTTPException, status

from app.services.authorization_service import AuthorizationService
from app.services.llm.tools import SchedulingScope
from app.services.unit_service import UnitService


def authorized_ai_scope(
    unit_id: UUID, current_user: dict, authz: AuthorizationService, unit_service: UnitService,
) -> tuple[SchedulingScope, UUID]:
    """AI features read a whole unit's data, so they are admin-only, with the
    same unit scope as editing that unit's constraints and on-call roster.
    Returns the scope and the acting user's id."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    unit = unit_service.get_unit_details(unit_id)
    if not unit:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unit not found")
    return SchedulingScope(unit_id=unit_id, division_id=unit["division_id"], account_id=unit["account_id"]), user.id
