import enum
import re
import datetime as dt
from datetime import datetime, date
from typing import Annotated, Optional, List, Any, Dict
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, ValidationInfo, field_validator, model_validator


# ==========================================
# BASE MODEL
# ==========================================

class SnakeCaseModel(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def normalize_keys(cls, data):
        if not isinstance(data, dict):
            return data

        normalized = {}
        for key, value in data.items():
            if isinstance(key, str):
                normalized_key = re.sub(r"(?<!^)(?=[A-Z])", "_", key).lower()
                normalized[normalized_key] = value
            else:
                normalized[key] = value

        return normalized


# ==========================================
# ENUMS
# ==========================================

class RecurrenceType(str, enum.Enum):
    weekly = "weekly"
    every_x_days = "every-x-days"
    every_x_weeks = "every-x-weeks"


class UserRole(str, enum.Enum):
    owner = "owner"
    division_admin = "division_admin"
    unit_admin = "unit_admin"
    user = "user"


class StaffRole(str, enum.Enum):
    ATTENDING = "attending"
    RESIDENT = "resident"
    INTERN = "intern"
    NURSE = "nurse"
    CLERK = "clerk"


class SpecialDateType(str, enum.Enum):
    partial_day = "partial_day"
    sabbatical = "sabbatical"
    regular = "regular"


class SubmissionFeature(str, enum.Enum):
    constraints = "constraints"
    on_call = "on_call"
    on_call_constraints = "on_call_constraints"


class ConstraintTypeKind(str, enum.Enum):
    blocking = "blocking"
    preference = "preference"


class ConstraintTypeScope(str, enum.Enum):
    schedule = "schedule"
    on_call = "on_call"


class FridayMode(str, enum.Enum):
    preference = "preference"
    ranking = "ranking"


class OnCallDistributionMode(str, enum.Enum):
    ROTATION_DAILY = "rotation_daily"
    ROTATION_WEEKLY = "rotation_weekly"
    TURNS = "turns"
    MANUAL = "manual"


class OnCallSchedulingScope(str, enum.Enum):
    DIVISION = "division"
    UNIT = "unit"


class UnitMode(str, enum.Enum):
    residents = "residents"
    nursing = "nursing"
    attendings = "attendings"
    interns = "interns"


MAX_FRIDAY_RANK = 5

# On-call constraint scale: 2 = want, 1 = prefer, 0 = can (the default, never
# stored), -1 = prefer not, -2 = can't. A hard on-call type counts as -2.
MIN_ON_CALL_PREFERENCE = -2
MAX_ON_CALL_PREFERENCE = 2


# ==========================================
# ACCOUNT SCHEMAS
# ==========================================

class Account(SnakeCaseModel):
    account_name: str = Field(..., min_length=1, max_length=100)
    country: str = Field(..., min_length=1, max_length=100)
    state: Optional[str] = None
    city: Optional[str] = None
    hospital_name: str = Field(..., min_length=1, max_length=200)


class AccountUpdate(SnakeCaseModel):
    account_name: Optional[str] = Field(None, min_length=1, max_length=100)
    country: Optional[str] = Field(None, min_length=1, max_length=100)
    state: Optional[str] = None
    city: Optional[str] = None
    hospital_name: Optional[str] = Field(None, min_length=1, max_length=200)


class AccountResponse(Account):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: datetime
    updated_at: datetime


# ==========================================
# DIVISION SCHEMAS
# ==========================================

class Division(SnakeCaseModel):
    id: Optional[UUID] = None
    account_id: UUID
    name: str = Field(..., min_length=1, max_length=100)
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class DivisionCreate(Division):
    account_id: UUID
    name: str = Field(..., min_length=1, max_length=100)


class DivisionUpdate(SnakeCaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)


class DivisionResponse(Division):
    model_config = ConfigDict(from_attributes=True)


# ==========================================
# UNIT SCHEMAS
# ==========================================

class Unit(SnakeCaseModel):
    id: Optional[UUID] = None
    division_id: UUID
    name: str = Field(..., min_length=1, max_length=100)
    active: bool = False
    mode: UnitMode = UnitMode.residents
    on_call_color: Optional[str] = None
    # Nurtured units are staffed by the residents rotating there (see models.Unit).
    is_nurtured: bool = False
    min_rotational_residents: Optional[int] = Field(None, ge=0)
    created_at: Optional[datetime] = None


class UnitCreate(Unit):
    division_id: UUID
    name: str = Field(..., min_length=1, max_length=100)


class UnitUpdate(SnakeCaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    active: Optional[bool] = None
    mode: Optional[UnitMode] = None


class UnitResponse(Unit):
    model_config = ConfigDict(from_attributes=True)
    division_id: UUID
    created_at: datetime


# ==========================================
# STAFF ROTATION SCHEMAS (Division level)
# ==========================================


class StaffRotation(SnakeCaseModel):
    name: str = Field(..., min_length=1, max_length=100)


class StaffRotationCreate(StaffRotation):
    division_id: UUID


class StaffRotationUpdate(SnakeCaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)


class StaffRotationResponse(StaffRotation):
    model_config = ConfigDict(from_attributes=True)

    id: int
    division_id: UUID
    # The nurtured unit this rotation staffs; set in the DB only.
    unit_id: Optional[UUID] = None
    created_at: datetime


# ==========================================
# CERTIFICATION SCHEMAS
# ==========================================

class StaffCertification(SnakeCaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    color: Optional[str] = None


class StaffCertificationCreate(StaffCertification):
    unit_id: UUID


class StaffCertificationUpdate(SnakeCaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    color: Optional[str] = None


class StaffCertificationResponse(StaffCertification):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    created_at: datetime


class StaffSettingsResponse(SnakeCaseModel):
    certifications: list[StaffCertificationResponse]
    rotations: list[StaffRotationResponse]

# ==========================================
# STAFF SCHEMAS
# ==========================================


# Rank of a staff member in one on-call station: 1..5, 5 = strongest.
OnCallStationRank = Annotated[int, Field(ge=1, le=5)]
# {"YYYY-MM": {on_call_station_id: rank}} — JSON keys arrive as strings and are coerced to int.
MonthOnCallCertifications = Dict[str, Dict[int, OnCallStationRank]]


class Staff(SnakeCaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    user_id: Optional[UUID] = None
    active_since: Optional[str] = None
    archived_since: Optional[str] = None
    month_rotation: Optional[Dict[str, List[int]]] = {}
    month_certifications: Optional[Dict[str, List[int]]] = {}
    month_on_call_certifications: Optional[MonthOnCallCertifications] = {}


class StaffCreate(Staff):
    unit_id: UUID


class StaffUpdate(SnakeCaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    user_id: Optional[UUID] = None
    active_since: Optional[str] = None
    archived_since: Optional[str] = None
    month_rotation: Optional[Dict[str, List[int]]] = None
    month_certifications: Optional[Dict[str, List[int]]] = None
    month_on_call_certifications: Optional[MonthOnCallCertifications] = None


class StaffResponse(Staff):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    unit_id: UUID
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


# ==========================================
# SENIOR SCHEMAS
# ==========================================

class Senior(SnakeCaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    user_id: Optional[UUID] = None


class SeniorCreate(Senior):
    unit_id: UUID


class SeniorUpdate(SnakeCaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    user_id: Optional[UUID] = None


class SeniorResponse(Senior):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    unit_id: UUID
    created_at: datetime
    created_by: Optional[UUID] = None
    is_deleted: bool = False
    deleted_by: Optional[UUID] = None


# ==========================================
# EXTERNAL ON-CALL PHYSICIAN SCHEMAS
# ==========================================

EXTERNAL_PHYSICIAN_NAME_MAX_LENGTH = 100


def _strip_str(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


class ExternalOnCallPhysicianCreate(SnakeCaseModel):
    unit_id: UUID
    name: str = Field(..., min_length=1, max_length=EXTERNAL_PHYSICIAN_NAME_MAX_LENGTH)
    user_id: Optional[UUID] = None
    activation_date: date

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: Any) -> Any:
        return _strip_str(value)


class ExternalOnCallPhysicianUpdate(SnakeCaseModel):
    """Omitted fields keep their value. user_id may be null (disconnects the
    user); name, activation_date and archived cannot. archived: true archives,
    false unarchives."""
    name: Optional[str] = Field(None, min_length=1, max_length=EXTERNAL_PHYSICIAN_NAME_MAX_LENGTH)
    user_id: Optional[UUID] = None
    activation_date: Optional[date] = None
    archived: Optional[bool] = None

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("name cannot be null")
        return _strip_str(value)

    @field_validator("activation_date", "archived", mode="before")
    @classmethod
    def _not_null(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None:
            raise ValueError(f"{info.field_name} cannot be null")
        return value


class ExternalOnCallPhysicianResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    unit_id: UUID
    name: str
    user_id: Optional[UUID] = None
    activation_date: date
    created_at: datetime
    created_by: Optional[UUID] = None
    archived_at: Optional[datetime] = None
    archived_by: Optional[UUID] = None


# ==========================================
# COLOR SCHEMAS
# ==========================================

# Shared by constraint types and on-call stations (stored as JSONB).
class ConstraintTypeColor(SnakeCaseModel):
    bg: str
    text: str
    border: str
    is_custom: Optional[bool] = False


# ==========================================
# ON-CALL STATION SCHEMAS
# ==========================================

ON_CALL_NUMBER_OF_RESIDENTS_MAX = 50
ON_CALL_INITIALS_MAX_LENGTH = 6
ON_CALL_ROTATION_LENGTH_MAX = 30


def _reject_null(field: str, value: Any) -> Any:
    if value is None:
        raise ValueError(f"{field} cannot be null; omit it to keep the current value")
    return value


def _blank_to_none(value: Any) -> Any:
    """An empty or whitespace-only string means "none"."""
    if isinstance(value, str) and not value.strip():
        return None
    return value.strip() if isinstance(value, str) else value


def _dedupe(values: List[Any]) -> List[Any]:
    return list(dict.fromkeys(values))


class OnCallStationCreate(SnakeCaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    initials: Optional[str] = Field(None, max_length=ON_CALL_INITIALS_MAX_LENGTH)
    color: Optional[ConstraintTypeColor] = None
    number_of_residents: int = Field(1, ge=1, le=ON_CALL_NUMBER_OF_RESIDENTS_MAX)
    requires_independent: bool = False
    open_to_external: bool = False
    distribution_mode: OnCallDistributionMode = OnCallDistributionMode.ROTATION_DAILY
    priority_unit_id: Optional[UUID] = None
    staff_rotation_id: Optional[int] = None
    required_certification_ids: List[int] = Field(default_factory=list)
    rotation_length: int = Field(1, ge=1, le=ON_CALL_ROTATION_LENGTH_MAX)
    rotation_start_date: Optional[date] = None
    rotation_unit_ids: List[UUID] = Field(default_factory=list)

    @field_validator("initials", mode="before")
    @classmethod
    def _blank_initials_to_none(cls, value: Any) -> Any:
        return _blank_to_none(value)

    @field_validator("rotation_unit_ids")
    @classmethod
    def _dedupe_rotation_unit_ids(cls, value: List[UUID]) -> List[UUID]:
        return _dedupe(value)

    @field_validator("required_certification_ids")
    @classmethod
    def _dedupe_certification_ids(cls, value: List[int]) -> List[int]:
        return _dedupe(value)

    @model_validator(mode="after")
    def _turns_needs_priority(self) -> "OnCallStationCreate":
        if self.distribution_mode == OnCallDistributionMode.TURNS and self.priority_unit_id is None:
            raise ValueError("a station distributed by turns needs a priority unit")
        return self


class OnCallStationsCreate(SnakeCaseModel):
    entries: List[OnCallStationCreate]


class OnCallStationUpdateEntry(SnakeCaseModel):
    """Omitted fields keep their value. priority_unit_id and staff_rotation_id
    may be null (none), and so may initials (cleared); number_of_residents, requires_independent, open_to_external, distribution_mode,
    rotation_length, rotation_start_date, rotation_unit_ids and
    required_certification_ids cannot."""
    id: int
    name: Optional[str] = Field(None, min_length=1, max_length=64)
    initials: Optional[str] = Field(None, max_length=ON_CALL_INITIALS_MAX_LENGTH)
    color: Optional[ConstraintTypeColor] = None
    number_of_residents: Optional[int] = Field(None, ge=1, le=ON_CALL_NUMBER_OF_RESIDENTS_MAX)
    requires_independent: Optional[bool] = None
    open_to_external: Optional[bool] = None
    distribution_mode: Optional[OnCallDistributionMode] = None
    priority_unit_id: Optional[UUID] = None
    staff_rotation_id: Optional[int] = None
    required_certification_ids: Optional[List[int]] = None
    rotation_length: Optional[int] = Field(None, ge=1, le=ON_CALL_ROTATION_LENGTH_MAX)
    rotation_start_date: Optional[date] = None
    rotation_unit_ids: Optional[List[UUID]] = None

    @field_validator("initials", mode="before")
    @classmethod
    def _blank_initials_to_none(cls, value: Any) -> Any:
        return _blank_to_none(value)

    @field_validator("number_of_residents", "requires_independent", "open_to_external", "distribution_mode", "rotation_length", "rotation_start_date", "rotation_unit_ids", "required_certification_ids", mode="before")
    @classmethod
    def _reject_null_fields(cls, value: Any, info: Any) -> Any:
        return _reject_null(info.field_name, value)

    @field_validator("rotation_unit_ids")
    @classmethod
    def _dedupe_rotation_unit_ids(cls, value: Optional[List[UUID]]) -> Optional[List[UUID]]:
        return None if value is None else _dedupe(value)

    @field_validator("required_certification_ids")
    @classmethod
    def _dedupe_certification_ids(cls, value: Optional[List[int]]) -> Optional[List[int]]:
        return None if value is None else _dedupe(value)


class OnCallStationsUpdate(SnakeCaseModel):
    entries: List[OnCallStationUpdateEntry] = Field(default_factory=list)
    deleted: List[int] = Field(default_factory=list)


class OnCallStationResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    division_id: UUID
    name: str
    initials: Optional[str] = None
    color: Optional[ConstraintTypeColor] = None
    number_of_residents: int = 1
    requires_independent: bool = False
    open_to_external: bool = False
    distribution_mode: OnCallDistributionMode = OnCallDistributionMode.ROTATION_DAILY
    priority_unit_id: Optional[UUID] = None
    staff_rotation_id: Optional[int] = None
    required_certification_ids: List[int] = Field(default_factory=list)
    rotation_length: int = 1
    rotation_start_date: date
    rotation_unit_ids: List[UUID] = Field(default_factory=list)
    group_id: Optional[int] = None
    group_order: int = 0
    created_at: datetime
    created_by: Optional[UUID] = None
    is_deleted: bool = False
    # Available up to the end of this month; gone from the months after it.
    deleted_at: Optional[datetime] = None


class OnCallStationGroupWrite(SnakeCaseModel):
    """A group's name and its stations, in display order (create, or replace
    on update). A station listed here leaves any other group."""
    name: str = Field(..., min_length=1, max_length=64)
    station_ids: List[int] = Field(default_factory=list)

    @field_validator("station_ids")
    @classmethod
    def _dedupe_station_ids(cls, value: List[int]) -> List[int]:
        return _dedupe(value)


class OnCallStationGroupResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    division_id: UUID
    name: str
    station_ids: List[int] = Field(default_factory=list)


class OnCallUnitSettingsWrite(SnakeCaseModel):
    """`has_on_call_shifts` false: the unit's staff do no on-call shifts in any
    station (then it lists no stations). `station_ids`: the stations the unit
    can cover; empty means every station. `priority_station_ids`: the stations
    where the unit is the priority unit (a station has at most one, so this
    takes it over)."""
    has_on_call_shifts: bool = True
    station_ids: List[int] = Field(default_factory=list)
    priority_station_ids: List[int] = Field(default_factory=list)

    @field_validator("station_ids", "priority_station_ids")
    @classmethod
    def _dedupe_ids(cls, value: List[int]) -> List[int]:
        return _dedupe(value)


class OnCallUnitSettingsResponse(SnakeCaseModel):
    unit_id: UUID
    has_on_call_shifts: bool = True
    station_ids: List[int] = Field(default_factory=list)
    priority_station_ids: List[int] = Field(default_factory=list)


HEX_COLOR_PATTERN = r"^#[0-9a-fA-F]{6}$"


class OnCallUnitColorsWrite(SnakeCaseModel):
    """Unit id -> its "#rrggbb" on-call color. Only the listed units change."""
    colors: Dict[UUID, Annotated[str, StringConstraints(pattern=HEX_COLOR_PATTERN, to_lower=True)]]


class OnCallUnitColorsResponse(SnakeCaseModel):
    colors: Dict[UUID, str]


ON_CALL_SHIFT_LENGTH_DEFAULT_HOURS = 24
ON_CALL_SHIFT_LENGTH_MAX_HOURS = 48


class OnCallGeneralSettingsWrite(SnakeCaseModel):
    """The division's general on-call settings."""
    # How long an on-call shift lasts, in hours (e.g. 21 or 26).
    shift_length_hours: int = Field(..., ge=1, le=ON_CALL_SHIFT_LENGTH_MAX_HOURS)
    # Absent keeps the saved value, for both.
    scheduling_scope: Optional[OnCallSchedulingScope] = None
    units_can_view_each_other: Optional[bool] = None


class OnCallGeneralSettingsResponse(SnakeCaseModel):
    shift_length_hours: int = ON_CALL_SHIFT_LENGTH_DEFAULT_HOURS
    scheduling_scope: OnCallSchedulingScope = OnCallSchedulingScope.DIVISION
    units_can_view_each_other: bool = True


# ==========================================
# STATION SCHEMAS
# ==========================================

class Station(SnakeCaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    is_default: bool = False
    is_secondary: bool = False
    secondary_to: List[int] = Field(default_factory=list)
    certification_id: Optional[int] = None
    bg_color: Optional[str] = None
    border_color: Optional[str] = None
    text_color: Optional[str] = None
    optional: bool = False
    min_staff_members: Optional[int] = None
    min_staff_on_sabbatical: Optional[int] = None
    min_staff_on_half_day: Optional[int] = None
    active_days: Optional[List[int]] = []
    recurrence_type: Optional[RecurrenceType] = None
    recurrence_interval: Optional[int] = None
    recurrence_base_date: Optional[date] = None
    display_order: Optional[int] = None
    enable_stand_by: bool = False
    active_on_sabbatical: bool = False
    active_on_half_day: bool = False
    prefer_day_before_on_call: bool = False


class StationCreate(Station):
    unit_id: UUID
    on_call_station_ids: List[int] = Field(default_factory=list)
    effective_from: date = Field(default_factory=date.today)


class StationUpdate(SnakeCaseModel):
    """Only the fields sent are applied (an explicit null clears a field —
    e.g. recurrence_type: null makes the station manual). Global fields
    (name, colors, display_order) update the station in place. A change to
    any versioned field requires `effective_from` and creates a station
    version from that date (or replaces an unpinned version with the same
    date). A change to a recurrence field (active_days, recurrence_*) can't
    have an `effective_from` before the current month. Omitting
    `on_call_station_ids` keeps the current mappings."""
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    is_default: Optional[bool] = None
    is_secondary: Optional[bool] = None
    secondary_to: Optional[List[int]] = None
    certification_id: Optional[int] = None
    bg_color: Optional[str] = None
    border_color: Optional[str] = None
    text_color: Optional[str] = None
    optional: Optional[bool] = None
    min_staff_members: Optional[int] = None
    min_staff_on_sabbatical: Optional[int] = None
    min_staff_on_half_day: Optional[int] = None
    active_days: Optional[List[int]] = None
    recurrence_type: Optional[RecurrenceType] = None
    recurrence_interval: Optional[int] = None
    recurrence_base_date: Optional[date] = None
    display_order: Optional[int] = None
    enable_stand_by: Optional[bool] = None
    active_on_sabbatical: Optional[bool] = None
    active_on_half_day: Optional[bool] = None
    prefer_day_before_on_call: Optional[bool] = None
    on_call_station_ids: Optional[List[int]] = None
    effective_from: Optional[date] = None


class StationVersionResponse(Station):
    """A station as of one station version: global fields from the station,
    versioned fields from the version."""
    model_config = ConfigDict(from_attributes=True)

    station_id: int
    version: int
    effective_from: date
    is_retired: bool = False
    # Pinned by the returned schedule version (always false for version 0).
    is_pinned: bool = False
    is_deleted: bool = False
    on_call_station_ids: List[int] = Field(default_factory=list)


class StationResponse(Station):
    """Versioned fields are those of the version in effect today (or the
    earliest version when every version starts later)."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    version: int
    effective_from: Optional[date] = None
    is_retired: bool = False
    on_call_station_ids: List[int] = Field(default_factory=list)
    # Versions with effective_from > today ("changes scheduled from DD/MM").
    upcoming_versions: List[StationVersionResponse] = Field(default_factory=list)
    is_deleted: bool = False
    deleted_at: Optional[datetime] = None
    deleted_by: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime


# ==========================================
# SCHEDULE SCHEMAS
# ==========================================

class ScheduleAssignmentEntry(SnakeCaseModel):
    """A staff member (`staff_member_id`) or one of the unit's external
    physicians (`external_physician_id`) — exactly one of the two."""
    staff_member_id: Optional[UUID] = None
    external_physician_id: Optional[UUID] = None
    is_stand_by: bool = False

    @model_validator(mode="after")
    def staff_or_external(self):
        if (self.staff_member_id is None) == (self.external_physician_id is None):
            raise ValueError("Exactly one of staff_member_id or external_physician_id must be set")
        return self


class ScheduleStationEntry(SnakeCaseModel):
    """Either a configured station (`station_id`) or a custom station added
    manually to this schedule only (`custom_name`) — exactly one of the two.
    `display_order` defaults to the configured station's order (custom
    stations: after the last station of the day)."""
    station_id: Optional[int] = None
    custom_name: Optional[str] = Field(None, min_length=1, max_length=100)
    display_order: Optional[int] = None
    assignments: List[ScheduleAssignmentEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def station_or_custom(self):
        if (self.station_id is None) == (self.custom_name is None):
            raise ValueError("Exactly one of station_id or custom_name must be set")
        return self


class ScheduleDayEntry(SnakeCaseModel):
    date: date
    senior_id: Optional[UUID] = None
    stations: List[ScheduleStationEntry] = Field(default_factory=list)


class MonthlyScheduleUpdate(SnakeCaseModel):
    """`days` is the complete desired state of the month — any date missing
    from it has no stations/assignments/senior in the new version."""
    days: List[ScheduleDayEntry] = Field(default_factory=list)
    is_published: bool = False
    # The version the client edited; a save is rejected with 409
    # schedule_version_conflict when it's no longer the latest. Omit to
    # overwrite regardless.
    base_version: Optional[int] = None


class ScheduleStationResponse(ScheduleStationEntry):
    id: int
    display_order: int


class ScheduleDayResponse(ScheduleDayEntry):
    # Narrows the stations to their response form; safe, as responses are never mutated as entries.
    stations: List[ScheduleStationResponse] = Field(default_factory=list)  # type: ignore[assignment]


class ScheduleHistoryResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    version: int
    is_published: bool = False
    published_at: Optional[datetime] = None
    published_by: Optional[UUID] = None
    constraints_version: Optional[int] = None
    on_call_version: Optional[int] = None
    created_at: datetime
    created_by: Optional[UUID] = None


class MonthlyScheduleResponse(SnakeCaseModel):
    """`stations`: per station, every version in effect on some day of the
    month (the one in effect on the 1st plus those with effective_from inside
    the month), plus every version the returned schedule version pins
    (`is_pinned`)."""
    days: List[ScheduleDayResponse]
    stations: List[StationVersionResponse] = Field(default_factory=list)
    version: int
    is_published: bool = False
    published_at: Optional[datetime] = None
    published_by: Optional[UUID] = None
    constraints_version: Optional[int] = None
    on_call_version: Optional[int] = None
    created_at: Optional[datetime] = None


# ==========================================
# ON-CALL SHIFT SCHEMAS
# ==========================================

class OnCallShiftEntry(SnakeCaseModel):
    date: date
    station_assignments: Dict[UUID, int] = Field(default_factory=dict)


class OnCallDayStationEntry(SnakeCaseModel):
    """A change to a unit's stations on a day: `is_added` true adds the
    station, false removes it from what its rotation gives the unit."""
    date: date
    station_id: int
    is_added: bool
    # "Turns" stations: the change re-flows the rest of the month's turns (see OnCallDayStation).
    shifts_turns: bool = False


class OnCallDayStationsWrite(SnakeCaseModel):
    """The unit+month's complete set of day-station changes; it replaces the saved one."""
    entries: List[OnCallDayStationEntry] = Field(default_factory=list)

    @field_validator("entries")
    @classmethod
    def _one_change_per_station_day(cls, value: List[OnCallDayStationEntry]) -> List[OnCallDayStationEntry]:
        seen: set[tuple[date, int]] = set()
        for entry in value:
            key = (entry.date, entry.station_id)
            if key in seen:
                raise ValueError(f"station {entry.station_id} is changed twice on {entry.date.isoformat()}")
            seen.add(key)
        return value


class OnCallDayStationsResponse(SnakeCaseModel):
    unit_id: UUID
    month: str
    version: int = 0
    entries: List[OnCallDayStationEntry] = Field(default_factory=list)


class OnCallDayVersionHistoryResponse(SnakeCaseModel):
    """One saved version of a month's day stations."""
    model_config = ConfigDict(from_attributes=True)

    version: int
    created_at: datetime
    created_by: Optional[UUID] = None


ON_CALL_DAY_NOTE_MAX_LENGTH = 500


class OnCallDayNoteEntry(SnakeCaseModel):
    """A note on a day of the division's on-call roster."""
    date: date
    text: str = Field(..., max_length=ON_CALL_DAY_NOTE_MAX_LENGTH)

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("a day note can't be empty")
        return stripped


class OnCallDayNotesWrite(SnakeCaseModel):
    """The division+month's complete set of day notes; it replaces the saved one."""
    entries: List[OnCallDayNoteEntry] = Field(default_factory=list)

    @field_validator("entries")
    @classmethod
    def _one_note_per_day(cls, value: List[OnCallDayNoteEntry]) -> List[OnCallDayNoteEntry]:
        seen: set[date] = set()
        for entry in value:
            if entry.date in seen:
                raise ValueError(f"{entry.date.isoformat()} has more than one note")
            seen.add(entry.date)
        return value


class OnCallDayNotesResponse(SnakeCaseModel):
    division_id: UUID
    month: str
    entries: List[OnCallDayNoteEntry] = Field(default_factory=list)


class MonthlyOnCallShiftsUpdate(SnakeCaseModel):
    """`entries` is the complete set of dates the month should have — any
    previously-saved date missing from it is treated as deleted (no
    carry-forward); there's no separate tombstone/deleted list."""
    entries: List[OnCallShiftEntry] = Field(default_factory=list)
    is_published: bool = False


class OnCallShiftResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    division_id: UUID
    unit_id: UUID
    date: date
    station_assignments: Dict[UUID, int]
    submitted_assignments: Dict[UUID, int] = Field(default_factory=dict)
    # On-call station id -> how many of its residents were left out of station_assignments because the unit is hidden
    # from the viewer (see OnCallPrivacyService).
    hidden_assignments: Dict[int, int] = Field(default_factory=dict)
    version: int
    created_at: datetime
    created_by: Optional[UUID] = None


class MonthlyOnCallShiftsResponse(SnakeCaseModel):
    shifts: List[OnCallShiftResponse]
    version: int
    is_published: bool = False
    published_at: Optional[date] = None
    published_by: Optional[UUID] = None


class OnCallShiftHistoryResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    version: int
    is_published: bool = False
    published_at: Optional[date] = None
    published_by: Optional[UUID] = None
    created_at: datetime
    created_by: Optional[UUID] = None


# ==========================================
# CONSTRAINT TYPE SCHEMAS
# ==========================================

class ConstraintType(SnakeCaseModel):
    account_id: UUID
    name: str = Field(..., min_length=1, max_length=100)
    color: ConstraintTypeColor
    kind: ConstraintTypeKind = ConstraintTypeKind.blocking
    preference: int = Field(0, ge=-1, le=1)
    created_at: Optional[datetime] = None

    @model_validator(mode="after")
    def _preference_only_on_preference_kind(self):
        if self.kind != ConstraintTypeKind.preference and self.preference != 0:
            raise ValueError("Only a preference constraint type can carry a preference")
        return self


class ConstraintTypeCreate(ConstraintType):
    account_id: UUID


class ConstraintTypeUpdate(SnakeCaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    color: Optional[ConstraintTypeColor] = None
    kind: Optional[ConstraintTypeKind] = None
    preference: Optional[int] = Field(None, ge=-1, le=1)


class OnCallConstraintTypeCreate(SnakeCaseModel):
    """An on-call constraint type is always a hard "can't" reason (vacation,
    army, ...), so only its name and color are set."""
    account_id: UUID
    name: str = Field(..., min_length=1, max_length=100)
    color: ConstraintTypeColor


class OnCallConstraintTypeUpdate(SnakeCaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    color: Optional[ConstraintTypeColor] = None


class ConstraintTypeResponse(ConstraintType):
    model_config = ConfigDict(from_attributes=True)

    id: int
    account_id: UUID
    scope: ConstraintTypeScope = ConstraintTypeScope.schedule
    # Stored types may have no color, though a new one must be given one.
    color: Optional[ConstraintTypeColor] = None  # type: ignore[assignment]
    created_at: datetime
    updated_at: datetime
    is_deleted: bool = False


# ==========================================
# SPECIAL DATE (HOLIDAY) SCHEMAS
# ==========================================

class SpecialDateBase(SnakeCaseModel):
    date: date
    label: str = Field(..., min_length=1, max_length=200)
    type: SpecialDateType


class SpecialDateResponse(SpecialDateBase):
    model_config = ConfigDict(from_attributes=True)

    account_id: UUID
    created_at: datetime
    created_by: Optional[UUID] = None
    updated_at: datetime
    updated_by: Optional[UUID] = None


class SpecialDateBulkEntry(SpecialDateBase):
    pass


class SpecialDatesBulkUpdate(SnakeCaseModel):
    upserts: List[SpecialDateBulkEntry] = []
    delete_dates: List[date] = []


# ==========================================
# CONSTRAINT SCHEMAS
# ==========================================

class ConstraintEntry(SnakeCaseModel):
    # None marks the date's Friday-rank entry, whose ranks are in staff_member_ranks.
    type_id: Optional[int] = None
    date: date
    staff_member_ids: List[UUID] = Field(default_factory=list)
    staff_member_ranks: Dict[UUID, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ranks_only_on_rank_entry(self):
        if self.type_id is not None and self.staff_member_ranks:
            raise ValueError("Ranks are only allowed on the Friday-rank entry (type_id null)")
        if not set(self.staff_member_ranks) <= set(self.staff_member_ids):
            raise ValueError("Every ranked staff member must be listed in staff_member_ids")
        if any(rank < 1 or rank > MAX_FRIDAY_RANK for rank in self.staff_member_ranks.values()):
            raise ValueError(f"Ranks must be between 1 and {MAX_FRIDAY_RANK}")
        return self


class MonthlyConstraintsUpdate(SnakeCaseModel):
    entries: List[ConstraintEntry]


def _validate_on_call_value(type_id: Optional[int], preference: Optional[int], allow_empty: bool) -> None:
    if type_id is not None and preference is not None:
        raise ValueError("An on-call constraint is either a preference or a constraint type, not both")
    if not allow_empty and type_id is None and preference is None:
        raise ValueError("An on-call constraint needs a preference or a constraint type")
    if preference == 0:
        raise ValueError("Preference 0 (can) is the default and is not stored")


class ConstraintResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    type_id: Optional[int] = None
    date: date
    staff_member_ids: List[UUID]
    submitted_staff_member_ids: List[UUID] = Field(default_factory=list)
    staff_member_ranks: Dict[UUID, int] = Field(default_factory=dict)
    version: int
    created_at: datetime
    created_by: Optional[UUID] = None


# ==========================================
# ON-CALL CONSTRAINT SCHEMAS
# ==========================================

class OnCallConstraintEntry(SnakeCaseModel):
    date: date
    # Exactly one of: a hard on-call constraint type (counts as can't), or a scale preference.
    type_id: Optional[int] = None
    preference: Optional[int] = Field(None, ge=MIN_ON_CALL_PREFERENCE, le=MAX_ON_CALL_PREFERENCE)
    staff_member_ids: List[UUID] = Field(default_factory=list)

    @model_validator(mode="after")
    def _type_xor_preference(self):
        _validate_on_call_value(self.type_id, self.preference, allow_empty=False)
        return self


class MonthlyOnCallConstraintsUpdate(SnakeCaseModel):
    entries: List[OnCallConstraintEntry]


class OnCallConstraintResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    date: date
    type_id: Optional[int] = None
    preference: Optional[int] = None
    staff_member_ids: List[UUID]
    submitted_staff_member_ids: List[UUID] = Field(default_factory=list)
    version: int
    created_at: datetime
    created_by: Optional[UUID] = None


class OnCallConstraintHistoryResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    version: int
    created_at: datetime
    created_by: Optional[UUID] = None


class ConstraintUserComment(SnakeCaseModel):
    date: Optional[dt.date] = None  # None => the month's general comment
    comment: str


class ConstraintUserComments(SnakeCaseModel):
    staff_member_id: UUID
    comments: List[ConstraintUserComment]


class MonthlyConstraintsResponse(SnakeCaseModel):
    constraints: List[ConstraintResponse]
    user_comments: List[ConstraintUserComments]


class MonthlyOnCallConstraintsResponse(SnakeCaseModel):
    constraints: List[OnCallConstraintResponse]
    user_comments: List[ConstraintUserComments]
    # The unit's on-call constraints version these are (0: none saved yet) — what a save's `base_version` names.
    version: int = 0


class PullSubmissionsResponse(SnakeCaseModel):
    constraints: List[ConstraintResponse]
    user_comments: List[ConstraintUserComments]


class ConstraintHistoryResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    version: int
    created_at: datetime
    created_by: Optional[UUID] = None


# ==========================================
# SUBMISSION WINDOW SCHEMAS (shared: constraints + on-call)
# ==========================================

class SubmissionWindowUpdate(SnakeCaseModel):
    unit_id: UUID
    month: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    # None keeps the month's current Friday mode.
    friday_mode: Optional[FridayMode] = None


class PullInformationEntry(SnakeCaseModel):
    pulled_at: Optional[datetime] = None
    pulled_by: Optional[UUID] = None

    @field_validator("pulled_at", mode="before")
    @classmethod
    def _parse_pulled_at(cls, value):
        # Postgres renders a timestamptz's UTC offset as "+00" (no minutes)
        # when a value written straight from SQL (e.g. jsonb_build_object)
        # lands in this jsonb column — stricter than pydantic-core's
        # RFC3339 parser accepts, though datetime.fromisoformat handles it.
        if isinstance(value, str):
            return datetime.fromisoformat(value)
        return value


class OnCallSubmissionWindowUpdate(SnakeCaseModel):
    """The on-call constraints' own submission window (no Friday mode)."""
    unit_id: UUID
    month: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None


class OnCallSubmissionWindowResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    month: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    updated_by: Optional[UUID] = None
    pull_information: Dict[SubmissionFeature, PullInformationEntry] = {}
    created_at: datetime
    updated_at: datetime


class SubmissionWindowResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    month: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    updated_by: Optional[UUID] = None
    pull_information: Dict[SubmissionFeature, PullInformationEntry] = {}
    friday_mode: FridayMode = FridayMode.preference
    created_at: datetime
    updated_at: datetime


# ==========================================
# STAFF MEMBER SUBMISSION SCHEMAS (member-facing, shared: constraints + on-call)
# ==========================================

class StaffMemberSubmissionEntry(SnakeCaseModel):
    date: Optional[dt.date] = None  # None => the month's general-comment row
    constraint_type_id: Optional[int] = None
    comment: Optional[str] = Field(None, max_length=1024)
    rank: Optional[int] = Field(None, ge=1, le=MAX_FRIDAY_RANK)

    @model_validator(mode="after")
    def _rank_without_type(self):
        if self.rank is not None and (self.date is None or self.constraint_type_id is not None):
            raise ValueError("A Friday rank needs a date and no constraint type")
        return self


class MemberMonthlySubmissionUpdate(SnakeCaseModel):
    entries: List[StaffMemberSubmissionEntry]


# ==========================================
# STAFF MEMBER ON-CALL SUBMISSION SCHEMAS (member-facing, on-call constraints only)
# ==========================================

class OnCallSubmissionEntry(SnakeCaseModel):
    date: Optional[dt.date] = None  # None => the month's general-comment row
    # At most one of: a scale preference, or a hard on-call constraint type (counts as can't).
    preference: Optional[int] = Field(None, ge=MIN_ON_CALL_PREFERENCE, le=MAX_ON_CALL_PREFERENCE)
    constraint_type_id: Optional[int] = None
    comment: Optional[str] = Field(None, max_length=1024)

    @model_validator(mode="after")
    def _valid_value(self):
        _validate_on_call_value(self.constraint_type_id, self.preference, allow_empty=True)
        if self.date is None and (self.preference is not None or self.constraint_type_id is not None):
            raise ValueError("An on-call constraint needs a date")
        return self


class MemberMonthlyOnCallSubmissionUpdate(SnakeCaseModel):
    entries: List[OnCallSubmissionEntry]


class OnCallSubmissionResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    # Exactly one is set: the submitter is a staff member or an external on-call physician.
    staff_member_id: Optional[UUID] = None
    external_physician_id: Optional[UUID] = None
    month: str
    date: Optional[dt.date] = None
    preference: Optional[int] = None
    constraint_type_id: Optional[int] = None
    comment: Optional[str] = None
    submitted_empty: bool = False
    created_at: datetime
    updated_at: datetime


# ==========================================
# CONSTRAINTS SUBMISSION SCHEMAS (member-facing)
# ==========================================

class ConstraintSubmissionEntry(SnakeCaseModel):
    date: Optional[dt.date] = None  # None => the month's general-comment row
    type_id: Optional[int] = None
    comment: Optional[str] = Field(None, max_length=1024)

class StaffSubmissionStatusResponse(SnakeCaseModel):
    staff_member_id: UUID
    name: str
    submitted: bool


class OnCallSubmissionStatusResponse(SnakeCaseModel):
    """A staff member's or an external on-call physician's — exactly one id is set."""
    staff_member_id: Optional[UUID] = None
    external_physician_id: Optional[UUID] = None
    name: str
    submitted: bool


class StaffMemberSubmissionResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    staff_member_id: UUID
    month: str
    date: Optional[dt.date] = None
    constraint_type_id: Optional[int] = None
    # Legacy, read-only: on-call station requests from before the on-call constraints form.
    on_call_station_id: Optional[int] = None
    comment: Optional[str] = None
    rank: Optional[int] = None
    submitted_empty: bool = False
    created_at: datetime
    updated_at: datetime


# ==========================================
# USER SCHEMAS
# ==========================================

class User(SnakeCaseModel):
    id: Optional[UUID] = None
    division_id: Optional[UUID] = None
    unit_id: Optional[UUID] = None
    name: str = Field(..., min_length=1, max_length=100)
    email: EmailStr
    firebase_uid: Optional[str] = None
    staff_role: Optional[StaffRole] = None
    role: UserRole = UserRole.user
    is_active: bool = True
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class UserCreate(User):
    division_id: Optional[UUID] = None
    unit_id: Optional[UUID] = None


class UserUpdate(SnakeCaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    email: Optional[EmailStr] = None
    division_id: Optional[UUID] = None
    unit_id: Optional[UUID] = None
    staff_role: Optional[StaffRole] = None
    role: Optional[UserRole] = None
    is_active: Optional[bool] = None


class UserResponse(User):
    model_config = ConfigDict(from_attributes=True)
    hospital_name: Optional[str] = None
    division_name: Optional[str] = None
    unit_name: Optional[str] = None
    account_id: Optional[UUID] = None
    # None when not applicable (no unit, or no staff_members row for this
    # user in it — e.g. a pure admin account); True/False otherwise.
    constraints_submitted_this_month: Optional[bool] = None


# --- Shared on-call scheduling versions: one save of the scheduling page ---

class OnCallSchedulingEntityWrite(SnakeCaseModel):
    """One unit's entity (constraints, roster or day stations) in a scheduling save. `base_version` is the version
    of it the client loaded (the `version` its GET returned; 0 when nothing was saved yet): the save is refused with
    409 on_call_version_conflict when it's no longer the latest. Omit it to overwrite regardless."""
    unit_id: UUID
    base_version: Optional[int] = Field(None, ge=0)


class OnCallSchedulingConstraintsWrite(OnCallSchedulingEntityWrite):
    entries: List[OnCallConstraintEntry]


class OnCallSchedulingRosterWrite(OnCallSchedulingEntityWrite):
    """A unit's complete month (see MonthlyOnCallShiftsUpdate)."""
    entries: List[OnCallShiftEntry] = Field(default_factory=list)


class OnCallSchedulingDayStationsWrite(OnCallDayStationsWrite, OnCallSchedulingEntityWrite):
    pass


class OnCallSchedulingSave(SnakeCaseModel):
    """Everything the scheduling page saves, written together under one shared version. `is_published` publishes
    every roster in `rosters`."""
    account_id: UUID
    constraints: Optional[OnCallSchedulingConstraintsWrite] = None
    rosters: List[OnCallSchedulingRosterWrite] = Field(default_factory=list)
    day_stations: List[OnCallSchedulingDayStationsWrite] = Field(default_factory=list)
    is_published: bool = False


class OnCallSchedulingSaveResponse(SnakeCaseModel):
    version: int


class OnCallSchedulingVersionEntityResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    unit_id: UUID
    kind: str


class OnCallSchedulingHistoryResponse(SnakeCaseModel):
    """One shared version of a division+month: what it saved, and whose rosters it published."""
    version: int
    created_at: datetime
    created_by: Optional[UUID] = None
    entities: List[OnCallSchedulingVersionEntityResponse] = Field(default_factory=list)
    published_unit_ids: List[UUID] = Field(default_factory=list)
