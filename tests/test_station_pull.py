"""Stations that send residents to a nurtured unit, and that unit's stations populated from them."""
from datetime import date
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest

from app.dependencies import get_schedule_pull_service, get_station_service
from app.models.models import StationAssigneeType
from app.routers import schedule_router, station_router
from app.schemas.schemas import PulledAssignmentsResponse, StationCreate, StationUpdate, UserRole
from app.services.on_call_generation_service import required_daily_staff
from app.services.schedule_pull_service import SchedulePullService
from app.services.staff_service import StaffService
from app.services.station_service import VERSIONED_STATION_FIELDS, StationService, StationValidationError
from tests.authorized_client import ACCOUNT, DIVISION, make_authz, make_client, make_user
from tests.test_staff_and_station_types import NURSES_ONLY

ER, ICU, DEPT_A, DEPT_B = uuid4(), uuid4(), uuid4(), uuid4()
MONTH = "2099-01"
FIRST, SECOND = date(2099, 1, 1), date(2099, 1, 2)
# The ER's station, and the stations of departments A and B that send it residents.
PULLING, FROM_A, FROM_B = 1, 10, 20


# --- Validation ---

class FakeStations:
    """Station 1 already exists and pulls from FROM_A."""

    def __init__(self, **config: Any) -> None:
        self.station = SimpleNamespace(id=PULLING, name="ER", **station_config(**config))
        self.version = SimpleNamespace(
            version=1, effective_from=date(1970, 1, 1), is_retired=False, **station_config(**config),
        )
        self.written: list[dict] = []

    def get_related_stations(self, unit_id: UUID) -> list[SimpleNamespace]:
        return [SimpleNamespace(id=i, name="ER", unit_id=DEPT_A, unit_name="A") for i in (FROM_A, FROM_B)] if unit_id == ER else []

    def get_by_id(self, station_id: int, unit_id: UUID) -> SimpleNamespace:
        return self.station

    def get_versions(self, station_ids: list[int]) -> dict:
        return {PULLING: [self.version]}

    def get_on_call_station_ids(self, station_ids: list[int]) -> dict:
        return {}

    def apply_fields(self, station: Any, data: dict) -> None:
        pass

    def write_version(self, station: Any, effective_from: date, config: dict, created_by: Optional[UUID]) -> None:
        self.written.append(config)

    def commit(self) -> None:
        pass


def station_config(**config: Any) -> dict:
    return {
        **StationCreate(unit_id=ER, name="ER", include_in_generation=False).model_dump(include=set(VERSIONED_STATION_FIELDS)), **config,
    }


def station_service(repository: Any = None) -> StationService:
    units = SimpleNamespace(
        get_unit_details=lambda unit_id: {"division_id": DIVISION}, get_active_nurtured_unit_ids=lambda division_id: {ER, ICU},
    )
    service = StationService(repository or FakeStations(), None, units, NURSES_ONLY)  # type: ignore[arg-type]
    service._to_responses = lambda stations: stations  # type: ignore[method-assign, assignment, return-value]
    return service


@pytest.mark.parametrize("related_unit_id, allowed", [(ER, True), (None, True), (DEPT_B, False), (DEPT_A, False), (uuid4(), False)])
def test_residents_are_sent_to_another_nurtured_unit(related_unit_id: Optional[UUID], allowed: bool) -> None:
    if allowed:
        return station_service()._validate_related_unit(DEPT_A, related_unit_id)
    with pytest.raises(StationValidationError) as error:
        station_service()._validate_related_unit(DEPT_A, related_unit_id)
    assert error.value.code == "station_invalid_related_unit"


def test_a_unit_cant_be_related_to_itself() -> None:
    with pytest.raises(StationValidationError):
        station_service()._validate_related_unit(ER, ER)


@pytest.mark.parametrize("unit_id, config, code", [
    (ER, {}, None),
    (DEPT_A, {}, "station_pull_not_supported"),
    (ER, {"pulled_station_ids": []}, "station_pulled_stations_required"),
    (ER, {"pulled_station_ids": [FROM_A, 99]}, "station_pulled_station_not_related"),
    (ER, {"include_in_generation": True}, "station_pull_conflicting_rules"),
    (ER, {"is_default": True}, "station_pull_conflicting_rules"),
    (ER, {"is_secondary": True}, "station_pull_conflicting_rules"),
    (DEPT_A, {"pull_from_units": False}, None),
])
def test_what_a_pulling_station_needs(unit_id: UUID, config: dict, code: Optional[str]) -> None:
    full = station_config(**{"pull_from_units": True, "pulled_station_ids": [FROM_A], **config})
    if code is None:
        return station_service()._validate_pull_from_units(unit_id, full, [])
    with pytest.raises(StationValidationError) as error:
        station_service()._validate_pull_from_units(unit_id, full, [])
    assert error.value.code == code


def test_a_connected_station_that_is_no_longer_related_can_stay() -> None:
    config = station_config(pull_from_units=True, pulled_station_ids=[99, FROM_B])
    station_service()._validate_pull_from_units(ER, config, [99])


def test_turning_the_pull_on_and_off() -> None:
    repository = FakeStations()
    station_service(repository).update_station(
        PULLING, ER, StationUpdate(pull_from_units=True, pulled_station_ids=[FROM_A], effective_from=FIRST), None,
    )
    assert (repository.written[0]["pull_from_units"], repository.written[0]["pulled_station_ids"]) == (True, [FROM_A])

    repository = FakeStations(pull_from_units=True, pulled_station_ids=[FROM_A])
    station_service(repository).update_station(PULLING, ER, StationUpdate(pull_from_units=False, effective_from=FIRST), None)
    assert (repository.written[0]["pull_from_units"], repository.written[0]["pulled_station_ids"]) == (False, [])


def test_a_pulling_station_isnt_generated_by_default() -> None:
    assert not StationCreate(unit_id=ER, name="ER", pull_from_units=True, pulled_station_ids=[FROM_A]).include_in_generation


# --- Pulling ---

def version(effective_from: date = date(1970, 1, 1), number: int = 1, **config: Any) -> SimpleNamespace:
    return SimpleNamespace(**{
        "version": number, "effective_from": effective_from, "is_retired": False, "related_unit_id": None,
        "pull_from_units": False, "pulled_station_ids": [], **config,
    })


def sent(day: date, station_id: int, *members: UUID, stand_by: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        date=day, station_id=station_id,
        assignments=[SimpleNamespace(staff_member_id=member, is_stand_by=stand_by) for member in members],
    )


def pull(
    schedules: dict[UUID, list], own: Optional[list] = None, connected: Optional[dict[int, list]] = None,
) -> PulledAssignmentsResponse:
    """`schedules`: the published schedule rows of the units that have one."""
    versions = {
        FROM_A: [version(related_unit_id=ER)], FROM_B: [version(related_unit_id=ER)], **(connected or {}),
    }
    stations = SimpleNamespace(
        get_unit_versions=lambda unit_id: {
            PULLING: own or [version(pull_from_units=True, pulled_station_ids=[FROM_A, FROM_B])], 2: [version()],
        },
        get_unit_ids=lambda ids: {i: {FROM_A: DEPT_A, FROM_B: DEPT_B}[i] for i in ids},
        get_versions=lambda ids: {i: versions[i] for i in ids},
    )
    repository = SimpleNamespace(
        get_latest_published=lambda unit_id, month: SimpleNamespace(id=unit_id) if unit_id in schedules else None,
        get_stations=lambda version_id: schedules[version_id],
    )
    return SchedulePullService(repository, stations).get_pulled_assignments(ER, MONTH)  # type: ignore[arg-type]


def by_day(response: PulledAssignmentsResponse) -> dict[date, list[UUID]]:
    assert {day.station_id for day in response.days} <= {PULLING}
    return {day.date: day.staff_member_ids for day in response.days}


def test_each_day_holds_whoever_the_connected_stations_send() -> None:
    a, b, elsewhere = uuid4(), uuid4(), uuid4()
    response = pull({DEPT_A: [sent(FIRST, FROM_A, a), sent(FIRST, 11, elsewhere)], DEPT_B: [sent(SECOND, FROM_B, b)]})
    days = by_day(response)
    assert (days[FIRST], days[SECOND]) == ([a], [b])
    assert len(days) == 31 and not any(ids for day, ids in days.items() if day not in (FIRST, SECOND))
    assert response.unpublished_unit_ids == []


def test_several_residents_on_one_day_without_standbys_or_repeats() -> None:
    a, b, standby = uuid4(), uuid4(), uuid4()
    response = pull({
        DEPT_A: [sent(FIRST, FROM_A, a), sent(FIRST, FROM_A, standby, stand_by=True)], DEPT_B: [sent(FIRST, FROM_B, b, a)],
    })
    assert by_day(response)[FIRST] == [a, b]


def test_units_without_a_published_schedule_are_reported() -> None:
    a = uuid4()
    response = pull({DEPT_A: [sent(FIRST, FROM_A, a)]})
    assert by_day(response)[FIRST] == [a]
    assert response.unpublished_unit_ids == [DEPT_B]

    # Nothing is known about any day, so no day is emptied.
    response = pull({})
    assert response.days == []
    assert set(response.unpublished_unit_ids) == {DEPT_A, DEPT_B}


def test_settings_apply_from_their_effective_date() -> None:
    a = uuid4()
    rows = [sent(FIRST, FROM_A, a), sent(SECOND, FROM_A, a)]
    starts_on_second = [version(), version(SECOND, 2, pull_from_units=True, pulled_station_ids=[FROM_A])]
    assert FIRST not in by_day(pull({DEPT_A: rows}, own=starts_on_second))
    assert by_day(pull({DEPT_A: rows}, own=starts_on_second))[SECOND] == [a]

    for ended in (version(SECOND, 2), version(SECOND, 2, related_unit_id=ICU), version(SECOND, 2, related_unit_id=ER, is_retired=True)):
        days = by_day(pull(
            {DEPT_A: rows, DEPT_B: []}, connected={FROM_A: [version(related_unit_id=ER), ended]},
        ))
        assert (days[FIRST], days[SECOND]) == ([a], [])


def test_the_pulled_residents_may_be_saved() -> None:
    own, pulled, stranger = uuid4(), uuid4(), uuid4()
    repository = SimpleNamespace(
        get_existing_ids=lambda ids, unit_id: set(ids) & {own},
        get_rotational_resident_ids=lambda ids, unit_id, month: set(),
        get_attached_on_call_resident_ids=lambda ids, unit_id, month: set(),
        get_nurturing_unit_resident_ids=lambda ids, unit_id, month: set(),
        get_pulled_member_ids=lambda ids, unit_id, month: set(ids) & {pulled},
    )
    service = StaffService(repository, None, NURSES_ONLY)  # type: ignore[arg-type]
    assert service.get_schedule_member_ids([own, pulled, stranger], ER, MONTH) == {own, pulled}


def test_a_pulling_station_needs_none_of_the_units_residents() -> None:
    def daily(pull_from_units: bool) -> Any:
        return version(
            id=1, optional=False, is_secondary=False, assignee_type=StationAssigneeType.RESIDENT, min_staff_members=1,
            min_staff_on_half_day=None, min_staff_on_sabbatical=None, active_days=list(range(7)), recurrence_type="weekly",
            recurrence_interval=None, recurrence_base_date=None, active_on_sabbatical=True, active_on_half_day=True,
            pull_from_units=pull_from_units,
        )
    assert required_daily_staff({1: [daily(False)], 2: [daily(True)]}, [FIRST], {}) == {FIRST: 1}


# --- Access ---

@pytest.mark.parametrize("role, home_unit, status", [
    (UserRole.unit_admin, ER, 200), (UserRole.division_admin, None, 200), (UserRole.unit_admin, DEPT_A, 403), (UserRole.user, ER, 403),
])
def test_only_the_units_admins_pull(role: UserRole, home_unit: Optional[UUID], status: int) -> None:
    units = SimpleNamespace(get_unit_details=lambda unit_id: {"division_id": DIVISION, "account_id": ACCOUNT})
    authz = make_authz(make_user(role, home_unit), units)
    pulls = SimpleNamespace(get_pulled_assignments=lambda unit_id, month: PulledAssignmentsResponse())
    schedule = make_client(schedule_router.router, {get_schedule_pull_service: pulls}, authz)
    assert schedule.get("/schedule/pulled", params={"unit_id": str(ER), "month": MONTH}).status_code == status
    stations = make_client(station_router.router, {get_station_service: SimpleNamespace(get_related_stations=lambda unit_id: [])}, authz)
    assert stations.get("/stations/related", params={"unit_id": str(ER)}).status_code == status
