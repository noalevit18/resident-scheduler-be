from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.context import bind_current_user
from app.dependencies import get_authorization_service, get_schedule_service, get_staff_service
from app.models.models import RecurrenceType, StaffMember, StaffType, Station, StationAssigneeType
from app.schemas.schemas import StationAssigneeType as ApiStationAssigneeType
from app.routers import staff_router
from app.schemas.schemas import (
    ScheduleAssignmentEntry, ScheduleDayEntry, ScheduleStationEntry, StaffCreate, StaffResponse, StaffUpdate,
    StationCreate, StationUpdate,
)
from app.services.on_call_generation_service import required_daily_staff
from app.services.schedule_service import ScheduleService, ScheduleValidationError
from app.services.staff_service import StaffService, StaffTypeError
from app.services.station_service import StationService, StationValidationError, VERSIONED_STATION_FIELDS

UNIT = uuid4()
MONDAY = date(2026, 12, 14)


def member(staff_type: StaffType = StaffType.RESIDENT, **overrides: Any) -> StaffMember:
    return StaffMember(**{
        "id": uuid4(), "unit_id": UNIT, "name": "Dana", "staff_type": staff_type, "archived_since": None, **overrides,
    })


# --- Staff ---

NURSE = 7
# The unit has one type of its own; any other id is deleted or another unit's.
NURSES_ONLY: Any = SimpleNamespace(exists=lambda type_id, unit_id: type_id == NURSE and unit_id == UNIT)


class FakeStaffRepository:
    def __init__(self, members: list[StaffMember]) -> None:
        self.members = {m.id: m for m in members}

    def get_all(self, unit_id: UUID) -> list[StaffMember]:
        return list(self.members.values())

    def get_by_id(self, member_id: UUID, unit_id: UUID) -> Optional[StaffMember]:
        return self.members.get(member_id)

    def update(self, member_id: UUID, unit_id: UUID, data: dict) -> StaffMember:
        for key, value in data.items():
            setattr(self.members[member_id], key, value)
        return self.members[member_id]



def staff_service(*members: StaffMember) -> StaffService:
    return StaffService(FakeStaffRepository(list(members)), SimpleNamespace(), NURSES_ONLY)  # type: ignore[arg-type]


def test_staff_are_residents_unless_stated_otherwise() -> None:
    assert StaffCreate(name="Dana", unit_id=UNIT).staff_type == StaffType.RESIDENT
    assert StaffCreate.model_validate({"name": "Dana", "unitId": str(UNIT), "staffType": "additional"}).staff_type == StaffType.ADDITIONAL


def test_schema_types_are_written_to_and_read_from_the_db_enums() -> None:
    sent = StaffCreate.model_validate({"name": "Dana", "unitId": str(UNIT), "staffType": "intern"})
    to_db = StaffMember.__table__.c.staff_type.type.bind_processor(postgresql.dialect())
    assert to_db(sent.staff_type) == "INTERN"
    station = StationCreate.model_validate({"name": "NICU", "unitId": str(UNIT), "assigneeType": "attending"})
    to_db = Station.__table__.c.assignee_type.type.bind_processor(postgresql.dialect())
    assert to_db(station.assignee_type) == "ATTENDING"
    assert StaffResponse.model_validate(member(StaffType.ADDITIONAL)).model_dump(mode="json")["staff_type"] == "additional"


def test_only_residents_are_tracked_for_submissions() -> None:
    resident = member()
    service = staff_service(resident, member(StaffType.ADDITIONAL), member(StaffType.INTERN))
    assert service.get_residents(UNIT) == [resident]


def test_an_update_changes_the_type_only_among_non_residents() -> None:
    resident, intern = member(), member(StaffType.INTERN)
    service = staff_service(resident, intern)
    update = StaffUpdate.model_validate({"staffType": "additional"}).model_dump(exclude_unset=True)
    assert service.update_member(intern.id, UNIT, update).staff_type is StaffType.ADDITIONAL
    with pytest.raises(StaffTypeError):
        service.update_member(resident.id, UNIT, update)
    with pytest.raises(StaffTypeError):
        service.update_member(intern.id, UNIT, {"staff_type": None})


class FakeAuthz:
    def get_logged_in_user_or_raise(self, current_user: dict) -> SimpleNamespace:
        return SimpleNamespace(id=uuid4())

    def authorize_unit(self, user: SimpleNamespace, unit_id: UUID) -> None:
        pass

    def require_admin_role(self, user: SimpleNamespace) -> None:
        pass


@pytest.mark.parametrize("other, until, refused", [
    (member(StaffType.ADDITIONAL, active_since="2026-12"), None, True),
    (member(StaffType.ADDITIONAL, active_since="2026-12"), "2027-02", True),
    (member(StaffType.ADDITIONAL, active_since="2026-12", archived_since="2027-01"), None, True),
    (member(StaffType.ADDITIONAL, active_since="2027-03"), "2027-02", False),
    (member(StaffType.ADDITIONAL, active_since="2026-12", archived_since="2026-12"), None, False),
    (member(StaffType.ADDITIONAL, active_since="2026-12"), "2026-11", False),
    (member(StaffType.ADDITIONAL, active_since="2026-12", name="Noam"), None, False),
])
def test_restoring_someone_who_has_another_active_record_is_refused(other: StaffMember, until: Optional[str], refused: bool) -> None:
    archived = member(active_since="2026-01", archived_since="2026-12")
    service = staff_service(archived, other)
    if refused:
        with pytest.raises(StaffTypeError) as error:
            service.update_member(archived.id, UNIT, {"archived_since": until})
        assert error.value.code == "staff_member_already_active"
        assert archived.archived_since == "2026-12"
    else:
        assert service.update_member(archived.id, UNIT, {"archived_since": until}).archived_since == until


def test_an_active_member_is_saved_unchanged_next_to_a_namesake() -> None:
    active = member()
    assert staff_service(active, member()).update_member(active.id, UNIT, {"archived_since": None}) is active


def staff_client(service: StaffService) -> tuple[TestClient, list[tuple]]:
    """A client of the staff routes, and the (member, month) removals from schedules they ask for."""
    app = FastAPI()
    app.include_router(staff_router.router)
    app.dependency_overrides[bind_current_user] = lambda: {}
    app.dependency_overrides[get_authorization_service] = FakeAuthz
    app.dependency_overrides[get_staff_service] = lambda: service
    removed: list[tuple] = []
    app.dependency_overrides[get_schedule_service] = lambda: SimpleNamespace(
        remove_staff_member=lambda member_id, month, _: removed.append((member_id, month)),
    )
    return TestClient(app), removed


@pytest.mark.parametrize("staff_type", list(StaffType))
def test_archiving_takes_them_out_of_schedules_from_that_month(staff_type: StaffType) -> None:
    archived = member(staff_type, created_at=datetime.now(timezone.utc))
    service = staff_service(archived)
    service.repository.update = lambda *_: archived  # type: ignore[method-assign]
    client, removed = staff_client(service)
    url, params = f"/staff/{archived.id}", {"unit_id": str(UNIT)}
    for unrelated in ({"name": "New name"}, {"archivedSince": None}):
        assert client.patch(url, params=params, json=unrelated).status_code == 200
    assert removed == []
    assert client.patch(url, params=params, json={"archivedSince": "2026-12"}).status_code == 200
    assert removed == [(archived.id, "2026-12")]


def test_a_refused_restore_returns_its_error_code() -> None:
    archived = member(active_since="2026-01", archived_since="2026-12")
    client, removed = staff_client(staff_service(archived, member(StaffType.ADDITIONAL, active_since="2026-12")))
    response = client.patch(f"/staff/{archived.id}", params={"unit_id": str(UNIT)}, json={"archivedSince": None})
    assert (response.status_code, response.json()["error"], removed) == (400, "staff_member_already_active", [])


# --- Stations ---

def validate_type(is_nurtured: bool = False, current_type: Optional[str] = None, **config: Any) -> None:
    units = SimpleNamespace(get_unit_details=lambda unit_id: {"is_nurtured": is_nurtured})
    StationService(None, None, units, NURSES_ONLY)._validate_assignee_type(  # type: ignore[arg-type]
        UNIT, {field: None for field in VERSIONED_STATION_FIELDS} | config, config.pop("on_call_station_ids", []),
        current_type,
    )


def test_assignee_type_is_versioned() -> None:
    assert "assignee_type" in VERSIONED_STATION_FIELDS
    assert StationUpdate.model_validate({"assigneeType": "intern"}).model_dump(exclude_unset=True) == {
        "assignee_type": StationAssigneeType.INTERN,
    }


def test_include_in_generation_is_versioned_and_independent_of_optional() -> None:
    assert "include_in_generation" in VERSIONED_STATION_FIELDS
    assert StationUpdate.model_validate({"includeInGeneration": False}).model_dump(exclude_unset=True) == {
        "include_in_generation": False,
    }
    station = StationCreate.model_validate({"unitId": str(UNIT), "name": "Clinic", "optional": True, "includeInGeneration": True})
    assert (station.optional, station.include_in_generation) == (True, True)


@pytest.mark.parametrize("assignee_type", list(StationAssigneeType))
def test_only_residents_stations_are_generated_by_default(assignee_type: StationAssigneeType) -> None:
    sent = {"unitId": str(UNIT), "name": "Clinic", "assigneeType": assignee_type.value}
    assert StationCreate.model_validate(sent).include_in_generation == (assignee_type == StationAssigneeType.RESIDENT)
    assert StationCreate.model_validate({**sent, "includeInGeneration": True}).include_in_generation


@pytest.mark.parametrize("rule", [
    {"is_default": True}, {"is_secondary": True}, {"certification_id": 3}, {"prefer_day_before_on_call": True},
    {"on_call_station_ids": [1]}, {"related_unit_id": UNIT}, {"pull_from_units": True},
])
def test_generation_rules_are_only_for_residents_stations(rule: dict) -> None:
    validate_type(assignee_type=StationAssigneeType.RESIDENT, **rule)
    with pytest.raises(StationValidationError) as error:
        validate_type(assignee_type=StationAssigneeType.ADDITIONAL, **rule)
    assert error.value.code == "station_resident_only_rules"


def test_a_station_cant_be_secondary_to_one_without_residents() -> None:
    repository = SimpleNamespace(
        get_by_ids=lambda ids, unit_id, include_deleted: {i: SimpleNamespace(assignee_type=StationAssigneeType.INTERN) for i in ids},
    )
    service = StationService(repository, None, None, NURSES_ONLY)  # type: ignore[arg-type]
    with pytest.raises(StationValidationError) as error:
        service._validate_secondary_to(UNIT, 1, True, [2])
    assert error.value.code == "station_secondary_to_not_residents"


def test_on_call_generation_needs_no_residents_for_other_stations() -> None:
    def version(assignee_type: StationAssigneeType) -> SimpleNamespace:
        return SimpleNamespace(
            id=1, version=1, effective_from=date(2026, 1, 1), is_retired=False, optional=False, is_secondary=False,
            pull_from_units=False,
            min_staff_members=2, min_staff_on_half_day=None, min_staff_on_sabbatical=None, active_days=[0, 1, 2, 3, 4],
            recurrence_type=RecurrenceType.WEEKLY, recurrence_interval=None, recurrence_base_date=None,
            active_on_sabbatical=False, active_on_half_day=False, assignee_type=assignee_type,
        )
    versions: Any = {1: [version(StationAssigneeType.RESIDENT)], 2: [version(StationAssigneeType.ADDITIONAL)]}
    assert required_daily_staff(versions, [MONDAY], {}) == {MONDAY: 2}


# --- Attendings in stations ---

def test_an_assignment_holds_exactly_one_person() -> None:
    assert ScheduleAssignmentEntry(senior_id=uuid4()).staff_member_id is None
    for ids in ({}, {"senior_id": uuid4(), "staff_member_id": uuid4()}):
        with pytest.raises(ValidationError):
            ScheduleAssignmentEntry(**ids)


def schedule_service(senior_ids: set[UUID]) -> ScheduleService:
    seniors = SimpleNamespace(get_unit_senior_ids=lambda ids, unit_id: set(ids) & senior_ids)
    staff = SimpleNamespace(get_schedule_member_ids=lambda ids, unit_id, month: set(ids))
    return ScheduleService(None, None, staff, seniors, None, None, None, None)  # type: ignore[arg-type]


def senior_day(*senior_ids: UUID) -> list[ScheduleDayEntry]:
    assignments = [ScheduleAssignmentEntry(senior_id=i) for i in senior_ids]
    return [ScheduleDayEntry(date=MONDAY, stations=[ScheduleStationEntry(station_id=1, assignments=assignments)])]


def test_assigned_seniors_must_be_the_units() -> None:
    senior = uuid4()
    schedule_service({senior})._validate_seniors(senior_day(senior), UNIT)
    with pytest.raises(ScheduleValidationError) as error:
        schedule_service(set())._validate_seniors(senior_day(senior), UNIT)
    assert error.value.code == "schedule_senior_not_found"


def test_a_senior_is_assigned_once_per_station() -> None:
    senior = uuid4()
    with pytest.raises(ScheduleValidationError) as error:
        schedule_service({senior})._validate_staff(senior_day(senior, senior), UNIT, "2026-12")
    assert error.value.code == "schedule_duplicate_assignment"


def test_removing_a_staff_member_empties_their_places_in_every_unit() -> None:
    leaving, staying, nurtured_unit = uuid4(), uuid4(), uuid4()

    def saved(*staff: UUID) -> SimpleNamespace:
        assignments = [
            SimpleNamespace(staff_member_id=i, external_on_call_physician_id=None, senior_id=None, is_stand_by=False) for i in staff
        ]
        row = SimpleNamespace(id=1, date=MONDAY, station_id=5, custom_name=None, display_order=0, assignments=assignments)
        return SimpleNamespace(id=uuid4(), version=3, is_published=True, constraints_version=7, on_call_version=8, rows=[row])

    # In January only an older version assigns them.
    latest = {
        (UNIT, "2026-12"): saved(leaving, staying), (nurtured_unit, "2026-12"): saved(leaving), (UNIT, "2027-01"): saved(staying),
    }
    by_version = {row.id: row for row in latest.values()}
    asked: list[tuple] = []
    saves: list[tuple] = []

    def months_with_staff_member(staff_member_id: UUID, from_month: str) -> list[tuple[UUID, str]]:
        asked.append((staff_member_id, from_month))
        return list(latest)

    repository = SimpleNamespace(
        get_months_with_staff_member=months_with_staff_member,
        get_version_status=lambda unit_id, month: latest[unit_id, month],
        get_stations=lambda version_id: by_version[version_id].rows,
        get_seniors=lambda version_id: [],
        save_snapshot=lambda unit_id, month, days, pins, created_by, is_published, *_, base_version: saves.append(
            (unit_id, month, [a.staff_member_id for a in days[0].stations[0].assignments], is_published, base_version)
        ),
    )
    service = ScheduleService(repository, None, None, None, None, None, None, None)  # type: ignore[arg-type]
    service._resolve_pins = lambda *_: []  # type: ignore[method-assign]

    assert service.remove_staff_member(leaving, "2026-12", None) == [(UNIT, "2026-12"), (nurtured_unit, "2026-12")]
    assert asked == [(leaving, "2026-12")]
    assert saves == [(UNIT, "2026-12", [staying], True, 3), (nurtured_unit, "2026-12", [], True, 3)]


def test_removing_a_staff_member_retries_when_the_month_is_saved_meanwhile() -> None:
    service = ScheduleService(None, None, None, None, None, None, None, None)  # type: ignore[arg-type]
    leaving = uuid4()
    versions = iter([SimpleNamespace(version=3), SimpleNamespace(version=4)])
    service.repository = SimpleNamespace(  # type: ignore[assignment]
        get_months_with_staff_member=lambda *_: [(UNIT, "2026-12")], get_version_status=lambda *_: next(versions),
    )
    service._to_day_entries = lambda _: [ScheduleDayEntry(  # type: ignore[method-assign]
        date=date(2026, 12, 1), stations=[{"station_id": 5, "assignments": [{"staff_member_id": leaving}]}],
    )]
    attempts: list[int] = []

    def save(unit_id: UUID, month: str, latest: SimpleNamespace, *_: Any) -> bool:
        attempts.append(latest.version)
        return latest.version == 4

    service._save_synced_month = save  # type: ignore[method-assign,assignment]
    assert service.remove_staff_member(leaving, "2026-12", None) == [(UNIT, "2026-12")]
    assert attempts == [3, 4]


def test_preferred_on_call_stations_are_kept_by_month() -> None:
    created = StaffCreate.model_validate(
        {"name": "Dana", "unitId": str(UNIT), "monthPreferredOnCallStations": {"2026-12": [7, 8]}}
    )
    assert created.month_preferred_on_call_stations == {"2026-12": [7, 8]}
    response = StaffResponse.model_validate(member(month_preferred_on_call_stations={"2026-12": [7]}))
    assert response.month_preferred_on_call_stations == {"2026-12": [7]}


def test_additional_staff_can_be_connected_to_a_user() -> None:
    user_id = uuid4()
    created = StaffCreate.model_validate({"name": "Dana", "unitId": str(UNIT), "staffType": "additional", "userId": str(user_id)})
    assert (created.staff_type, created.user_id) == (StaffType.ADDITIONAL, user_id)


# --- Extra kinds of staff in a station ---

def validate_extra(extra: list[dict], current: Optional[list] = None, is_nurtured: bool = False, **config: Any) -> None:
    units = SimpleNamespace(get_unit_details=lambda unit_id: {"is_nurtured": is_nurtured})
    StationService(None, None, units, NURSES_ONLY)._validate_extra_assignee_types(  # type: ignore[arg-type]
        UNIT, {"assignee_type": StationAssigneeType.RESIDENT, "additional_staff_type_id": None, **config,
               "extra_assignee_types": extra}, current,
    )


def test_a_residents_station_may_also_be_staffed_by_other_kinds_of_staff() -> None:
    assert "extra_assignee_types" in VERSIONED_STATION_FIELDS
    sent = StationCreate.model_validate({
        "unitId": str(UNIT), "name": "Ward", "extraAssigneeTypes": [
            {"type": "additional"}, {"type": "additional", "additionalStaffTypeId": NURSE},
        ],
    })
    extra = sent.model_dump(mode="json")["extra_assignee_types"]
    assert extra == [
        {"type": "additional", "additional_staff_type_id": None},
        {"type": "additional", "additional_staff_type_id": NURSE},
    ]
    validate_extra(extra)
    # Residents' rules stay with a residents' station that also takes others.
    validate_type(assignee_type=StationAssigneeType.RESIDENT, on_call_station_ids=[1], extra_assignee_types=extra)
    assert StationCreate.model_validate({"unitId": str(UNIT), "name": "Ward"}).extra_assignee_types == []


@pytest.mark.parametrize("extra, config, code", [
    ([{"type": "resident"}], {"assignee_type": StationAssigneeType.ADDITIONAL}, "extra_assignee_type_resident"),
    ([{"type": "intern"}, {"type": "intern"}], {}, "extra_assignee_type_duplicate"),
    ([{"type": "intern"}], {"assignee_type": StationAssigneeType.INTERN}, "extra_assignee_type_duplicate"),
    ([{"type": "intern", "additional_staff_type_id": NURSE}], {}, "additional_staff_type_not_allowed"),
    ([{"type": "additional", "additional_staff_type_id": 99}], {}, "additional_staff_type_not_found"),
])
def test_extra_kinds_of_staff_are_checked(extra: list[dict], config: dict, code: str) -> None:
    with pytest.raises(StationValidationError) as error:
        validate_extra(extra, **config)
    assert error.value.code == code


def test_a_deleted_unit_type_may_stay_among_a_stations_extra_kinds() -> None:
    gone = [{"type": "additional", "additional_staff_type_id": 99}]
    validate_extra(gone, current=gone)


def test_a_nurtured_units_station_may_also_take_its_external_physicians() -> None:
    validate_extra([{"type": "external"}], is_nurtured=True)
    with pytest.raises(StationValidationError) as error:
        validate_extra([{"type": "external"}])
    assert error.value.code == "external_assignee_type_not_supported"
    # Kept on a station that already takes them.
    validate_extra([{"type": "external"}], current=[{"type": "external", "additional_staff_type_id": None}])


def test_external_physicians_may_be_a_nurtured_units_stations_own_type() -> None:
    validate_type(assignee_type="external", is_nurtured=True)
    with pytest.raises(StationValidationError) as error:
        validate_type(assignee_type="external")
    assert error.value.code == "external_assignee_type_not_supported"
    # Kept on a station that already is theirs.
    validate_type(assignee_type="external", current_type="external")
    # The residents' rules still don't apply to them.
    with pytest.raises(StationValidationError) as error:
        validate_type(assignee_type="external", is_nurtured=True, is_default=True)
    assert error.value.code == "station_resident_only_rules"


def test_every_station_staff_type_can_be_stored() -> None:
    """The database model's list of station staff types has every type the API takes (external physicians included)."""
    assert {t.value for t in ApiStationAssigneeType} == {t.value for t in StationAssigneeType}
    to_db = Station.__table__.c.assignee_type.type.bind_processor(postgresql.dialect())
    assert to_db is not None and to_db(ApiStationAssigneeType.EXTERNAL) == "EXTERNAL"
