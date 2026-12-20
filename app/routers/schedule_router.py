import logging

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from uuid import UUID

from app.schemas.schemas import (
    MonthlyScheduleResponse, MonthlyScheduleUpdate, PulledAssignmentsResponse, ScheduleHistoryResponse,
)
from app.services.schedule_service import ScheduleService, ScheduleValidationError
from app.services.authorization_service import AuthorizationService
from app.services.schedule_privacy_service import SchedulePrivacyService
from app.services.schedule_pull_service import SchedulePullService
from app.repositories.on_call_shift_repository import MONTH_PATTERN
from app.repositories.schedule_repository import ScheduleVersionConflictError
from app.dependencies import (
    get_authorization_service, get_schedule_privacy_service, get_schedule_pull_service, get_schedule_service,
)
from app.context import bind_current_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/schedule", tags=["schedule"])


def _validate_month(month: str) -> None:
    if not MONTH_PATTERN.match(month):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="month must be in YYYY-MM format")


@router.get("", response_model=MonthlyScheduleResponse)
def get_schedule(
    unit_id: UUID, month: str, version: int | None = None, published_only: bool = False,
    service: ScheduleService = Depends(get_schedule_service),
    privacy_service: SchedulePrivacyService = Depends(get_schedule_privacy_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division_view(user, unit_id)
    privacy_service.require_visible(user, unit_id)
    try:
        return service.get_monthly(
            unit_id, month, version, published_only, can_view_history=authz.can_edit_unit(user, unit_id),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post("", response_model=MonthlyScheduleResponse)
def update_schedule(
    unit_id: UUID, month: str, data: MonthlyScheduleUpdate,
    service: ScheduleService = Depends(get_schedule_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        return service.update_monthly(unit_id, month, data, user.id)
    except ScheduleVersionConflictError as e:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"error": e.code, "message": e.message})
    except ScheduleValidationError as e:
        logger.warning("Schedule save refused (unit_id=%s, month=%s): %s: %s", unit_id, month, e.code, e.message)
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": e.code, "message": e.message})


@router.get("/pulled", response_model=PulledAssignmentsResponse)
def get_pulled_assignments(
    unit_id: UUID, month: str,
    service: SchedulePullService = Depends(get_schedule_pull_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Who the connected units' published schedules send to the unit's stations that pull from them. Used when the
    schedule is generated, so for the unit's admins only."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    return service.get_pulled_assignments(unit_id, month)


@router.get("/history", response_model=list[ScheduleHistoryResponse])
def get_schedule_history(
    unit_id: UUID, month: str,
    service: ScheduleService = Depends(get_schedule_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Every saved version, drafts included, newest first. For the unit's admins only."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    return service.get_version_history(unit_id, month)


@router.post("/history/{version}/publish", response_model=ScheduleHistoryResponse)
def publish_schedule_version(
    unit_id: UUID, month: str, version: int,
    service: ScheduleService = Depends(get_schedule_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        return service.publish_version(unit_id, month, version, user.id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post("/history/{version}/unpublish", response_model=ScheduleHistoryResponse)
def unpublish_schedule_version(
    unit_id: UUID, month: str, version: int,
    service: ScheduleService = Depends(get_schedule_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        return service.unpublish_version(unit_id, month, version, user.id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
