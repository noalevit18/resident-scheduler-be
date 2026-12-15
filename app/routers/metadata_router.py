from uuid import UUID

from fastapi import APIRouter, Depends

from app.context import bind_current_user
from app.dependencies import get_authorization_service, get_metadata_service, get_schedule_privacy_service
from app.services.authorization_service import AuthorizationService
from app.services.metadata_service import MetadataService
from app.services.schedule_privacy_service import SchedulePrivacyService

router = APIRouter(prefix="/metadata", tags=["metadata"])


@router.get("")
def get_metadata(
    division_id: UUID,
    service: MetadataService = Depends(get_metadata_service),
    privacy_service: SchedulePrivacyService = Depends(get_schedule_privacy_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The division's units, each with whether the logged-in user may view its daily schedule."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division(user, division_id)
    return service.get_division_metadata(division_id, privacy_service.get_hidden_unit_ids(user, division_id))
