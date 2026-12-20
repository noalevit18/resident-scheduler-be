"""Hiding units' on-call rosters from each other, over HTTP."""
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.context import bind_current_user
from app.dependencies import (
    get_authorization_service,
    get_on_call_day_note_service,
    get_on_call_day_station_service,
    get_on_call_scheduling_service,
    get_on_call_settings_service,
    get_on_call_shift_service,
    get_on_call_privacy_service,
    get_unit_service,
)
from app.routers import on_call_router
from app.schemas.schemas import OnCallGeneralSettingsResponse, OnCallSchedulingScope, UserRole
from app.services.authorization_service import AuthorizationError, AuthorizationService
from app.services.on_call_shift_service import OnCallShiftService
from app.services.on_call_privacy_service import OnCallPrivacyService

MONTH = "2099-01"
ACCOUNT, DIVISION = uuid4(), uuid4()
OWN, HIDDEN, NICU, ICU = uuid4(), uuid4(), uuid4(), uuid4()
NURTURED = {OWN: False, HIDDEN: False, NICU: True, ICU: True}
WARD_STATION, NICU_STATION, ER_STATION = 1, 2, 3
# Every unit's roster: three residents in the ward's station, and two (one an external physician) in the NICU's.
FULL = {uuid4(): WARD_STATION, uuid4(): WARD_STATION, uuid4(): WARD_STATION, uuid4(): NICU_STATION, uuid4(): NICU_STATION}
NOTHING: dict[UUID, int] = {}

# Every resident on call is active: none of their shifts is hidden.
ALL_ACTIVE_STAFF: Any = SimpleNamespace(get_inactive_ids=lambda ids, month: set())
NO_PHYSICIANS: Any = SimpleNamespace(get_by_ids=lambda ids, unit_id: {})


class FakeShiftRepository:
    """Version 5 is the latest, a draft unless it's the `published` one; version 3 is an older one."""

    def __init__(self, published: Optional[int]) -> None:
        self.published = published

    def get_version_status(self, unit_id: UUID, month: str) -> SimpleNamespace:
        return SimpleNamespace(version=5, is_published=self.published == 5, published_at=date(2099, 1, 1), published_by=None)

    def get_by_version(self, unit_id: UUID, month: str, version: int) -> list[SimpleNamespace]:
        assignments = {str(resident_id): station_id for resident_id, station_id in FULL.items()}
        return [SimpleNamespace(
            id=1, division_id=DIVISION, unit_id=unit_id, date=date(2099, 1, 3), version=version,
            station_assignments=assignments, submitted_assignments=dict(assignments),
            created_at=datetime(2099, 1, 1, tzinfo=timezone.utc), created_by=None,
        )]

    def get_by_month(self, unit_id: UUID, month: str) -> list[SimpleNamespace]:
        return self.get_by_version(unit_id, month, 5)

    def get_latest_published(self, unit_id: UUID, month: str) -> Optional[SimpleNamespace]:
        if self.published is None:
            return None
        return SimpleNamespace(version=self.published, is_published=True, published_at=date(2099, 1, 1), published_by=None)

    def get_version_history(self, unit_id: UUID, month: str) -> list[SimpleNamespace]:
        return []


def _client(
    role: UserRole, scope: str = "unit", can_view: bool = False, unit_id: Optional[UUID] = OWN,
    published: Optional[int] = 5,
) -> TestClient:
    units = SimpleNamespace(
        get_unit_details=lambda unit_id: {"division_id": DIVISION, "account_id": ACCOUNT} if unit_id in NURTURED else None,
        get_nurtured_by_unit=lambda division_id: NURTURED,
        get_active_resident_mode_unit_ids=lambda division_id: list(NURTURED),
    )
    general = OnCallGeneralSettingsResponse(
        scheduling_scope=OnCallSchedulingScope(scope), units_can_view_each_other=can_view,
    )
    settings = SimpleNamespace(get_general_settings=lambda division_id: general)
    user = SimpleNamespace(id=uuid4(), role=role, unit_id=unit_id, division_id=DIVISION)
    users = SimpleNamespace(get_logged_in_user=lambda current_user: user)
    divisions = SimpleNamespace(get_division_details=lambda division_id: {"account_id": ACCOUNT})
    versions = SimpleNamespace(resolve=lambda unit_id, month, kind, at_most: 3)
    overrides: dict[Any, Any] = {
        bind_current_user: {},
        get_authorization_service: AuthorizationService(users, units, divisions),  # type: ignore[arg-type]
        get_unit_service: units,
        get_on_call_shift_service: OnCallShiftService(
            FakeShiftRepository(published), None, ALL_ACTIVE_STAFF, NO_PHYSICIANS, versions,  # type: ignore[arg-type]
        ),
        get_on_call_settings_service: settings,
        get_on_call_day_station_service: None,
        get_on_call_day_note_service: None,
        get_on_call_scheduling_service: SimpleNamespace(get_history=lambda *args: []),
        get_on_call_privacy_service: OnCallPrivacyService(settings, units),  # type: ignore[arg-type]
    }
    app = FastAPI()
    app.include_router(on_call_router.router)

    @app.exception_handler(AuthorizationError)
    def _forbidden(request: Request, exc: AuthorizationError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": "forbidden", "message": str(exc)})

    for dependency, value in overrides.items():
        app.dependency_overrides[dependency] = lambda value=value: value
    return TestClient(app)


def _assignments(roster: dict) -> dict[UUID, int]:
    [shift] = roster["shifts"]
    assert shift["submitted_assignments"] == shift["station_assignments"]
    # Whatever is left out is counted.
    assert len(shift["station_assignments"]) + sum(shift["hidden_assignments"].values()) == len(FULL)
    return {UUID(resident_id): station_id for resident_id, station_id in shift["station_assignments"].items()}


def _roster(client: TestClient, unit_id: UUID, **params: Any) -> dict:
    response = client.get("/onCall", params={"unit_id": str(unit_id), "month": MONTH, **params})
    assert response.status_code == 200
    return response.json()


UNRESTRICTED = {OWN: FULL, HIDDEN: FULL, NICU: FULL, ICU: FULL}
# Handled per unit: every other unit is hidden, nurtured ones included.
EVERY_OTHER_UNIT = {OWN: FULL, HIDDEN: NOTHING, NICU: NOTHING, ICU: NOTHING}

ROLES_AND_SCOPES = pytest.mark.parametrize("role, scope, expected", [
    (UserRole.user, "division", UNRESTRICTED),
    (UserRole.user, "unit", EVERY_OTHER_UNIT),
    (UserRole.unit_admin, "division", UNRESTRICTED),
    (UserRole.unit_admin, "unit", EVERY_OTHER_UNIT),
    (UserRole.division_admin, "division", UNRESTRICTED),
    (UserRole.division_admin, "unit", UNRESTRICTED),
    (UserRole.owner, "division", UNRESTRICTED),
    (UserRole.owner, "unit", UNRESTRICTED),
])


@ROLES_AND_SCOPES
def test_only_hidden_units_rosters_are_filtered(role: UserRole, scope: str, expected: dict) -> None:
    client = _client(role, scope)
    assert {unit_id: _assignments(_roster(client, unit_id)) for unit_id in NURTURED} == expected

    response = client.get("/onCall/residentUnits", params={"division_id": str(DIVISION), "month": MONTH})
    assert {UUID(unit_id): _assignments(roster) for unit_id, roster in response.json().items()} == expected


@ROLES_AND_SCOPES
def test_only_hidden_units_scheduling_history_is_refused(role: UserRole, scope: str, expected: dict) -> None:
    client = _client(role, scope)
    codes = {
        unit_id: client.get("/onCall/scheduling/history", params={"unit_id": str(unit_id), "month": MONTH}).status_code
        for unit_id in NURTURED
    }
    is_admin = role != UserRole.user
    assert codes == {unit_id: 200 if is_admin and roster == FULL else 403 for unit_id, roster in expected.items()}


@pytest.mark.parametrize("scope, can_view", [("unit", True), ("division", True), ("division", False)])
@pytest.mark.parametrize("role", [UserRole.user, UserRole.unit_admin])
def test_nothing_is_hidden_unless_handled_per_unit_without_viewing(role: UserRole, scope: str, can_view: bool) -> None:
    client = _client(role, scope, can_view=can_view)
    for unit_id in (HIDDEN, NICU):
        [shift] = _roster(client, unit_id)["shifts"]
        assert (_assignments({"shifts": [shift]}), shift["hidden_assignments"]) == (FULL, {})
        response = client.get("/onCall/scheduling/history", params={"unit_id": str(unit_id), "month": MONTH})
        assert response.status_code == (403 if role == UserRole.user else 200)


@pytest.mark.parametrize("role", [UserRole.user, UserRole.unit_admin])
def test_a_nurtured_units_viewer_sees_every_unit(role: UserRole) -> None:
    client = _client(role, unit_id=NICU)
    assert all(_assignments(_roster(client, unit_id)) == FULL for unit_id in NURTURED)
    for unit_id in (HIDDEN, ICU):
        response = client.get("/onCall/scheduling/history", params={"unit_id": str(unit_id), "month": MONTH})
        assert response.status_code == (403 if role == UserRole.user else 200)


def test_a_hidden_units_older_version_is_filtered_and_keeps_its_publishing_state() -> None:
    roster = _roster(_client(UserRole.unit_admin), HIDDEN, version=4)
    assert _assignments(roster) == NOTHING
    assert roster["shifts"][0]["version"] == 3
    assert (roster["version"], roster["is_published"], roster["published_at"]) == (5, True, "2099-01-01")


def test_a_user_without_a_unit_sees_no_unit() -> None:
    client = _client(UserRole.user, unit_id=None)
    assert [_assignments(_roster(client, unit_id)) for unit_id in (OWN, HIDDEN, NICU)] == [NOTHING] * 3


# --- Counts of what's hidden ---

@pytest.mark.parametrize("params", [{}, {"version": 4}])
@pytest.mark.parametrize("role", [UserRole.user, UserRole.unit_admin])
@pytest.mark.parametrize("unit_id", [HIDDEN, NICU])
def test_every_assignment_of_a_hidden_unit_is_counted_by_station(
    monkeypatch: pytest.MonkeyPatch, role: UserRole, unit_id: UUID, params: dict,
) -> None:
    monkeypatch.setitem(FULL, uuid4(), ER_STATION)
    client = _client(role)
    [shift] = _roster(client, unit_id, **params)["shifts"]
    assert (shift["station_assignments"], shift["submitted_assignments"]) == ({}, {})
    assert shift["hidden_assignments"] == {str(WARD_STATION): 3, str(NICU_STATION): 2, str(ER_STATION): 1}

    rosters = client.get("/onCall/residentUnits", params={"division_id": str(DIVISION), "month": MONTH}).json()
    assert rosters[str(unit_id)]["shifts"][0]["hidden_assignments"] == shift["hidden_assignments"]
    assert rosters[str(OWN)]["shifts"][0]["hidden_assignments"] == {}


@pytest.mark.parametrize("role", [UserRole.division_admin, UserRole.owner])
def test_nothing_is_counted_for_an_unrestricted_viewer(role: UserRole) -> None:
    [shift] = _roster(_client(role), HIDDEN)["shifts"]
    assert shift["hidden_assignments"] == {}


def _versions(roster: dict) -> tuple[int, bool, list[int]]:
    return roster["version"], roster["is_published"], [shift["version"] for shift in roster["shifts"]]


PUBLISHED = (4, True, [4])
NONE_PUBLISHED = (0, False, [])


@pytest.mark.parametrize("role, latest, older", [
    (UserRole.user, PUBLISHED, PUBLISHED),
    (UserRole.unit_admin, (5, False, [5]), (5, False, [3])),
    (UserRole.division_admin, (5, False, [5]), (5, False, [3])),
    (UserRole.owner, (5, False, [5]), (5, False, [3])),
])
def test_only_admins_get_drafts_and_older_versions(role: UserRole, latest: tuple, older: tuple) -> None:
    client = _client(role, can_view=True, published=4)
    for unit_id in (OWN, HIDDEN):
        assert _versions(_roster(client, unit_id)) == latest
        assert _versions(_roster(client, unit_id, version=3)) == older
        assert _versions(_roster(client, unit_id, published_only=True)) == PUBLISHED
    rosters = client.get("/onCall/residentUnits", params={"division_id": str(DIVISION), "month": MONTH}).json()
    assert [_versions(roster) for roster in rosters.values()] == [latest] * len(NURTURED)


def test_a_user_gets_nothing_until_a_roster_is_published() -> None:
    client = _client(UserRole.user, published=None)
    assert _versions(_roster(client, OWN)) == _versions(_roster(client, OWN, version=5)) == NONE_PUBLISHED


def test_a_published_roster_keeps_a_hidden_units_residents_hidden() -> None:
    assert _assignments(_roster(_client(UserRole.user, published=4), HIDDEN)) == NOTHING


@pytest.mark.parametrize("path, params", [
    ("/onCall/dayStations", {"unit_id": str(OWN)}),
    ("/onCall/dayStations/residentUnits", {"division_id": str(DIVISION)}),
    ("/onCall/dayStations/history", {"unit_id": str(OWN)}),
    ("/onCall/dayNotes", {"division_id": str(DIVISION)}),
])
def test_the_scheduling_pages_unpublished_data_is_refused_to_users(path: str, params: dict) -> None:
    assert _client(UserRole.user).get(path, params={**params, "month": MONTH}).status_code == 403


@pytest.mark.parametrize("role, own, other", [
    (UserRole.user, 403, 403), (UserRole.unit_admin, 200, 403),
    (UserRole.division_admin, 200, 200), (UserRole.owner, 200, 200),
])
def test_roster_history_is_for_the_units_admins(role: UserRole, own: int, other: int) -> None:
    client = _client(role, can_view=True)
    statuses = [
        client.get("/onCall/history", params={"unit_id": str(unit_id), "month": MONTH}).status_code
        for unit_id in (OWN, HIDDEN)
    ]
    assert statuses == [own, other]
