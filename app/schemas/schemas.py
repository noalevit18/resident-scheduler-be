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


class StaffType(str, enum.Enum):
    RESIDENT = "resident"
    INTERN = "intern"
    ADDITIONAL = "additional"


class StationAssigneeType(str, enum.Enum):
    RESIDENT = "resident"
    ATTENDING = "attending"
    INTERN = "intern"
    ADDITIONAL = "additional"
    # A nurtured unit's external on-call physicians: a station's own type or an extra one.
    EXTERNAL = "external"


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


HEX_COLOR_PATTERN = r"^#[0-9a-fA-F]{6}$"


class UnitSettingsWrite(SnakeCaseModel):
    """The settings a unit's admin manages; replaces them all."""
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    # The unit's "#rrggbb" color in the on-call schedule; None: the default one.
    on_call_color: Optional[Annotated[str, StringConstraints(pattern=HEX_COLOR_PATTERN, to_lower=True)]] = None
    # Nurtured units only.
    min_rotational_residents: Optional[int] = Field(None, ge=0)
    # Privacy mode (regular units only): only the unit itself and the permitted units see its daily schedule.
    is_schedule_private: bool = False
    permitted_unit_ids: List[UUID] = Field(default_factory=list)


class UnitSettingsResponse(UnitSettingsWrite):
    unit_id: UUID
    is_nurtured: bool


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


# ==========================================
# ADDITIONAL STAFF TYPE SCHEMAS (Unit level)
# ==========================================

class AdditionalStaffTypeUpdate(SnakeCaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class AdditionalStaffTypeCreate(AdditionalStaffTypeUpdate):
    unit_id: UUID


class AdditionalStaffTypeResponse(SnakeCaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_id: UUID
    name: str
    # Deleted types are listed too: past months still show their names.
    is_deleted: bool


class StaffSettingsResponse(SnakeCaseModel):
    certifications: list[StaffCertificationResponse]
    rotations: list[StaffRotationResponse]

# ==========================================
# STAFF SCHEMAS
# ==========================================


# Rank of a staff member in one on-call station: 1..5. No longer used: any rank means certified.
OnCallStationRank = Annotated[int, Field(ge=1, le=5)]
# {"YYYY-MM": {on_call_station_id: rank}} — JSON keys arrive as strings and are coerced to int.
OnCallCertifications = Dict[int, OnCallStationRank]
MonthOnCallCertifications = Dict[str, OnCallCertifications]
# How many on-call shifts a month the generator best gives a resident (a month has at most 31 days).
PreferredOnCallShiftCount = Annotated[int, Field(ge=0, le=31)]


class Staff(SnakeCaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    staff_type: StaffType = StaffType.RESIDENT
    # One of the unit's own types; only with the type "additional".
    additional_staff_type_id: Optional[int] = None
    user_id: Optional[UUID] = None
    active_since: Optional[str] = None
    archived_since: Optional[str] = None
    month_rotation: Optional[Dict[str, List[int]]] = {}
    month_certifications: Optional[Dict[str, List[int]]] = {}
    month_on_call_certifications: Optional[MonthOnCallCertifications] = {}
    month_preferred_on_call_stations: Optional[Dict[str, List[int]]] = {}
    month_preferred_on_call_shift_count: Optional[Dict[str, PreferredOnCallShiftCount]] = {}


class StaffCreate(Staff):
    unit_id: UUID


class StaffUpdate(SnakeCaseModel):
    """`staff_type` can't turn a resident into another type or back."""
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    staff_type: Optional[StaffType] = None
    additional_staff_type_id: Optional[int] = None
    user_id: Optional[UUID] = None
    active_since: Optional[str] = None
    archived_since: Optional[str] = None
    month_rotation: Optional[Dict[str, List[int]]] = None
    month_certifications: Optional[Dict[str, List[int]]] = None
    month_on_call_certifications: Optional[MonthOnCallCertifications] = None
    month_preferred_on_call_stations: Optional[Dict[str, List[int]]] = None
    month_preferred_on_call_shift_count: Optional[Dict[str, PreferredOnCallShiftCount]] = None


class PreferredOnCallStationsUpdate(SnakeCaseModel):
    """One month's preferred on-call stations of several staff members: each one's whole list, by staff member id."""
    month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    station_ids_by_member: Dict[UUID, List[int]] = Field(..., min_length=1)


class PreferredOnCallShiftCountUpdate(SnakeCaseModel):
    """One month's preferred number of on-call shifts of several staff members, by staff member id (null: none)."""
    month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    shift_count_by_member: Dict[UUID, Optional[PreferredOnCallShiftCount]] = Field(..., min_length=1)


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
    on_call_certifications: OnCallCertifications = Field(default_factory=dict)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: Any) -> Any:
        return _strip_str(value)


class ExternalOnCallPhysicianUpdate(SnakeCaseModel):
    """Omitted fields keep their value. user_id may be null (disconnects the
    user); name, activation_date, on_call_certifications and archived cannot. archived: true archives,
    false unarchives."""
    name: Optional[str] = Field(None, min_length=1, max_length=EXTERNAL_PHYSICIAN_NAME_MAX_LENGTH)
    user_id: Optional[UUID] = None
    activation_date: Optional[date] = None
    on_call_certifications: Optional[OnCallCertifications] = None
    archived: Optional[bool] = None

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("name cannot be null")
        return _strip_str(value)

    @field_validator("activation_date", "on_call_certifications", "archived", mode="before")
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
    on_call_certifications: OnCallCertifications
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

class StationAssigneeRef(SnakeCaseModel):
    """A kind of staff: a built-in type, or — with `additional_staff_type_id` — one of the unit's own types."""
    type: StationAssigneeType
    additional_staff_type_id: Optional[int] = None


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
    include_in_generation: bool = True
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
    assignee_type: StationAssigneeType = StationAssigneeType.RESIDENT
    # One of the unit's own staff types; only with the type "additional".
    additional_staff_type_id: Optional[int] = None
    # Other kinds of staff who may also staff the station (never residents: they're always the station's own type).
    extra_assignee_types: List[StationAssigneeRef] = Field(default_factory=list)
    # The nurtured unit the station sends its residents to.
    related_unit_id: Optional[UUID] = None
    # A nurtured unit's station populated from other units' stations (`pulled_station_ids`) related to the unit.
    pull_from_units: bool = False
    pulled_station_ids: List[int] = Field(default_factory=list)


class StationCreate(Station):
    unit_id: UUID
    on_call_station_ids: List[int] = Field(default_factory=list)
    effective_from: date = Field(default_factory=date.today)

    @model_validator(mode="after")
    def default_include_in_generation(self) -> "StationCreate":
        """Unless stated, only residents' stations are filled by the generator, except those pulled from other units."""
        if "include_in_generation" not in self.model_fields_set:
            self.include_in_generation = self.assignee_type == StationAssigneeType.RESIDENT and not self.pull_from_units
        return self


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
    include_in_generation: Optional[bool] = None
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
    assignee_type: Optional[StationAssigneeType] = None
    additional_staff_type_id: Optional[int] = None
    extra_assignee_types: Optional[List[StationAssigneeRef]] = None
    related_unit_id: Optional[UUID] = None
    pull_from_units: Optional[bool] = None
    pulled_station_ids: Optional[List[int]] = None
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


class RelatedStationResponse(SnakeCaseModel):
    """Another unit's station that sends its residents to the unit."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    unit_id: UUID
    unit_name: str


# ==========================================
# SCHEDULE SCHEMAS
# ==========================================

class ScheduleAssignmentEntry(SnakeCaseModel):
    """A staff member (`staff_member_id`), one of the unit's external
    physicians (`external_physician_id`) or one of its seniors (`senior_id`)
    — exactly one of the three."""
    staff_member_id: Optional[UUID] = None
    external_physician_id: Optional[UUID] = None
    senior_id: Optional[UUID] = None
    is_stand_by: bool = False

    @model_validator(mode="after")
    def exactly_one_assignee(self):
        if sum(i is not None for i in (self.staff_member_id, self.external_physician_id, self.senior_id)) != 1:
            raise ValueError("Exactly one of staff_member_id, external_physician_id or senior_id must be set")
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


class PulledStationDay(SnakeCaseModel):
    """Who the connected stations send to one of the unit's stations on a day. No one: none of them sends anybody."""
    date: date
    station_id: int
    staff_member_ids: List[UUID] = Field(default_factory=list)


class PulledAssignmentsResponse(SnakeCaseModel):
    """What a nurtured unit's stations pull from the other units' published schedules of a month. A station's day is
    left out when no connected unit has a published schedule. `unpublished_unit_ids`: the connected units without one."""
    days: List[PulledStationDay] = Field(default_factory=list)
    unpublished_unit_ids: List[UUID] = Field(default_factory=list)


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
    """A note on a day of the on-call roster."""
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
    """The month's complete set of day notes — the division's or a unit's; it replaces the saved one."""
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
    # Set when on-call is handled per unit: the unit whose notes these are.
    unit_id: Optional[UUID] = None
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
    # On-call only: the number of shifts the submitter would like this month, shown with their comments.
    preferred_shift_count: Optional[int] = None


class MonthlyConstraintsResponse(SnakeCaseModel):
    constraints: List[ConstraintResponse]
    user_comments: List[ConstraintUserComments]


class MonthlyOnCallConstraintsResponse(SnakeCaseModel):
    constraints: List[OnCallConstraintResponse]
    user_comments: List[ConstraintUserComments]
    # The unit's on-call constraints version these are (0: none saved yet) — what a save's `base_version` names.
    version: int = 0


class RotatedOutConstraintResponse(SnakeCaseModel):
    """A constraint, or a date's Friday ranks (`type_id` null), of residents rotating out to nurtured unit `unit_id`."""
    unit_id: UUID
    type_id: Optional[int] = None
    date: date
    staff_member_ids: List[UUID]
    staff_member_ranks: Dict[UUID, int] = Field(default_factory=dict)


class RotatedOutConstraintsResponse(SnakeCaseModel):
    constraints: List[RotatedOutConstraintResponse]
    user_comments: List[ConstraintUserComments]


class PullSubmissionsResponse(SnakeCaseModel):
    constraints: List[ConstraintResponse]
    user_comments: List[ConstraintUserComments]


class SubmittedOnCallShiftResponse(SnakeCaseModel):
    """An on-call shift a staff member submitted with their daily requests. `unit_id`: the member's own unit, whose
    roster holds their shifts."""
    unit_id: UUID
    staff_member_id: UUID
    date: dt.date
    on_call_station_id: int


class OnCallSubmitterResponse(SnakeCaseModel):
    """A staff member who submitted their daily requests for the month, with their own unit (whose roster holds their
    shifts)."""
    unit_id: UUID
    staff_member_id: UUID


class OnCallShiftsPullResponse(SnakeCaseModel):
    """A pull of the submitted on-call shifts: the shifts, and who submitted — whose roster shifts are replaced by
    theirs, none included."""
    shifts: List[SubmittedOnCallShiftResponse]
    submitters: List[OnCallSubmitterResponse]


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
    # The on-call shift the member submits for the date — independent of the constraint type.
    on_call_station_id: Optional[int] = None
    comment: Optional[str] = Field(None, max_length=1024)
    rank: Optional[int] = Field(None, ge=1, le=MAX_FRIDAY_RANK)

    @model_validator(mode="after")
    def _rank_without_type(self):
        if self.rank is not None and (self.date is None or self.constraint_type_id is not None):
            raise ValueError("A Friday rank needs a date and no constraint type")
        if self.on_call_station_id is not None and self.date is None:
            raise ValueError("An on-call shift needs a date")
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
    # The general row's only: the number of on-call shifts the submitter would like this month.
    preferred_shift_count: Optional[PreferredOnCallShiftCount] = None

    @model_validator(mode="after")
    def _valid_value(self):
        _validate_on_call_value(self.constraint_type_id, self.preference, allow_empty=True)
        if self.date is None and (self.preference is not None or self.constraint_type_id is not None):
            raise ValueError("An on-call constraint needs a date")
        if self.date is not None and self.preferred_shift_count is not None:
            raise ValueError("The preferred number of shifts goes with the general comment (date=null)")
        return self


class OnCallDatedComment(SnakeCaseModel):
    date: dt.date
    comment: Optional[str] = Field(None, max_length=1024)


class OnCallSubmissionCommentsUpdate(SnakeCaseModel):
    """An admin's edit of a submitter's comments: exactly one of the two ids is set. `dated_comments` change only the
    dates the submitter already has an entry for; a missing or empty comment clears it. For someone who hasn't
    submitted, it adds their general comment and number of shifts without counting as their submission."""
    staff_member_id: Optional[UUID] = None
    external_physician_id: Optional[UUID] = None
    general_comment: Optional[str] = Field(None, max_length=1024)
    preferred_shift_count: Optional[PreferredOnCallShiftCount] = None
    dated_comments: List[OnCallDatedComment] = Field(default_factory=list)

    @model_validator(mode="after")
    def _one_submitter(self):
        if (self.staff_member_id is None) == (self.external_physician_id is None):
            raise ValueError("Give exactly one of staff_member_id and external_physician_id")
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
    preferred_shift_count: Optional[int] = None
    # Added by an admin for someone who hasn't submitted: not a submission.
    added_by_admin: bool = False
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
    # The on-call shift the member submitted for the date.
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


# --- On-call generation: the scheduling page's draft in, proposed shifts out ---

ON_CALL_PREFERENCE_VALUES = {-2, -1, 1, 2}


class OnCallGenerationResident(SnakeCaseModel):
    """A resident (or external on-call physician) of the division as the page has them. `is_generated`: new shifts
    may be given to them (their unit is being generated); otherwise only their current shifts count.
    `eligible_station_ids`: the stations they may take — certified and covered by their
    unit. `preferred_station_ids`: of those, the only ones the generator gives them this month (empty: any of them).
    `preferred_shift_count`: how many shifts this month, the current ones included, they're best given (null: their fair
    share; an external physician's, only the days they want — with it, other days they can take make up the rest).
    `preferences`: their on-call scale by date (2 = want, 1 = prefer, -1 = prefer not, -2 = can't; "can"
    omitted)."""
    id: UUID
    unit_id: UUID
    is_external: bool = False
    is_generated: bool = True
    eligible_station_ids: List[int] = Field(default_factory=list)
    preferred_station_ids: List[int] = Field(default_factory=list)
    preferred_shift_count: Optional[PreferredOnCallShiftCount] = None
    preferences: Dict[date, int] = Field(default_factory=dict)

    @field_validator("preferences")
    @classmethod
    def _known_preferences(cls, value: Dict[date, int]) -> Dict[date, int]:
        unknown = set(value.values()) - ON_CALL_PREFERENCE_VALUES
        if unknown:
            raise ValueError(f"Unknown on-call preference(s): {sorted(unknown)}")
        return value


class OnCallGenerationSlot(SnakeCaseModel):
    """A station a generated unit populates on a day, and how many more residents it needs. `priority_unit_id`: the
    station's priority unit, whose residents asking for the day may take it instead. `turn_unit_ids`: a "turns"
    station's day still to give — the generator gives it to one of these units, balancing their turns (`unit_id`: the
    one whose turn it is). `is_optional`: a day of a unit not generated (`unit_id`) that the station's generated
    priority unit may take for its residents (an external physician making up their number of shifts) — only they take
    it, and left empty, nothing's missing."""
    date: date
    station_id: int
    unit_id: UUID
    priority_unit_id: Optional[UUID] = None
    required: int = Field(..., ge=1, le=ON_CALL_NUMBER_OF_RESIDENTS_MAX)
    turn_unit_ids: List[UUID] = Field(default_factory=list)
    is_optional: bool = False


class OnCallGenerationShift(SnakeCaseModel):
    """A shift — one the page already has (kept as is), or one the generator proposes."""
    resident_id: UUID
    unit_id: UUID
    date: date
    station_id: Optional[int] = None


class OnCallGenerationRequest(SnakeCaseModel):
    """`unit_ids`: the units whose empty slots are filled. `fixed_shifts`: the month's current shifts of every unit."""
    unit_ids: List[UUID] = Field(..., min_length=1)
    residents: List[OnCallGenerationResident] = Field(default_factory=list)
    slots: List[OnCallGenerationSlot] = Field(default_factory=list)
    fixed_shifts: List[OnCallGenerationShift] = Field(default_factory=list)

    @field_validator("unit_ids")
    @classmethod
    def _dedupe_units(cls, value: List[UUID]) -> List[UUID]:
        return _dedupe(value)


class OnCallUnfilledSlot(SnakeCaseModel):
    date: date
    station_id: int
    unit_id: UUID
    missing: int


class OnCallResidentDay(SnakeCaseModel):
    resident_id: UUID
    unit_id: UUID
    date: date


class OnCallUnhonoredWant(OnCallResidentDay):
    """`reason`: "no_slot" — no slot the resident could take that day (no station of their unit they're eligible for
    that day — e.g. another unit's turn — or next to a current shift); "conflict" — there was, but other residents'
    wants or the hard rules (no two days in a row) left it to someone else."""
    reason: str


class OnCallIdleResident(SnakeCaseModel):
    """A generated unit's resident no shift could go to. `reason`: "no_eligible_station" — eligible (certified,
    covered by their unit) for none of the stations their unit populates; "no_open_day" —
    eligible, but "can't" (or next to a current shift) on every one of those days."""
    resident_id: UUID
    unit_id: UUID
    reason: str


class OnCallStaffingShortage(SnakeCaseModel):
    """A day a unit's daily schedule may lack residents: `available` of the `required`."""
    unit_id: UUID
    date: date
    available: int
    required: int


class OnCallShiftCountMiss(SnakeCaseModel):
    """A resident given another number of shifts this month (`given`, the current ones included) than the one preferred
    for them."""
    resident_id: UUID
    unit_id: UUID
    preferred: int
    given: int


class OnCallGenerationStatus(str, enum.Enum):
    OPTIMAL = "optimal"
    FEASIBLE = "feasible"


class OnCallGenerationResponse(SnakeCaseModel):
    """The proposed shifts (only new ones) and what the generator couldn't avoid."""
    status: OnCallGenerationStatus
    shifts: List[OnCallGenerationShift] = Field(default_factory=list)
    unfilled_slots: List[OnCallUnfilledSlot] = Field(default_factory=list)
    unhonored_wants: List[OnCallUnhonoredWant] = Field(default_factory=list)
    prefer_not_shifts: List[OnCallResidentDay] = Field(default_factory=list)
    # Each sandwich's middle day off.
    sandwich_days: List[OnCallResidentDay] = Field(default_factory=list)
    daily_staffing_shortages: List[OnCallStaffingShortage] = Field(default_factory=list)
    nurtured_shortages: List[OnCallStaffingShortage] = Field(default_factory=list)
    idle_residents: List[OnCallIdleResident] = Field(default_factory=list)
    shift_count_misses: List[OnCallShiftCountMiss] = Field(default_factory=list)


# --- On-call replacements: who could take a single slot, with the fewest changes to the current shifts ---

class OnCallReplacementCurrentShift(OnCallGenerationShift):
    """One of the month's shifts. `is_movable`: an option may give it to someone else of its unit (the slot's)."""
    is_movable: bool = False


class OnCallReplacementRequest(SnakeCaseModel):
    """The slot to fill on `date` at `station_id`, of `unit_id`. `leaving_resident_id`: who is replaced — its
    current resident, or one already taken off that day (e.g. with the station they were on); none: just an empty slot. `residents`: the unit's. `current_shifts`: the month's, of every unit (the left one included)."""
    date: date
    station_id: int
    unit_id: UUID
    leaving_resident_id: Optional[UUID] = None
    residents: List[OnCallGenerationResident] = Field(default_factory=list)
    current_shifts: List[OnCallReplacementCurrentShift] = Field(default_factory=list)


class OnCallReplacementLoad(SnakeCaseModel):
    """A resident's shifts in the month before and after an option."""
    resident_id: UUID
    unit_id: UUID
    shifts_before: int
    shifts_after: int
    weekend_shifts_before: int
    weekend_shifts_after: int


class OnCallReplacementOption(SnakeCaseModel):
    """`assigned`: the new shifts, the slot's first. `unassigned`: the current shifts given up (the left one included).
    Then what it costs the residents it touches."""
    assigned: List[OnCallGenerationShift]
    unassigned: List[OnCallGenerationShift] = Field(default_factory=list)
    loads: List[OnCallReplacementLoad] = Field(default_factory=list)
    prefer_not_shifts: List[OnCallResidentDay] = Field(default_factory=list)
    lost_wants: List[OnCallResidentDay] = Field(default_factory=list)
    # The middle day off of each sandwich the option adds.
    sandwich_days: List[OnCallResidentDay] = Field(default_factory=list)


class OnCallReplacementResponse(SnakeCaseModel):
    """Best first; none when no one can take the slot."""
    options: List[OnCallReplacementOption] = Field(default_factory=list)


class OnCallUnitDailyStaffing(SnakeCaseModel):
    """A unit's daily-schedule needs the on-call roster must leave room for. `resident_ids`: the residents
    working in it this month (a nurtured unit's own and those rotating into it). `required_by_date`: how many of them its
    mandatory resident stations need each day. `absent_by_date`: of `resident_ids`, those out of the daily schedule that
    day (a blocking constraint: vacation, army…). `linked_on_call_station_ids_by_date`: on a weekend date, the on-call
    stations linked to those mandatory stations — whoever is on call at another one doesn't work in the unit that day."""
    unit_id: UUID
    resident_ids: List[UUID] = Field(default_factory=list)
    required_by_date: Dict[date, int] = Field(default_factory=dict)
    absent_by_date: Dict[date, List[UUID]] = Field(default_factory=dict)
    linked_on_call_station_ids_by_date: Dict[date, List[int]] = Field(default_factory=dict)


class OnCallDailyStaffingResponse(SnakeCaseModel):
    """`shift_length_hours` below 26: a resident on call is also missing from that day's daily schedule — but on the
    `weekend_dates` (Fridays, Saturdays, holidays and their eves), where they work their shift's linked station, if any."""
    shift_length_hours: int
    weekend_dates: List[date] = Field(default_factory=list)
    units: List[OnCallUnitDailyStaffing] = Field(default_factory=list)
