from datetime import date
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import JSONResponse

from app.context import bind_current_user
from app.dependencies import (
    ReportDataLoaderFactory,
    SchedulingReaderFactory,
    get_authorization_service,
    get_report_ai_service,
    get_report_data_loader_factory,
    get_saved_report_service,
    get_scheduling_reader_factory,
    get_unit_service,
)
from app.routers.ai_scope import authorized_ai_scope
from app.schemas.report_schemas import (
    ReportExportRequest,
    ReportFormat,
    ReportGenerateRequest,
    ReportGenerateResponse,
    ReportLanguage,
    ReportResult,
    ReportRunRequest,
    SavedReportResponse,
    SavedReportWrite,
)
from app.services.authorization_service import AuthorizationService
from app.services.reports.exporters import export_report
from app.services.reports.exporters.pdf_exporter import PdfFontUnavailableError
from app.services.reports.report_ai_service import ReportAiService, compute_report
from app.services.reports.saved_report_service import SavedReportNotFoundError, SavedReportService
from app.services.unit_service import UnitService

router = APIRouter(prefix="/ai/reports", tags=["reports"])


def _invalid_report(error: ValueError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": "invalid_report", "message": str(error)})


def _not_found(error: SavedReportNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"error": "saved_report_not_found", "message": str(error)})


@router.post("/generate", response_model=ReportGenerateResponse)
def generate_report(
    unit_id: UUID, data: ReportGenerateRequest,
    service: ReportAiService = Depends(get_report_ai_service),
    reader_factory: SchedulingReaderFactory = Depends(get_scheduling_reader_factory),
    loader_factory: ReportDataLoaderFactory = Depends(get_report_data_loader_factory),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    scope, _ = authorized_ai_scope(unit_id, current_user, authz, unit_service)
    return service.generate(reader_factory(scope), loader_factory(scope), data.text, data.language, date.today())


@router.post("/run", response_model=ReportResult)
def run_report_spec(
    unit_id: UUID, data: ReportRunRequest,
    loader_factory: ReportDataLoaderFactory = Depends(get_report_data_loader_factory),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Reruns a spec (e.g. after the admin edits it) without any AI call."""
    scope, _ = authorized_ai_scope(unit_id, current_user, authz, unit_service)
    try:
        return compute_report(data.spec, loader_factory(scope), data.language, date.today())
    except ValueError as e:
        return _invalid_report(e)


@router.post("/export")
def export_report_file(
    unit_id: UUID, format: ReportFormat, data: ReportExportRequest,
    loader_factory: ReportDataLoaderFactory = Depends(get_report_data_loader_factory),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Recomputes the report server-side (client-sent rows are never trusted)
    and returns it as a CSV, Excel or PDF file."""
    scope, _ = authorized_ai_scope(unit_id, current_user, authz, unit_service)
    try:
        result = compute_report(data.spec, loader_factory(scope), data.language, date.today())
        exported = export_report(format, data.spec.title, result, data.language, data.summary)
    except ValueError as e:
        return _invalid_report(e)
    except PdfFontUnavailableError as e:
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"error": "export_unavailable", "message": str(e)})
    filename = f"{data.spec.title}.{exported.extension}"
    return Response(
        content=exported.content,
        media_type=exported.media_type,
        headers={"Content-Disposition": f"attachment; filename=\"report.{exported.extension}\"; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/saved", response_model=list[SavedReportResponse])
def list_saved_reports(
    unit_id: UUID,
    service: SavedReportService = Depends(get_saved_report_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    authorized_ai_scope(unit_id, current_user, authz, unit_service)
    return service.get_all(unit_id)


@router.post("/saved", response_model=SavedReportResponse, status_code=status.HTTP_201_CREATED)
def create_saved_report(
    unit_id: UUID, data: SavedReportWrite,
    service: SavedReportService = Depends(get_saved_report_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _, user_id = authorized_ai_scope(unit_id, current_user, authz, unit_service)
    return service.create(unit_id, data, user_id)


@router.put("/saved/{report_id}", response_model=SavedReportResponse)
def update_saved_report(
    report_id: int, unit_id: UUID, data: SavedReportWrite,
    service: SavedReportService = Depends(get_saved_report_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    authorized_ai_scope(unit_id, current_user, authz, unit_service)
    try:
        return service.update(report_id, unit_id, data)
    except SavedReportNotFoundError as e:
        return _not_found(e)


@router.delete("/saved/{report_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_saved_report(
    report_id: int, unit_id: UUID,
    service: SavedReportService = Depends(get_saved_report_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    authorized_ai_scope(unit_id, current_user, authz, unit_service)
    try:
        service.delete(report_id, unit_id)
    except SavedReportNotFoundError as e:
        return _not_found(e)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/saved/{report_id}/run", response_model=ReportResult)
def run_saved_report(
    report_id: int, unit_id: UUID, language: ReportLanguage = ReportLanguage.he,
    service: SavedReportService = Depends(get_saved_report_service),
    loader_factory: ReportDataLoaderFactory = Depends(get_report_data_loader_factory),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    scope, _ = authorized_ai_scope(unit_id, current_user, authz, unit_service)
    try:
        saved = service.get(report_id, unit_id)
        return compute_report(saved.spec, loader_factory(scope), language, date.today())
    except SavedReportNotFoundError as e:
        return _not_found(e)
    except ValueError as e:
        return _invalid_report(e)
