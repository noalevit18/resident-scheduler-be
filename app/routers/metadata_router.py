from uuid import UUID

from fastapi import APIRouter, Depends
from app.services.metadata_service import MetadataService
from app.dependencies import get_metadata_service

router = APIRouter(prefix="/metadata", tags=["metadata"])

@router.get("")
def get_metadata(division_id: UUID, service: MetadataService = Depends(get_metadata_service)):
    return service.get_division_metadata(division_id=division_id)
