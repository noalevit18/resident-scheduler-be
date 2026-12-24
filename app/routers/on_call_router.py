from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from uuid import UUID

from app.schemas.schemas import (
    OnCallStationsCreate,
    OnCallStationsUpdate,
    OnCallStationResponse,
    OnCallStationGroupWrite,
    OnCallStationGroupResponse,
    OnCallUnitSettingsWrite,
    OnCallUnitSettingsResponse,
    OnCallGeneralSettingsWrite,
    OnCallGeneralSettingsResponse,
    MonthlyOnCallShiftsUpdate,
    OnCallDayStationsWrite,
    OnCallDayStationsResponse,
    OnCallDayNotesWrite,
    OnCallDayNotesResponse,
    OnCallDayVersionHistoryResponse,
    MonthlyOnCallShiftsResponse,
    OnCallShiftHistoryResponse,
    OnCallSchedulingSave,
    OnCallSchedulingSaveResponse,
    OnCallSchedulingHistoryResponse,
    OnCallGenerationRequest,
    OnCallGenerationResponse,
    OnCallDailyStaffingResponse,
    OnCallReplacementRequest,
    OnCallReplacementResponse,
    OnCallShiftsPullResponse,
    UserResponse,
)
from app.services.on_call_shift_service import OnCallShiftService, OnCallStationDivisionMismatchError
from app.services.on_call_day_station_service import OnCallDayStationError, OnCallDayStationService
from app.services.on_call_scheduling_service import OnCallSchedulingService, OnCallUnitScopeError
from app.services.on_call_day_note_service import OnCallDayNoteError, OnCallDayNoteService
from app.services.on_call_station_service import OnCallStationService, OnCallStationNameConflictError
from app.services.on_call_settings_service import (
    OnCallGroupNameConflictError,
    OnCallSettingsError,
    OnCallSettingsService,
)
from app.services.on_call_privacy_service import OnCallPrivacyService
from app.services.on_call_generation_service import OnCallGenerationError, OnCallGenerationService
from app.services.unit_service import UnitService
from app.services.staff_member_submission_service import StaffMemberSubmissionService
from app.services.authorization_service import DIVISION_ADMIN_ROLES, AuthorizationService, AuthorizationError
from app.repositories.on_call_shift_repository import MONTH_PATTERN, OnCallVersionConflictError
from app.dependencies import (
    get_on_call_shift_service,
    get_on_call_day_station_service,
    get_on_call_day_note_service,
    get_on_call_scheduling_service,
    get_on_call_station_service,
    get_on_call_settings_service,
    get_on_call_privacy_service,
    get_on_call_generation_service,
    get_unit_service,
    get_authorization_service,
    get_staff_member_submission_service,
)
from app.context import bind_current_user

router = APIRouter(prefix="/onCall", tags=["onCall"])


def _validate_month(month: str) -> None:
    if not MONTH_PATTERN.match(month):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="month must be in YYYY-MM format")


def _division_id_for_unit(unit_id: UUID, unit_service: UnitService) -> UUID:
    unit = unit_service.get_unit_details(unit_id)
    if not unit:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unit not found")
    return unit["division_id"]


def authorize_unit_on_call_write(
    user: UserResponse, unit_id: UUID, authz: AuthorizationService, unit_service: UnitService,
    settings_service: OnCallSettingsService,
) -> UUID:
    """Who may change a unit's on-call roster: any admin of its division when the division handles
    on-call as a whole, or the unit is nurtured (staffed by the division's residents); else, when it's handled per
    unit, only the unit's own admins. Returns the unit's division."""
    authz.require_admin_role(user)
    unit = unit_service.get_unit_details(unit_id)
    if not unit:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unit not found")
    division_id = unit["division_id"]
    if settings_service.is_unit_scoped(division_id) and not unit.get("is_nurtured"):
        authz.authorize_unit(user, unit_id)
    else:
        authz.authorize_division(user, division_id)
    return division_id


def _current_user_division_id(user, authz: AuthorizationService) -> UUID:
    division_id = authz.user_division_id(user)
    if not division_id:
        raise AuthorizationError("Your account is not associated with a division")
    return division_id



@router.get("", response_model=MonthlyOnCallShiftsResponse)
def get_on_call_shifts(
    unit_id: UUID, month: str, version: int | None = None, published_only: bool = False,
    service: OnCallShiftService = Depends(get_on_call_shift_service),
    privacy_service: OnCallPrivacyService = Depends(get_on_call_privacy_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The unit's roster — only what nurtured units need of it when the unit is hidden from the user.
    `published_only`: the latest published one, whatever `version` is; empty when none is published. Drafts and older
    versions are for admins: anyone else always gets the latest published one."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division_view(user, unit_id)
    division_id = _division_id_for_unit(unit_id, unit_service)
    roster = (
        service.get_published_monthly(unit_id, month)
        if published_only or not authz.is_admin(user)
        else service.get_monthly(unit_id, month, version)
    )
    rosters = {unit_id: roster}
    return privacy_service.filter_rosters(user, division_id, month, rosters)[unit_id]


@router.get("/residentUnits", response_model=dict[UUID, MonthlyOnCallShiftsResponse])
def get_resident_units_on_call_shifts(
    division_id: UUID, month: str,
    service: OnCallShiftService = Depends(get_on_call_shift_service),
    privacy_service: OnCallPrivacyService = Depends(get_on_call_privacy_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The latest on-call shifts of every active residents unit of the division, by unit — one request for them all.
    Units hidden from the user are filtered, and only admins get drafts, as in GET /onCall."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division(user, division_id)
    get_roster = service.get_monthly if authz.is_admin(user) else service.get_published_monthly
    rosters = {
        unit_id: get_roster(unit_id, month)
        for unit_id in unit_service.get_active_resident_mode_unit_ids(division_id)
    }
    return privacy_service.filter_rosters(user, division_id, month, rosters)


@router.post("", response_model=MonthlyOnCallShiftsResponse)
def update_on_call_shifts(
    unit_id: UUID,
    month: str,
    data: MonthlyOnCallShiftsUpdate,
    service: OnCallShiftService = Depends(get_on_call_shift_service),
    settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    division_id = authorize_unit_on_call_write(user, unit_id, authz, unit_service, settings_service)
    try:
        return service.update_monthly_shifts(unit_id, division_id, month, data, user.id)
    except OnCallVersionConflictError as e:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"error": e.code, "message": e.message})
    except OnCallStationDivisionMismatchError as e:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": e.code, "message": e.message})
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post("/pull-submissions", response_model=OnCallShiftsPullResponse)
def pull_on_call_shift_submissions(
    unit_id: UUID, month: str,
    submission_service: StaffMemberSubmissionService = Depends(get_staff_member_submission_service),
    settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The on-call shifts the unit's members submitted with their daily requests for the month, and those the previous
    pull brought in that are no longer submitted, for the on-call scheduling page to apply to its draft; marks the
    pull. The roster isn't changed here."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authorize_unit_on_call_write(user, unit_id, authz, unit_service, settings_service)
    return submission_service.pull_on_call_shifts(unit_id, month, user.id)


# --- Per-day station changes: a unit adds / removes stations it populates on a day ---

def _day_error_response(error: OnCallDayStationError | OnCallDayNoteError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": error.code, "message": error.message})


def _conflict_response(error: OnCallVersionConflictError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"error": error.code, "message": error.message})


@router.get("/dayStations", response_model=OnCallDayStationsResponse)
def get_on_call_day_stations(
    unit_id: UUID, month: str, version: int | None = None,
    service: OnCallDayStationService = Depends(get_on_call_day_station_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The unit's changes to the stations its rotations give it, for the month — as of the shared on-call
    scheduling `version` (its latest changes at or below it), the latest when omitted. They belong to the scheduling
    page's drafts, so they're for admins only."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    authz.authorize_division_view(user, unit_id)
    try:
        return service.get_month(unit_id, month, version)
    except OnCallDayStationError as e:
        return _day_error_response(e)


@router.get("/dayStations/residentUnits", response_model=dict[UUID, OnCallDayStationsResponse])
def get_resident_units_on_call_day_stations(
    division_id: UUID, month: str,
    service: OnCallDayStationService = Depends(get_on_call_day_station_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The latest day-station changes of every active residents unit of the division, by unit. For admins only."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    authz.authorize_division(user, division_id)
    try:
        return {
            unit_id: service.get_month(unit_id, month, None)
            for unit_id in unit_service.get_active_resident_mode_unit_ids(division_id)
        }
    except OnCallDayStationError as e:
        return _day_error_response(e)


@router.get("/dayStations/history", response_model=list[OnCallDayVersionHistoryResponse])
def get_on_call_day_stations_history(
    unit_id: UUID, month: str,
    service: OnCallDayStationService = Depends(get_on_call_day_station_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Every saved version of the unit+month's day-station changes, newest first. For admins only."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    authz.authorize_division_view(user, unit_id)
    return service.get_version_history(unit_id, month)


@router.put("/dayStations", response_model=OnCallDayStationsResponse)
def replace_on_call_day_stations(
    unit_id: UUID,
    month: str,
    data: OnCallDayStationsWrite,
    service: OnCallDayStationService = Depends(get_on_call_day_station_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Saves the unit+month's changes as a whole, as a new version. Any admin of the unit's division may: on-call
    stations are shared across the division's units, so one unit's admin moves stations between units."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    authz.authorize_division_view(user, unit_id)
    division_id = _division_id_for_unit(unit_id, unit_service)
    try:
        return service.replace_month(unit_id, division_id, month, data, user.id)
    except OnCallDayStationError as e:
        return _day_error_response(e)
    except OnCallVersionConflictError as e:
        return _conflict_response(e)


# --- Per-day notes on the roster (e.g. a special staffing requirement that day): the division's, or each unit's
# when on-call is handled per unit ---

def _day_notes_scope_error(
    division_id: UUID, unit_id: UUID | None, settings_service: OnCallSettingsService, unit_service: UnitService,
) -> JSONResponse | None:
    """Rejects notes asked for the wrong scope: a unit's when the division handles on-call as a whole, the division's
    when it's handled per unit, or a unit of another division."""
    is_unit_scoped = settings_service.is_unit_scoped(division_id)
    if is_unit_scoped and unit_id is None:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": "on_call_day_notes_unit_required", "message": "On-call is handled per unit: give a unit_id"},
        )
    if not is_unit_scoped and unit_id is not None:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": "on_call_day_notes_division_scoped", "message": "On-call is handled for the whole division: omit unit_id"},
        )
    if unit_id is not None and _division_id_for_unit(unit_id, unit_service) != division_id:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": "on_call_day_notes_unit_division_mismatch", "message": "The unit is not in this division"},
        )
    return None


@router.get("/dayNotes", response_model=OnCallDayNotesResponse)
def get_on_call_day_notes(
    division_id: UUID, month: str, unit_id: UUID | None = None,
    service: OnCallDayNoteService = Depends(get_on_call_day_note_service),
    settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    privacy_service: OnCallPrivacyService = Depends(get_on_call_privacy_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The month's day notes — the division's, or `unit_id`'s when on-call is handled per unit. Always the latest
    (notes aren't versioned or published), so they're for admins only."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    authz.authorize_division(user, division_id)
    scope_error = _day_notes_scope_error(division_id, unit_id, settings_service, unit_service)
    if scope_error:
        return scope_error
    if unit_id is not None:
        privacy_service.require_visible(user, unit_id, division_id)
    return service.get_monthly_notes(division_id, unit_id, month)


@router.put("/dayNotes", response_model=OnCallDayNotesResponse)
def replace_on_call_day_notes(
    division_id: UUID,
    month: str,
    data: OnCallDayNotesWrite,
    unit_id: UUID | None = None,
    service: OnCallDayNoteService = Depends(get_on_call_day_note_service),
    settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Replaces the month's day notes as a whole. The division's: any admin of the division may; a unit's (on-call
    handled per unit): whoever may change the unit's roster."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    authz.authorize_division(user, division_id)
    scope_error = _day_notes_scope_error(division_id, unit_id, settings_service, unit_service)
    if scope_error:
        return scope_error
    if unit_id is not None:
        authorize_unit_on_call_write(user, unit_id, authz, unit_service, settings_service)
    try:
        return service.update_monthly_notes(division_id, unit_id, month, data, user.id)
    except OnCallDayNoteError as e:
        return _day_error_response(e)


@router.get("/history", response_model=list[OnCallShiftHistoryResponse])
def get_on_call_shift_history(
    unit_id: UUID, month: str,
    service: OnCallShiftService = Depends(get_on_call_shift_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Every saved version, drafts included: for the unit's admins only."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    return service.get_version_history(unit_id, month)


@router.post("/history/{version}/publish", response_model=OnCallShiftHistoryResponse)
def publish_on_call_version(
    unit_id: UUID, month: str, version: int,
    service: OnCallShiftService = Depends(get_on_call_shift_service),
    settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authorize_unit_on_call_write(user, unit_id, authz, unit_service, settings_service)
    try:
        return service.publish_version(unit_id, month, version, user.id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post("/history/{version}/unpublish", response_model=OnCallShiftHistoryResponse)
def unpublish_on_call_version(
    unit_id: UUID, month: str, version: int,
    service: OnCallShiftService = Depends(get_on_call_shift_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_unit(user, unit_id)
    authz.require_admin_role(user)
    try:
        return service.unpublish_version(unit_id, month, version)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


# --- The scheduling page: its on-call constraints, rosters and day stations under one shared version ---

@router.put("/scheduling", response_model=OnCallSchedulingSaveResponse)
def save_on_call_scheduling(
    unit_id: UUID,
    month: str,
    data: OnCallSchedulingSave,
    service: OnCallSchedulingService = Depends(get_on_call_scheduling_service),
    settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Saves the page as one new version of `unit_id`'s division+month — all of it or none. Any admin of the division
    may save its rosters and day stations; the constraints need the admin of their unit. When the division handles
    on-call per unit, only `unit_id`'s admins may save, and the constraints must be `unit_id`'s; so must the rosters,
    except for division admins and owners, who may save any units' rosters of the division at once. The day stations
    may be any unit's, as stations are transferred between units."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    division_id = authorize_unit_on_call_write(user, unit_id, authz, unit_service, settings_service)
    if data.constraints:
        authz.authorize_unit(user, data.constraints.unit_id)
        authz.authorize_account(user, data.account_id)
    try:
        return service.save(
            unit_id, division_id, month, data, user.id, may_save_any_units_roster=user.role in DIVISION_ADMIN_ROLES,
        )
    except OnCallVersionConflictError as e:
        return _conflict_response(e)
    except (OnCallStationDivisionMismatchError, OnCallDayStationError, OnCallUnitScopeError) as e:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": e.code, "message": e.message})
    except ValueError as e:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": "invalid_on_call_scheduling", "message": str(e)})


@router.get("/scheduling/history", response_model=list[OnCallSchedulingHistoryResponse])
def get_on_call_scheduling_history(
    unit_id: UUID, month: str,
    service: OnCallSchedulingService = Depends(get_on_call_scheduling_service),
    privacy_service: OnCallPrivacyService = Depends(get_on_call_privacy_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Every shared version of `unit_id`'s division+month, newest first — only what was saved for `unit_id` when the
    division handles on-call per unit. For admins only, and refused for a unit hidden from them."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    authz.authorize_division_view(user, unit_id)
    division_id = _division_id_for_unit(unit_id, unit_service)
    privacy_service.require_visible(user, unit_id, division_id)
    return service.get_history(unit_id, division_id, month)


@router.post("/scheduling/history/{version}/unpublish", status_code=status.HTTP_204_NO_CONTENT)
def unpublish_on_call_scheduling_version(
    unit_id: UUID, month: str, version: int,
    service: OnCallSchedulingService = Depends(get_on_call_scheduling_service),
    settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Unpublishes every roster the version published — only `unit_id`'s when the division handles on-call per unit."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    division_id = authorize_unit_on_call_write(user, unit_id, authz, unit_service, settings_service)
    try:
        service.unpublish(unit_id, division_id, month, version)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


# --- Generation: proposed shifts for the scheduling page's draft (nothing is saved) ---

@router.get("/dailyStaffing", response_model=OnCallDailyStaffingResponse)
def get_on_call_daily_staffing(
    division_id: UUID, month: str,
    service: OnCallGenerationService = Depends(get_on_call_generation_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Each residents unit's daily-schedule needs the month's on-call roster must leave room for."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.authorize_division(user, division_id)
    return service.get_daily_staffing(division_id, month)


@router.post("/generate", response_model=OnCallGenerationResponse)
def generate_on_call_shifts(
    division_id: UUID,
    month: str,
    data: OnCallGenerationRequest,
    service: OnCallGenerationService = Depends(get_on_call_generation_service),
    settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Proposes shifts for the empty slots of `data.unit_ids`. When the division handles on-call as a whole, only a
    division admin or owner generates it. Per unit, one unit at a time: a unit admin their own, a division admin or
    owner any of the division's."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    authz.authorize_division(user, division_id)
    if settings_service.is_unit_scoped(division_id):
        if len(data.unit_ids) != 1:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"error": "on_call_generation_single_unit", "message": "On-call is handled per unit: generate one unit"},
            )
        authz.authorize_unit(user, data.unit_ids[0])
    else:
        authz.require_division_admin_role(user)
    try:
        return service.generate(division_id, month, data)
    except OnCallGenerationError as e:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": e.code, "message": e.message})


@router.post("/replacements", response_model=OnCallReplacementResponse)
def suggest_on_call_replacements(
    month: str,
    data: OnCallReplacementRequest,
    service: OnCallGenerationService = Depends(get_on_call_generation_service),
    settings_service: OnCallSettingsService = Depends(get_on_call_settings_service),
    unit_service: UnitService = Depends(get_unit_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Suggests who could take one slot of `data.unit_id`, with the fewest changes to the current shifts — to whoever
    may edit the unit's roster."""
    _validate_month(month)
    user = authz.get_logged_in_user_or_raise(current_user)
    division_id = authorize_unit_on_call_write(user, data.unit_id, authz, unit_service, settings_service)
    try:
        return service.suggest_replacements(division_id, month, data)
    except OnCallGenerationError as e:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": e.code, "message": e.message})


def _settings_error_response(error: OnCallSettingsError) -> JSONResponse:
    code = status.HTTP_409_CONFLICT if isinstance(error, OnCallGroupNameConflictError) else status.HTTP_400_BAD_REQUEST
    return JSONResponse(status_code=code, content={"error": error.code, "message": error.message})


# --- On-call station CRUD (division-scoped, admin-only) ---

@router.get("/stations", response_model=list[OnCallStationResponse])
def get_on_call_stations(
    include_deleted: bool = False,
    service: OnCallStationService = Depends(get_on_call_station_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    division_id = _current_user_division_id(user, authz)
    return service.get_all(division_id, include_deleted)


@router.post("/stations", response_model=list[OnCallStationResponse])
def create_on_call_stations(
    data: OnCallStationsCreate,
    service: OnCallStationService = Depends(get_on_call_station_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    division_id = _current_user_division_id(user, authz)
    try:
        return service.create_all(division_id, data, user.id)
    except OnCallStationNameConflictError as e:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"error": e.code, "message": e.message})
    except OnCallSettingsError as e:
        return _settings_error_response(e)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.patch("/stations", response_model=list[OnCallStationResponse])
def update_on_call_stations(
    data: OnCallStationsUpdate,
    service: OnCallStationService = Depends(get_on_call_station_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    division_id = _current_user_division_id(user, authz)
    try:
        return service.update_all(division_id, data)
    except OnCallStationNameConflictError as e:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"error": e.code, "message": e.message})
    except OnCallSettingsError as e:
        return _settings_error_response(e)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.delete("/stations/{station_id}")
def delete_on_call_station(
    station_id: int,
    service: OnCallStationService = Depends(get_on_call_station_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    division_id = _current_user_division_id(user, authz)
    try:
        service.delete(station_id, division_id)
        return {"message": "On-call station deleted successfully"}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


# --- On-call station groups: named buckets of stations (division-scoped, admin-only) ---

@router.get("/stationGroups", response_model=list[OnCallStationGroupResponse])
def get_on_call_station_groups(
    service: OnCallSettingsService = Depends(get_on_call_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    division_id = _current_user_division_id(user, authz)
    return service.get_groups(division_id)


@router.post("/stationGroups", response_model=OnCallStationGroupResponse)
def create_on_call_station_group(
    data: OnCallStationGroupWrite,
    service: OnCallSettingsService = Depends(get_on_call_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    division_id = _current_user_division_id(user, authz)
    try:
        return service.create_group(division_id, data)
    except OnCallSettingsError as e:
        return _settings_error_response(e)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.put("/stationGroups/{group_id}", response_model=OnCallStationGroupResponse)
def replace_on_call_station_group(
    group_id: int,
    data: OnCallStationGroupWrite,
    service: OnCallSettingsService = Depends(get_on_call_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Replaces the group's name and stations; listed stations leave any other group."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    division_id = _current_user_division_id(user, authz)
    try:
        return service.update_group(group_id, division_id, data)
    except OnCallSettingsError as e:
        return _settings_error_response(e)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.delete("/stationGroups/{group_id}")
def delete_on_call_station_group(
    group_id: int,
    service: OnCallSettingsService = Depends(get_on_call_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Deletes the group; its stations stay, in no group."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    division_id = _current_user_division_id(user, authz)
    try:
        service.delete_group(group_id, division_id)
        return {"message": "On-call station group deleted successfully"}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


# --- General on-call settings of the division (e.g. the shift length) ---

@router.get("/generalSettings", response_model=OnCallGeneralSettingsResponse)
def get_on_call_general_settings(
    service: OnCallSettingsService = Depends(get_on_call_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """The defaults when the division never saved its settings."""
    user = authz.get_logged_in_user_or_raise(current_user)
    division_id = _current_user_division_id(user, authz)
    return service.get_general_settings(division_id)


@router.put("/generalSettings", response_model=OnCallGeneralSettingsResponse)
def replace_on_call_general_settings(
    data: OnCallGeneralSettingsWrite,
    service: OnCallSettingsService = Depends(get_on_call_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Any admin may, but changing the scheduling scope or whether units view each other needs a division admin: they
    decide what unit admins may do with each other's units."""
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    division_id = _current_user_division_id(user, authz)
    current = service.get_general_settings(division_id)
    if (
        data.scheduling_scope not in (None, current.scheduling_scope)
        or data.units_can_view_each_other not in (None, current.units_can_view_each_other)
    ):
        authz.require_division_admin_role(user)
    return service.update_general_settings(division_id, data)


# --- Per-unit on-call settings: coverable stations and priority (division-scoped, admin-only) ---

@router.get("/unitSettings", response_model=list[OnCallUnitSettingsResponse])
def get_on_call_unit_settings(
    service: OnCallSettingsService = Depends(get_on_call_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    """Every unit of the division; `stationIds` empty means it can cover every station."""
    user = authz.get_logged_in_user_or_raise(current_user)
    division_id = _current_user_division_id(user, authz)
    return service.get_unit_settings(division_id)


@router.put("/unitSettings/{unit_id}", response_model=OnCallUnitSettingsResponse)
def replace_on_call_unit_settings(
    unit_id: UUID,
    data: OnCallUnitSettingsWrite,
    service: OnCallSettingsService = Depends(get_on_call_settings_service),
    authz: AuthorizationService = Depends(get_authorization_service),
    current_user: dict = Depends(bind_current_user),
):
    user = authz.get_logged_in_user_or_raise(current_user)
    authz.require_admin_role(user)
    division_id = _current_user_division_id(user, authz)
    try:
        return service.update_unit_settings(unit_id, division_id, data)
    except OnCallSettingsError as e:
        return _settings_error_response(e)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
