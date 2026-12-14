import logging
from uuid import UUID

from app.models.models import UnitMode
from app.repositories.unit_repository import UnitRepository

logger = logging.getLogger(__name__)


class UnitService:
    def __init__(self, repository: UnitRepository):
        self.repository = repository

    def get_active_resident_mode_unit_ids(self, division_id: UUID) -> list[UUID]:
        """The division's active residents units — whose data the on-call pages load in one request."""
        unit_ids = self.repository.get_division_unit_ids(division_id, active=True, mode=UnitMode.RESIDENTS)
        logger.info("Resolved %d active resident units (division_id=%s)", len(unit_ids), division_id)
        return unit_ids

    def get_nurtured_by_unit(self, division_id: UUID) -> dict[UUID, bool]:
        """Whether each of the division's units is nurtured."""
        return self.repository.get_nurtured_by_unit(division_id)

    def get_unit_details(self, unit_id: UUID):
        unit = self.repository.get_by_id(unit_id)
        if not unit:
            return None
        
        unit_name = unit.name
        division_name = unit.division.name if unit.division else None
        hospital_name = unit.division.account.hospital_name if unit.division and unit.division.account else None
        account_id = unit.division.account_id if unit.division else None

        return {
            "unit_id": unit.id,
            "unit_name": unit_name,
            "division_id": unit.division_id,
            "division_name": division_name,
            "hospital_name": hospital_name,
            "account_id": account_id
        }
