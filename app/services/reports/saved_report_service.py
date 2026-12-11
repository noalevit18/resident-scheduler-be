import logging
from typing import Optional
from uuid import UUID

from app.models.models import SavedReport
from app.repositories.saved_report_repository import SavedReportRepository
from app.schemas.report_schemas import ReportSpec, SavedReportResponse, SavedReportWrite
from app.context import get_current_user_label

logger = logging.getLogger(__name__)


class SavedReportNotFoundError(ValueError):
    pass


class SavedReportService:
    def __init__(self, repository: SavedReportRepository):
        self.repository = repository

    @staticmethod
    def _to_response(row: SavedReport) -> SavedReportResponse:
        return SavedReportResponse(
            id=row.id, unit_id=row.unit_id, name=row.name, spec=ReportSpec.model_validate(row.spec),
            created_at=row.created_at, created_by=row.created_by, updated_at=row.updated_at,
        )

    def _get_or_raise(self, report_id: int, unit_id: UUID) -> SavedReport:
        row = self.repository.get_by_id(report_id, unit_id)
        if row is None:
            raise SavedReportNotFoundError("Saved report not found")
        return row

    def get_all(self, unit_id: UUID) -> list[SavedReportResponse]:
        return [self._to_response(row) for row in self.repository.get_all(unit_id)]

    def get(self, report_id: int, unit_id: UUID) -> SavedReportResponse:
        return self._to_response(self._get_or_raise(report_id, unit_id))

    def create(self, unit_id: UUID, data: SavedReportWrite, created_by: Optional[UUID]) -> SavedReportResponse:
        row = self.repository.create(unit_id, data.name, data.spec.model_dump(mode="json"), created_by)
        logger.info("Saved report '%s' (id=%s, unit_id=%s) by %s", row.name, row.id, unit_id, get_current_user_label())
        return self._to_response(row)

    def update(self, report_id: int, unit_id: UUID, data: SavedReportWrite) -> SavedReportResponse:
        row = self.repository.update(self._get_or_raise(report_id, unit_id), data.name, data.spec.model_dump(mode="json"))
        logger.info("Updated saved report id=%s (unit_id=%s) by %s", report_id, unit_id, get_current_user_label())
        return self._to_response(row)

    def delete(self, report_id: int, unit_id: UUID) -> None:
        self.repository.delete(self._get_or_raise(report_id, unit_id))
        logger.info("Deleted saved report id=%s (unit_id=%s) by %s", report_id, unit_id, get_current_user_label())
