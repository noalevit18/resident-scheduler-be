from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from uuid import UUID
from app.schemas.schemas import StaffCreate, StaffUpdate, StaffResponse
from app.services.staff_service import StaffService
from app.services.authorization_service import AuthorizationService
from app.services.unit_service import UnitService
from app.dependencies import get_staff_service, get_authorization_service, get_unit_service
from app.context import bind_current_user

router = APIRouter(prefix="/staff", tags=["staff"])


@router.get("", response_model=list[StaffResponse])
def get_staff_members(
    unit_id: UUID,
    month: Optional[str] = Query(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    service: StaffService = Depends(get_staff_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The unit's staff. With `month` ("YYYY-MM"), a nurtured unit's list also
    holds the residents rotating into it that month (each keeps its home unit_id)."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division_view(user, unit_id)
    return service.get_all_members(unit_id, month)

# Declared before "/{member_id}", which would otherwise take "residentUnits" as a member id.
@router.get("/residentUnits", response_model=dict[UUID, list[StaffResponse]])
def get_resident_units_staff_members(
    division_id: UUID,
    service: StaffService = Depends(get_staff_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The staff of every active residents unit of the division, by unit — one request for them all."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division(user, division_id)
    return {
        unit_id: service.get_all_members(unit_id)
        for unit_id in unit_service.get_active_resident_mode_unit_ids(division_id)
    }

@router.get("/{member_id}", response_model=StaffResponse)
def get_member(
    member_id: UUID,
    unit_id: UUID,
    service: StaffService = Depends(get_staff_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division_view(user, unit_id)
    try:
        return service.get_staff_member(member_id, unit_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

@router.post("", response_model=StaffResponse)
def create_member(
    member_data: StaffCreate,
    service: StaffService = Depends(get_staff_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, member_data.unit_id)
    authz.require_admin_role(user)
    return service.create_member(member_data)

@router.patch("/{member_id}", response_model=StaffResponse)
def update_member(
    member_id: UUID,
    unit_id: UUID,
    update_data: StaffUpdate,
    service: StaffService = Depends(get_staff_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    member_data = update_data.model_dump(exclude_unset=True)
    if not member_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields to update")
    try:
        return service.update_member(member_id, unit_id, member_data)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

@router.delete("/{member_id}")
def delete_member(
    member_id: UUID,
    unit_id: UUID,
    service: StaffService = Depends(get_staff_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        service.delete_staff(member_id, unit_id)
        return {"message": "Staff member deleted successfully"}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
