from typing import Optional
from uuid import UUID

from app.schemas.schemas import UserCreate, UserResponse, UserRole, UserUpdate
from app.services.authorization_service import AuthorizationError, AuthorizationService
from app.services.unit_service import UnitService

# The roles a unit admin may give the users they add to their unit.
UNIT_ADMIN_GRANTABLE_ROLES = {UserRole.user, UserRole.unit_admin}


class UserAccessService:
    """Who may list, create, update and delete users."""

    def __init__(self, authz: AuthorizationService, unit_service: UnitService):
        self.authz = authz
        self.unit_service = unit_service

    def authorize_list(self, actor: UserResponse, division_id: UUID) -> None:
        self.authz.require_admin_role(actor)
        self.authz.authorize_division(actor, division_id)

    def authorize_create(self, actor: UserResponse, data: UserCreate) -> None:
        """Unit admins add users to their own unit only (from the staff and external on-call pages)."""
        self.authz.require_admin_role(actor)
        self._authorize_placement(actor, data.division_id, data.unit_id)
        self._authorize_role(actor, data.role)
        if actor.role == UserRole.unit_admin:
            if data.unit_id is None or data.unit_id != actor.unit_id:
                raise AuthorizationError("You can only add users to your own unit")
            if data.role not in UNIT_ADMIN_GRANTABLE_ROLES:
                raise AuthorizationError("You can't grant this role")

    def authorize_update(self, actor: UserResponse, target: UserResponse, changes: UserUpdate) -> None:
        self.authorize_delete(actor, target)
        fields = changes.model_fields_set
        if changes.role is not None:
            self._authorize_role(actor, changes.role)
        if fields & {"division_id", "unit_id"}:
            self._authorize_placement(
                actor,
                changes.division_id if "division_id" in fields else target.division_id,
                changes.unit_id if "unit_id" in fields else target.unit_id,
            )

    def authorize_delete(self, actor: UserResponse, target: UserResponse) -> None:
        self.authz.require_division_admin_role(actor)
        division_id = self.authz.user_division_id(target)
        if not division_id:
            raise AuthorizationError("The user is not associated with a division")
        self.authz.authorize_division(actor, division_id)
        self._authorize_role(actor, target.role)

    def _authorize_role(self, actor: UserResponse, role: UserRole) -> None:
        if role == UserRole.owner and actor.role != UserRole.owner:
            raise AuthorizationError("Only an owner can manage owners")

    def _authorize_placement(self, actor: UserResponse, division_id: Optional[UUID], unit_id: Optional[UUID]) -> None:
        """The division is in the actor's scope, and the unit (if any) is in that division."""
        unit = self.unit_service.get_unit_details(unit_id) if unit_id else None
        if unit_id and (not unit or (division_id and unit["division_id"] != division_id)):
            raise AuthorizationError("This unit is not in the user's division")
        target_division_id = division_id or (unit["division_id"] if unit else None)
        if not target_division_id:
            raise AuthorizationError("The user is not associated with a division")
        self.authz.authorize_division(actor, target_division_id)
