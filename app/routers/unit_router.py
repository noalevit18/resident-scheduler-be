from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse

from app.context import bind_current_user
from app.dependencies import get_authorization_service, get_unit_service
from app.schemas.schemas import UnitSettingsResponse, UnitSettingsWrite
from app.services.authorization_service import AuthorizationService
from app.services.unit_service import UnitNameConflictError, UnitService, UnitSettingsError

router = APIRouter(prefix="/units", tags=["units"])


@router.get("/{unit_id}/settings", response_model=UnitSettingsResponse)
def get_unit_settings(
    unit_id: UUID,
    service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        return service.get_settings(unit_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.put("/{unit_id}/settings", response_model=UnitSettingsResponse)
def update_unit_settings(
    unit_id: UUID, data: UnitSettingsWrite,
    service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        return service.update_settings(unit_id, data)
    except UnitNameConflictError as e:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"error": e.code, "message": e.message})
    except UnitSettingsError as e:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": e.code, "message": e.message})
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
