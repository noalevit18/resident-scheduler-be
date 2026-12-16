from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from uuid import UUID
from app.schemas.schemas import (
    AdditionalStaffTypeCreate, AdditionalStaffTypeResponse, AdditionalStaffTypeUpdate,
    StaffCertificationCreate, StaffCertificationUpdate, StaffCertificationResponse,
    StaffRotationCreate, StaffRotationUpdate, StaffRotationResponse, StaffSettingsResponse,
)
from app.services.additional_staff_type_service import AdditionalStaffTypeError, AdditionalStaffTypeService
from app.services.staff_settings_service import StaffCertificationService, StaffRotationService, StaffSettingsService
from app.services.authorization_service import AuthorizationService
from app.dependencies import (
    get_additional_staff_type_service,
    get_certification_service, get_staff_rotation_service, get_staff_settings_service, get_authorization_service,
)
from app.context import bind_current_user

router = APIRouter(prefix="/staff/settings", tags=["staff/settings"])


# ==========================================
# CERTIFICATIONS (unit-scoped)
# ==========================================

@router.get("/certifications", response_model=list[StaffCertificationResponse])
def get_certifications(
    unit_id: UUID,
    service: StaffCertificationService = Depends(get_certification_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division_view(user, unit_id)
    return service.get_all_certifications(unit_id)


@router.get("/certifications/division", response_model=list[StaffCertificationResponse])
def get_division_certifications(
    division_id: UUID,
    service: StaffCertificationService = Depends(get_certification_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The certifications of every unit in the division, in one call."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division(user, division_id)
    return service.get_division_certifications(division_id)


@router.post("/certifications", response_model=StaffCertificationResponse)
def create_certification(
    data: StaffCertificationCreate,
    service: StaffCertificationService = Depends(get_certification_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, data.unit_id)
    authz.require_admin_role(user)
    return service.create_certification(data)


@router.patch("/certifications/{certification_id}")
def update_certification(
    certification_id: int,
    unit_id: UUID,
    update_data: StaffCertificationUpdate,
    service: StaffCertificationService = Depends(get_certification_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    certification_data = update_data.model_dump(exclude_unset=True)
    if not certification_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields to update")
    try:
        service.update_certification(certification_id, unit_id, certification_data)
        return {"message": "Certification updated"}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.delete("/certifications/{certification_id}")
def delete_certification(
    certification_id: int,
    unit_id: UUID,
    service: StaffCertificationService = Depends(get_certification_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        service.delete_certification(certification_id, unit_id)
        return {"message": "Certification deleted successfully"}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


# ==========================================
# ADDITIONAL STAFF TYPES (unit-scoped)
# ==========================================

@router.get("/additionalTypes", response_model=list[AdditionalStaffTypeResponse])
def get_additional_staff_types(
    unit_id: UUID,
    service: AdditionalStaffTypeService = Depends(get_additional_staff_type_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The kinds of non-resident staff the unit defined for itself, deleted ones included."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division_view(user, unit_id)
    return service.get_all(unit_id)


@router.post("/additionalTypes", response_model=AdditionalStaffTypeResponse)
def create_additional_staff_type(
    data: AdditionalStaffTypeCreate,
    service: AdditionalStaffTypeService = Depends(get_additional_staff_type_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, data.unit_id)
    authz.require_admin_role(user)
    try:
        return service.create(data.unit_id, data.name)
    except AdditionalStaffTypeError as e:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"error": e.code, "message": e.message})


@router.patch("/additionalTypes/{type_id}", response_model=AdditionalStaffTypeResponse)
def rename_additional_staff_type(
    type_id: int,
    unit_id: UUID,
    data: AdditionalStaffTypeUpdate,
    service: AdditionalStaffTypeService = Depends(get_additional_staff_type_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        return service.rename(type_id, unit_id, data.name)
    except AdditionalStaffTypeError as e:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"error": e.code, "message": e.message})
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.delete("/additionalTypes/{type_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def delete_additional_staff_type(
    type_id: int,
    unit_id: UUID,
    service: AdditionalStaffTypeService = Depends(get_additional_staff_type_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Refused while a station or an active staff member has the type."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        service.delete(type_id, unit_id)
        return None
    except AdditionalStaffTypeError as e:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"error": e.code, "message": e.message})
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


# ==========================================
# STAFF ROTATIONS (division-scoped)
# ==========================================

@router.get("/rotations", response_model=list[StaffRotationResponse])
def get_staff_rotations(
    division_id: UUID,
    service: StaffRotationService = Depends(get_staff_rotation_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division(user, division_id)
    return service.get_all_rotations(division_id)


@router.post("/rotations", response_model=StaffRotationResponse)
def create_staff_rotation(
    data: StaffRotationCreate,
    service: StaffRotationService = Depends(get_staff_rotation_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division(user, data.division_id)
    authz.require_division_admin_role(user)
    return service.create_rotation(data)


@router.patch("/rotations/{rotation_id}")
def update_staff_rotation(
    rotation_id: int,
    division_id: UUID,
    update_data: StaffRotationUpdate,
    service: StaffRotationService = Depends(get_staff_rotation_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division(user, division_id)
    authz.require_division_admin_role(user)
    rotation_data = update_data.model_dump(exclude_unset=True)
    if not rotation_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields to update")
    try:
        service.update_rotation(rotation_id, division_id, rotation_data)
        return {"message": "Staff rotation updated"}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.delete("/rotations/{rotation_id}")
def delete_staff_rotation(
    rotation_id: int,
    division_id: UUID,
    service: StaffRotationService = Depends(get_staff_rotation_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division(user, division_id)
    authz.require_division_admin_role(user)
    try:
        service.delete_rotation(rotation_id, division_id)
        return {"message": "Staff rotation deleted successfully"}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


# ==========================================
# ALL STAFF SETTINGS
# ==========================================

@router.get("", response_model=StaffSettingsResponse)
def get_all_settings(
    division_id: UUID,
    unit_id: UUID,
    service: StaffSettingsService = Depends(get_staff_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    # Rotations come from division_id and certifications from unit_id —
    # both must be within the caller's scope.
    authz.authorize_division(user, division_id)
    authz.authorize_division_view(user, unit_id)
    try:
        return service.get_all_settings(division_id, unit_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
