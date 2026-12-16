from fastapi import APIRouter, Depends, HTTPException, status
from uuid import UUID
from app.schemas.schemas import User, UserCreate, UserResponse, UserUpdate
from app.services.authorization_service import AuthorizationService
from app.services.user_access_service import UserAccessService
from app.services.user_service import UserService
from app.services.staff_member_submission_service import StaffMemberSubmissionService
from app.dependencies import (
    get_authorization_service, get_staff_member_submission_service, get_user_access_service, get_user_service,
)
from app.auth import get_current_user
from app.context import bind_current_user

router = APIRouter(prefix="/users", tags=["users"])

# Login endpoint that validates user existence in DB
@router.post("/login", response_model=UserResponse)
def login_user(
    service: UserService = Depends(get_user_service),
    submission_service: StaffMemberSubmissionService = Depends(get_staff_member_submission_service),
    current_user: dict = Depends(get_current_user)
):
    try:
        user_response = service.login(current_user.get("sub"), current_user["email"])
    except ValueError as e:
        raise HTTPException(status_code=403, detail=str(e))

    if user_response.unit_id:
        user_response.constraints_submitted_this_month = submission_service.has_submitted_this_month(
            user_response.unit_id, current_user
        )

    return user_response

@router.patch("/{user_id}")
def update_user(
    user_id: UUID, division_id: UUID, update_data: UserUpdate,
    service: UserService = Depends(get_user_service),
    access: UserAccessService = Depends(get_user_access_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    actor = authz.get_logged_in_user_or_raise(current_user)
    authz.require_division_admin_role(actor)
    user_data = update_data.model_dump(exclude_unset=True)
    if not user_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields to update")
    target = service.get_user(user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    access.authorize_update(actor, target, update_data)
    if not service.update_user(user_id, division_id, user_data):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return {"message": "User updated"}


@router.get("", response_model=list[User])
def get_users(
    division_id: UUID,
    service: UserService = Depends(get_user_service),
    access: UserAccessService = Depends(get_user_access_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    access.authorize_list(authz.get_logged_in_user_or_raise(current_user), division_id)
    return service.get_all_users(division_id)


@router.post("", response_model=User)
def create_user(
    data: UserCreate,
    service: UserService = Depends(get_user_service),
    access: UserAccessService = Depends(get_user_access_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    access.authorize_create(authz.get_logged_in_user_or_raise(current_user), data)
    return service.create_user(data)


@router.delete("/{user_id}")
def delete_user(
    user_id: UUID, division_id: UUID,
    service: UserService = Depends(get_user_service),
    access: UserAccessService = Depends(get_user_access_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    actor = authz.get_logged_in_user_or_raise(current_user)
    authz.require_division_admin_role(actor)
    target = service.get_user(user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    access.authorize_delete(actor, target)
    service.delete_user(user_id, division_id)
    return {"message": "User deleted successfully"}
