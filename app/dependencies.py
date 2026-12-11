from sqlalchemy.orm import Session
from fastapi import Depends
from app.database import get_db

# Repositories
from app.repositories.constraint_repository import ConstraintRepository
from app.repositories.constraint_type_repository import ConstraintTypeRepository
from app.repositories.staff_member_submission_metadata_repository import StaffMemberSubmissionMetadataRepository
from app.repositories.staff_member_submission_repository import StaffMemberSubmissionRepository
from app.repositories.metadata_repository import MetadataRepository
from app.repositories.staff_repository import StaffRepository
from app.repositories.senior_repository import SeniorRepository
from app.repositories.on_call_station_repository import OnCallStationRepository
from app.repositories.on_call_settings_repository import OnCallSettingsRepository
from app.repositories.on_call_shift_repository import OnCallShiftRepository
from app.repositories.external_on_call_physician_repository import ExternalOnCallPhysicianRepository
from app.repositories.station_repository import StationRepository
from app.repositories.schedule_repository import ScheduleRepository
from app.repositories.unit_repository import UnitRepository
from app.repositories.division_repository import DivisionRepository
from app.repositories.user_repository import UserRepository
from app.repositories.staff_settings_repository import StaffCertificationRepository, StaffRotationRepository
from app.repositories.special_date_repository import SpecialDateRepository

# Services
from app.services.constraint_service import ConstraintService
from app.services.constraint_type_service import ConstraintTypeService
from app.services.staff_member_submission_metadata_service import StaffMemberSubmissionMetadataService
from app.services.staff_member_submission_service import StaffMemberSubmissionService
from app.services.authorization_service import AuthorizationService
from app.services.staff_service import StaffService
from app.services.senior_service import SeniorService
from app.services.on_call_station_service import OnCallStationService
from app.services.on_call_settings_service import OnCallSettingsService
from app.services.on_call_shift_service import OnCallShiftService
from app.services.external_on_call_physician_service import ExternalOnCallPhysicianService
from app.services.station_service import StationService
from app.services.unit_service import UnitService
from app.services.division_service import DivisionService
from app.services.schedule_service import ScheduleService
from app.services.user_service import UserService
from app.services.metadata_service import MetadataService
from app.services.staff_settings_service import StaffCertificationService, StaffRotationService, StaffSettingsService
from app.services.special_date_service import SpecialDateService

# --- Repository Factories ---
def get_constraint_repository(db: Session = Depends(get_db)): return ConstraintRepository(db)
def get_constraint_type_repository(db: Session = Depends(get_db)): return ConstraintTypeRepository(db)
def get_staff_member_submission_metadata_repository(db: Session = Depends(get_db)): return StaffMemberSubmissionMetadataRepository(db)
def get_staff_member_submission_repository(db: Session = Depends(get_db)): return StaffMemberSubmissionRepository(db)
def get_staff_repository(db: Session = Depends(get_db)): return StaffRepository(db)
def get_senior_repository(db: Session = Depends(get_db)): return SeniorRepository(db)
def get_on_call_station_repository(db: Session = Depends(get_db)): return OnCallStationRepository(db)
def get_on_call_settings_repository(db: Session = Depends(get_db)): return OnCallSettingsRepository(db)
def get_on_call_shift_repository(db: Session = Depends(get_db)): return OnCallShiftRepository(db)
def get_external_on_call_physician_repository(db: Session = Depends(get_db)): return ExternalOnCallPhysicianRepository(db)
def get_station_repository(db: Session = Depends(get_db)): return StationRepository(db)
def get_schedule_repository(db: Session = Depends(get_db)): return ScheduleRepository(db)
def get_unit_repository(db: Session = Depends(get_db)): return UnitRepository(db)
def get_division_repository(db: Session = Depends(get_db)): return DivisionRepository(db)
def get_user_repository(db: Session = Depends(get_db)): return UserRepository(db)
def get_metadata_repository(db: Session = Depends(get_db)): return MetadataRepository(db)
def get_certification_repository(db: Session = Depends(get_db)): return StaffCertificationRepository(db)
def get_staff_rotation_repository(db: Session = Depends(get_db)): return StaffRotationRepository(db)
def get_special_date_repository(db: Session = Depends(get_db)): return SpecialDateRepository(db)

# --- Service Factories     ---
def get_constraint_type_service(repo: ConstraintTypeRepository = Depends(get_constraint_type_repository)): return ConstraintTypeService(repo)
def get_special_date_service(repo: SpecialDateRepository = Depends(get_special_date_repository)): return SpecialDateService(repo)
def get_unit_service(repo: UnitRepository = Depends(get_unit_repository)): return UnitService(repo)
def get_division_service(repo: DivisionRepository = Depends(get_division_repository)): return DivisionService(repo)
def get_user_service(
    repo: UserRepository = Depends(get_user_repository),
    unit_service: UnitService = Depends(get_unit_service),
    division_service: DivisionService = Depends(get_division_service)
):
    return UserService(repo, unit_service, division_service)
def get_staff_service(
    repo: StaffRepository = Depends(get_staff_repository),
    user_service: UserService = Depends(get_user_service),
): return StaffService(repo, user_service)
def get_authorization_service(
    user_service: UserService = Depends(get_user_service),
    unit_service: UnitService = Depends(get_unit_service),
    division_service: DivisionService = Depends(get_division_service),
): return AuthorizationService(user_service, unit_service, division_service)
def get_staff_member_submission_metadata_service(
    repo: StaffMemberSubmissionMetadataRepository = Depends(get_staff_member_submission_metadata_repository),
    user_service: UserService = Depends(get_user_service),
    submission_repo: StaffMemberSubmissionRepository = Depends(get_staff_member_submission_repository),
): return StaffMemberSubmissionMetadataService(repo, user_service, submission_repo)
def get_constraint_service(
    repo: ConstraintRepository = Depends(get_constraint_repository),
    submission_repo: StaffMemberSubmissionRepository = Depends(get_staff_member_submission_repository),
    submission_metadata_service: StaffMemberSubmissionMetadataService = Depends(get_staff_member_submission_metadata_service),
    constraint_type_service: ConstraintTypeService = Depends(get_constraint_type_service),
    staff_service: StaffService = Depends(get_staff_service),
): return ConstraintService(repo, submission_repo, submission_metadata_service, constraint_type_service, staff_service)
def get_staff_member_submission_service(
    repo: StaffMemberSubmissionRepository = Depends(get_staff_member_submission_repository),
    submission_metadata_service: StaffMemberSubmissionMetadataService = Depends(get_staff_member_submission_metadata_service),
    staff_service: StaffService = Depends(get_staff_service),
    special_date_service: SpecialDateService = Depends(get_special_date_service),
    constraint_type_service: ConstraintTypeService = Depends(get_constraint_type_service),
): return StaffMemberSubmissionService(
    repo, submission_metadata_service, staff_service, special_date_service, constraint_type_service,
)
def get_senior_service(repo: SeniorRepository = Depends(get_senior_repository)): return SeniorService(repo)
def get_on_call_station_service(
    repo: OnCallStationRepository = Depends(get_on_call_station_repository),
    settings_repo: OnCallSettingsRepository = Depends(get_on_call_settings_repository),
): return OnCallStationService(repo, settings_repo)
def get_on_call_settings_service(
    repo: OnCallSettingsRepository = Depends(get_on_call_settings_repository),
): return OnCallSettingsService(repo)
def get_external_on_call_physician_service(
    repo: ExternalOnCallPhysicianRepository = Depends(get_external_on_call_physician_repository),
): return ExternalOnCallPhysicianService(repo)
def get_on_call_shift_service(
    repo: OnCallShiftRepository = Depends(get_on_call_shift_repository),
    on_call_station_service: OnCallStationService = Depends(get_on_call_station_service),
    staff_service: StaffService = Depends(get_staff_service),
    submission_repo: StaffMemberSubmissionRepository = Depends(get_staff_member_submission_repository),
    submission_metadata_service: StaffMemberSubmissionMetadataService = Depends(get_staff_member_submission_metadata_service),
): return OnCallShiftService(repo, on_call_station_service, staff_service, submission_repo, submission_metadata_service)
def get_station_service(
    repo: StationRepository = Depends(get_station_repository),
    on_call_station_service: OnCallStationService = Depends(get_on_call_station_service),
    unit_service: UnitService = Depends(get_unit_service),
): return StationService(repo, on_call_station_service, unit_service)
def get_schedule_service(
    repo: ScheduleRepository = Depends(get_schedule_repository),
    station_service: StationService = Depends(get_station_service),
    staff_service: StaffService = Depends(get_staff_service),
    senior_service: SeniorService = Depends(get_senior_service),
    constraint_repo: ConstraintRepository = Depends(get_constraint_repository),
    on_call_shift_repo: OnCallShiftRepository = Depends(get_on_call_shift_repository),
    special_date_repo: SpecialDateRepository = Depends(get_special_date_repository),
): return ScheduleService(repo, station_service, staff_service, senior_service, constraint_repo, on_call_shift_repo, special_date_repo)
def get_metadata_service(repo: MetadataRepository = Depends(get_metadata_repository)): return MetadataService(repo)
def get_certification_service(repo: StaffCertificationRepository = Depends(get_certification_repository)): return StaffCertificationService(repo)
def get_staff_rotation_service(repo: StaffRotationRepository = Depends(get_staff_rotation_repository)): return StaffRotationService(repo)
def get_staff_settings_service(certification_service: StaffCertificationService = Depends(get_certification_service),
                               rotation_service: StaffRotationService = Depends(get_staff_rotation_service)): return StaffSettingsService(certification_service, rotation_service)


# --- AI / LLM ---
from functools import lru_cache
from typing import Callable

from app.services.llm.client import LlmClient, build_llm_client
from app.services.llm.config import get_llm_settings
from app.services.llm.errors import llm_not_configured
from app.services.llm.tools import SchedulingDataReader, SchedulingScope
from app.services.ai_constraint_service import AiConstraintService
from app.services.ai_assistant_service import AiAssistantService
from app.services.ai_roster_suggestion_service import AiRosterSuggestionService


@lru_cache
def _shared_llm_client() -> LlmClient:
    settings = get_llm_settings()
    return build_llm_client(settings.anthropic_api_key, settings.model, settings.timeout_seconds, settings.max_retries)


def get_llm_client() -> LlmClient:
    if not get_llm_settings().anthropic_api_key:
        raise llm_not_configured()
    return _shared_llm_client()


SchedulingReaderFactory = Callable[[SchedulingScope], SchedulingDataReader]


def get_scheduling_reader_factory(
    staff_service: StaffService = Depends(get_staff_service),
    on_call_shift_service: OnCallShiftService = Depends(get_on_call_shift_service),
    constraint_service: ConstraintService = Depends(get_constraint_service),
    constraint_type_service: ConstraintTypeService = Depends(get_constraint_type_service),
    on_call_station_service: OnCallStationService = Depends(get_on_call_station_service),
    on_call_settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    special_date_service: SpecialDateService = Depends(get_special_date_service),
) -> SchedulingReaderFactory:
    def build(scope: SchedulingScope) -> SchedulingDataReader:
        return SchedulingDataReader(
            scope, staff_service, on_call_shift_service, constraint_service, constraint_type_service,
            on_call_station_service, on_call_settings_service, special_date_service,
        )
    return build


def get_ai_constraint_service(
    llm: LlmClient = Depends(get_llm_client),
    constraint_service: ConstraintService = Depends(get_constraint_service),
) -> AiConstraintService:
    return AiConstraintService(llm, constraint_service)


def get_ai_assistant_service(llm: LlmClient = Depends(get_llm_client)) -> AiAssistantService:
    return AiAssistantService(llm)


def get_ai_roster_suggestion_service(
    llm: LlmClient = Depends(get_llm_client),
    on_call_shift_service: OnCallShiftService = Depends(get_on_call_shift_service),
) -> AiRosterSuggestionService:
    return AiRosterSuggestionService(llm, on_call_shift_service)


# --- Reports ---
from app.repositories.saved_report_repository import SavedReportRepository
from app.services.reports.report_ai_service import ReportAiService
from app.services.reports.report_data import ReportDataLoader
from app.services.reports.saved_report_service import SavedReportService


def get_saved_report_repository(db: Session = Depends(get_db)) -> SavedReportRepository:
    return SavedReportRepository(db)


def get_saved_report_service(repo: SavedReportRepository = Depends(get_saved_report_repository)) -> SavedReportService:
    return SavedReportService(repo)


ReportDataLoaderFactory = Callable[[SchedulingScope], ReportDataLoader]


def get_report_data_loader_factory(
    staff_service: StaffService = Depends(get_staff_service),
    on_call_shift_service: OnCallShiftService = Depends(get_on_call_shift_service),
    constraint_service: ConstraintService = Depends(get_constraint_service),
    constraint_type_service: ConstraintTypeService = Depends(get_constraint_type_service),
    on_call_station_service: OnCallStationService = Depends(get_on_call_station_service),
    special_date_service: SpecialDateService = Depends(get_special_date_service),
) -> ReportDataLoaderFactory:
    def build(scope: SchedulingScope) -> ReportDataLoader:
        return ReportDataLoader(
            scope, staff_service, on_call_shift_service, constraint_service, constraint_type_service,
            on_call_station_service, special_date_service,
        )
    return build


def get_report_ai_service(llm: LlmClient = Depends(get_llm_client)) -> ReportAiService:
    return ReportAiService(llm)
