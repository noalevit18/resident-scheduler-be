"""On-call handled for the whole division or per unit: saving, history, unpublishing and publishing, over HTTP."""
from datetime import datetime, timezone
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
    get_on_call_day_station_service,
    get_on_call_scheduling_service,
    get_on_call_settings_service,
    get_on_call_shift_service,
    get_on_call_privacy_service,
    get_unit_service,
)
from app.models.models import OnCallVersionKind
from app.routers import on_call_router
from app.schemas.schemas import OnCallGeneralSettingsResponse, OnCallGeneralSettingsWrite, OnCallSchedulingScope, UserRole
from app.services.authorization_service import AuthorizationError, AuthorizationService
from app.services.on_call_day_station_service import OnCallDayStationError
from app.services.on_call_scheduling_service import OnCallSchedulingService

MONTH = "2099-01"
ACCOUNT, DIVISION, OTHER_DIVISION = uuid4(), uuid4(), uuid4()
UNIT, SIBLING, FOREIGN, NURTURED = uuid4(), uuid4(), uuid4(), uuid4()
DIVISION_OF = {UNIT: DIVISION, SIBLING: DIVISION, FOREIGN: OTHER_DIVISION, NURTURED: DIVISION}
ROSTER, DAY_STATIONS = OnCallVersionKind.ROSTER, OnCallVersionKind.DAY_STATIONS


def _version(number: int, *entities: tuple[UUID, OnCallVersionKind]) -> SimpleNamespace:
    return SimpleNamespace(
        version=number, created_at=datetime(2099, 1, number, tzinfo=timezone.utc), created_by=None,
        entities=[SimpleNamespace(unit_id=unit_id, kind=kind) for unit_id, kind in entities],
    )


class FakeVersions:
    """Version 1 saved both units, 2 only the sibling, 3 only the unit's day stations."""

    def __init__(self) -> None:
        self.saves = 0
        self.rows = [
            _version(3, (UNIT, DAY_STATIONS)),
            _version(2, (SIBLING, ROSTER)),
            _version(1, (UNIT, ROSTER), (SIBLING, ROSTER)),
        ]

    def division_of(self, unit_id: UUID) -> Optional[UUID]:
        return DIVISION_OF.get(unit_id)

    def is_nurtured(self, unit_id: UUID) -> bool:
        return unit_id == NURTURED

    def get_history(self, division_id: UUID, month: str) -> list[SimpleNamespace]:
        return self.rows

    def get_version(self, division_id: UUID, month: str, version: int) -> Optional[SimpleNamespace]:
        return next((row for row in self.rows if row.version == version), None)

    def transaction(self, division_id: UUID, month: str, created_by: Optional[UUID], body: Any) -> int:
        result = body(SimpleNamespace(version=4))
        self.saves += 1
        return result

    def resolve(self, unit_id: UUID, month: str, kind: OnCallVersionKind, at_most: Optional[int]) -> Optional[int]:
        return max(
            (
                row.version for row in self.rows for entity in row.entities
                if (entity.unit_id, entity.kind) == (unit_id, kind) and (at_most is None or row.version <= at_most)
            ),
            default=None,
        )

    def unit_name(self, unit_id: UUID) -> Optional[str]:
        return "Sibling" if unit_id == SIBLING else None


class FakeShifts:
    """Every saved roster is published until it's unpublished."""

    def __init__(self) -> None:
        self.published = {(UNIT, 1), (SIBLING, 1), (SIBLING, 2)}

    def get_published_unit_ids(self, unit_ids: list[UUID], month: str, version: int) -> list[UUID]:
        return [unit_id for unit_id in unit_ids if (unit_id, version) in self.published]

    def unpublish_versions(self, unit_ids: list[UUID], month: str, version: int) -> None:
        self.published -= {(unit_id, version) for unit_id in unit_ids}


class FakeEntities:
    def __init__(self) -> None:
        self.written: list[UUID] = []
        self.published: list[UUID] = []

    def validate_entries(self, *args: Any) -> None: ...

    validate_shifts = validate_entries

    def write_entries(self, unit_id: UUID, *args: Any) -> None:
        self.written.append(unit_id)

    write_shifts = write_entries

    def publish_version(self, unit_id: UUID, month: str, version: int, published_by: UUID) -> dict:
        self.published.append(unit_id)
        # Publishing itself is covered elsewhere: "not found" proves the request got past authorization.
        raise ValueError("not found")


    def update_monthly_shifts(self, unit_id: UUID, *args: Any) -> dict:
        self.written.append(unit_id)
        raise ValueError("stop here")

    def replace_month(self, unit_id: UUID, *args: Any) -> dict:
        self.written.append(unit_id)
        raise OnCallDayStationError("stop", "stop here")


class FakeSettings:
    def __init__(self, scope: str) -> None:
        self.current = OnCallGeneralSettingsResponse(scheduling_scope=OnCallSchedulingScope(scope))

    def is_unit_scoped(self, division_id: UUID) -> bool:
        return self.current.scheduling_scope.value == "unit"

    def get_general_settings(self, division_id: UUID) -> OnCallGeneralSettingsResponse:
        return self.current

    def update_general_settings(self, division_id: UUID, data: OnCallGeneralSettingsWrite) -> OnCallGeneralSettingsResponse:
        self.current = OnCallGeneralSettingsResponse(
            shift_length_hours=data.shift_length_hours,
            scheduling_scope=data.scheduling_scope or self.current.scheduling_scope,
            units_can_view_each_other=(
                self.current.units_can_view_each_other if data.units_can_view_each_other is None
                else data.units_can_view_each_other
            ),
        )
        return self.current


class Api:
    def __init__(self, scope: str, role: UserRole = UserRole.unit_admin) -> None:
        self.versions, self.shifts, self.entities = FakeVersions(), FakeShifts(), FakeEntities()
        settings = FakeSettings(scope)
        units = SimpleNamespace(get_unit_details=lambda unit_id: (
            {"division_id": DIVISION_OF[unit_id], "account_id": ACCOUNT, "is_nurtured": unit_id == NURTURED}
            if unit_id in DIVISION_OF else None
        ))
        divisions = SimpleNamespace(get_division_details=lambda division_id: {"account_id": ACCOUNT})
        user = SimpleNamespace(id=uuid4(), role=role, unit_id=UNIT, division_id=DIVISION if role == UserRole.division_admin else None)
        users = SimpleNamespace(get_logged_in_user=lambda current_user: user)
        scheduling = OnCallSchedulingService(
            self.versions, self.shifts, self.entities, self.entities, self.entities, settings,  # type: ignore[arg-type]
        )

        app = FastAPI()
        app.include_router(on_call_router.router)

        @app.exception_handler(AuthorizationError)
        def _forbidden(request: Request, exc: AuthorizationError) -> JSONResponse:
            return JSONResponse(status_code=403, content={"error": "forbidden", "message": str(exc)})

        app.dependency_overrides[bind_current_user] = lambda: {}
        # The real authorization rules, over fake users and units.
        app.dependency_overrides[get_authorization_service] = (
            lambda: AuthorizationService(users, units, divisions)  # type: ignore[arg-type]
        )
        app.dependency_overrides[get_unit_service] = lambda: units
        app.dependency_overrides[get_on_call_settings_service] = lambda: settings
        app.dependency_overrides[get_on_call_shift_service] = lambda: self.entities
        app.dependency_overrides[get_on_call_day_station_service] = lambda: self.entities
        app.dependency_overrides[get_on_call_privacy_service] = (
            lambda: SimpleNamespace(require_visible=lambda *args: None)  # see test_on_call_privacy.py
        )
        app.dependency_overrides[get_on_call_scheduling_service] = lambda: scheduling
        self.client = TestClient(app)

    def request(self, method: str, path: str, unit_id: UUID = UNIT, **kwargs: Any) -> Any:
        return self.client.request(method, f"/onCall{path}", params={"unit_id": str(unit_id), "month": MONTH}, **kwargs)

    def save(self, **fields: Any) -> Any:
        return self.request("PUT", "/scheduling", json={"accountId": str(ACCOUNT), **fields})


def _part(unit_id: UUID) -> dict:
    return {"unitId": str(unit_id), "entries": []}


# --- Saving ---

@pytest.mark.parametrize("fields", [
    {"rosters": [_part(UNIT), _part(SIBLING)]},
    {"rosters": [_part(SIBLING)], "dayStations": [_part(UNIT), _part(SIBLING)]},
    {"rosters": [_part(SIBLING)], "isPublished": True},
])
def test_another_units_roster_is_saved_only_division_wide(fields: dict) -> None:
    api = Api("unit")
    response = api.save(**fields)
    assert (response.status_code, response.json()["error"]) == (400, "on_call_unit_scope")
    assert response.json()["message"]
    assert (api.versions.saves, api.entities.written) == (0, [])

    assert Api("division").save(**fields).status_code == 200


@pytest.mark.parametrize("role", [UserRole.division_admin, UserRole.owner])
@pytest.mark.parametrize("is_published", [False, True])
def test_division_admin_saves_several_units_rosters_per_unit(role: UserRole, is_published: bool) -> None:
    api = Api("unit", role)
    response = api.save(
        constraints=_part(UNIT), rosters=[_part(UNIT), _part(SIBLING)], dayStations=[_part(SIBLING)],
        isPublished=is_published,
    )
    assert (response.status_code, response.json()) == (200, {"version": 4})
    assert api.versions.saves == 1
    # Day stations, constraints, then rosters.
    assert api.entities.written == [SIBLING, UNIT, UNIT, SIBLING]

    # Viewing another unit, without the viewed unit's roster.
    assert Api("unit", role).save(rosters=[_part(SIBLING)], isPublished=is_published).status_code == 200


@pytest.mark.parametrize("is_published", [False, True])
def test_unit_admin_still_saves_only_their_units_roster_per_unit(is_published: bool) -> None:
    api = Api("unit")
    response = api.save(rosters=[_part(UNIT), _part(SIBLING)], isPublished=is_published)
    assert (response.status_code, response.json()["error"]) == (400, "on_call_unit_scope")
    assert (api.versions.saves, api.entities.written) == (0, [])


@pytest.mark.parametrize("role", [UserRole.division_admin, UserRole.owner])
def test_division_admin_saves_no_roster_of_another_division(role: UserRole) -> None:
    api = Api("unit", role)
    response = api.save(rosters=[_part(UNIT), _part(FOREIGN)])
    assert (response.status_code, response.json()["error"]) == (400, "invalid_on_call_scheduling")
    assert (api.versions.saves, api.entities.written) == (0, [])


def _based(unit_id: UUID, base_version: int) -> dict:
    return {**_part(unit_id), "baseVersion": base_version}


@pytest.mark.parametrize("scope, role", [("division", UserRole.unit_admin), ("unit", UserRole.division_admin)])
def test_a_save_from_a_stale_version_gets_409(scope: str, role: UserRole) -> None:
    api = Api(scope, role)
    # The sibling's roster is at 2, and the unit's constraints were never saved.
    for fields in ({"rosters": [_based(UNIT, 1), _based(SIBLING, 1)]}, {"constraints": _based(UNIT, 1)}):
        response = api.save(**fields)
        assert response.status_code == 409
        assert response.json()["error"] == "on_call_version_conflict"
    assert "The on-call roster of Sibling was changed by someone else" in api.save(rosters=[_based(SIBLING, 1)]).json()["message"]
    assert (api.versions.saves, api.entities.written) == (0, [])


def test_two_editors_save_their_units_from_their_current_versions() -> None:
    unit_admin, division_admin = Api("unit"), Api("unit", UserRole.division_admin)
    response = unit_admin.save(constraints=_based(UNIT, 0), rosters=[_based(UNIT, 1)], dayStations=[_based(UNIT, 3)])
    assert response.status_code == 200
    response = division_admin.save(rosters=[_based(SIBLING, 2)], isPublished=True)
    assert response.status_code == 200
    assert (unit_admin.entities.written, division_admin.entities.written) == ([UNIT, UNIT, UNIT], [SIBLING])


@pytest.mark.parametrize("role", [UserRole.division_admin, UserRole.owner])
def test_another_units_constraints_are_refused_per_unit(role: UserRole) -> None:
    # Division admins and owners, so that it's the scope that refuses them and not authorization, even alongside
    # rosters of several units.
    response = Api("unit", role).save(constraints=_part(SIBLING), rosters=[_part(UNIT), _part(SIBLING)])
    assert (response.status_code, response.json()["error"]) == (400, "on_call_unit_scope")


@pytest.mark.parametrize("scope", ["division", "unit"])
def test_unit_admin_transfers_a_station_between_units(scope: str) -> None:
    api = Api(scope)
    response = api.save(rosters=[_part(UNIT)], dayStations=[_part(UNIT), _part(SIBLING)])
    assert response.status_code == 200
    assert api.entities.written == [UNIT, SIBLING, UNIT]

    assert Api(scope).save(dayStations=[_part(SIBLING)]).status_code == 200


def test_a_station_isnt_transferred_to_another_division() -> None:
    api = Api("unit")
    assert api.save(dayStations=[_part(UNIT), _part(FOREIGN)]).status_code == 400
    assert api.entities.written == []
    assert api.request("PUT", "/dayStations", FOREIGN, json={"entries": []}).status_code == 403


@pytest.mark.parametrize("scope, role, allowed", [
    ("division", UserRole.unit_admin, True), ("unit", UserRole.unit_admin, True), ("unit", UserRole.user, False),
])
def test_any_admin_of_the_division_changes_a_units_day_stations(scope: str, role: UserRole, allowed: bool) -> None:
    api = Api(scope, role)
    response = api.request("PUT", "/dayStations", SIBLING, json={"entries": []})
    assert (response.status_code != 403) == allowed
    assert api.entities.written == ([SIBLING] if allowed else [])


def test_the_units_own_data_is_saved_per_unit() -> None:
    api = Api("unit")
    response = api.save(constraints=_part(UNIT), rosters=[_part(UNIT)], dayStations=[_part(UNIT)])
    assert (response.status_code, response.json()) == (200, {"version": 4})
    assert api.entities.written == [UNIT, UNIT, UNIT]


# --- History ---

def _history(api: Api) -> list[tuple[int, set[str], list[str]]]:
    return [
        (row["version"], {entity["unit_id"] for entity in row["entities"]}, row["published_unit_ids"])
        for row in api.request("GET", "/scheduling/history").json()
    ]


def test_history_lists_every_version_division_wide() -> None:
    assert _history(Api("division")) == [
        (3, {str(UNIT)}, []),
        (2, {str(SIBLING)}, [str(SIBLING)]),
        (1, {str(UNIT), str(SIBLING)}, [str(UNIT), str(SIBLING)]),
    ]


def test_history_is_limited_to_the_unit_per_unit() -> None:
    assert _history(Api("unit")) == [(3, {str(UNIT)}, []), (1, {str(UNIT)}, [str(UNIT)])]


# --- Unpublishing ---

@pytest.mark.parametrize("scope, still_published", [
    ("division", {(SIBLING, 2)}),
    ("unit", {(SIBLING, 1), (SIBLING, 2)}),
])
def test_unpublish_covers_the_scope(scope: str, still_published: set) -> None:
    api = Api(scope)
    assert api.request("POST", "/scheduling/history/1/unpublish").status_code == 204
    assert api.shifts.published == still_published


def test_unpublishing_a_version_without_the_unit() -> None:
    api = Api("unit")
    assert api.request("POST", "/scheduling/history/2/unpublish").status_code == 404
    assert (SIBLING, 2) in api.shifts.published

    assert Api("division").request("POST", "/scheduling/history/2/unpublish").status_code == 204


def test_a_version_with_only_the_units_day_stations_has_nothing_to_unpublish() -> None:
    api = Api("unit")
    published = set(api.shifts.published)
    assert api.request("POST", "/scheduling/history/3/unpublish").status_code == 204
    assert api.shifts.published == published


# --- Publishing a unit's saved version: who may ---

@pytest.mark.parametrize("scope, unit_id, allowed", [
    ("division", UNIT, True),
    ("division", SIBLING, True),
    ("division", FOREIGN, False),
    ("unit", UNIT, True),
    ("unit", SIBLING, False),
    ("unit", FOREIGN, False),
])
def test_unit_admin_publishes_within_the_scope(scope: str, unit_id: UUID, allowed: bool) -> None:
    api = Api(scope)
    response = api.request("POST", "/history/1/publish", unit_id)
    assert response.status_code == (404 if allowed else 403)
    assert api.entities.published == ([unit_id] if allowed else [])


@pytest.mark.parametrize("scope", ["division", "unit"])
def test_publishing_needs_an_admin(scope: str) -> None:
    api = Api(scope, UserRole.user)
    assert api.request("POST", "/history/1/publish").status_code == 403
    assert api.entities.published == []


@pytest.mark.parametrize("scope", ["division", "unit"])
def test_unit_admin_unpublishes_only_their_own_units_version(scope: str) -> None:
    assert Api(scope).request("POST", "/history/1/unpublish", SIBLING).status_code == 403


# --- Changing another unit: who may ---

WRITES = [
    ("POST", "", {"entries": []}),
    ("PUT", "/scheduling", {"accountId": str(ACCOUNT), "rosters": [_part(SIBLING)]}),
    # Its own permission, even when all it saves is day stations.
    ("PUT", "/scheduling", {"accountId": str(ACCOUNT), "dayStations": [_part(SIBLING)]}),
    ("POST", "/scheduling/history/1/unpublish", None),
    ("POST", "/history/1/publish", None),
]


@pytest.mark.parametrize("method, path, body", WRITES)
@pytest.mark.parametrize("scope, role, allowed", [
    ("division", UserRole.unit_admin, True),
    ("unit", UserRole.unit_admin, False),
    ("unit", UserRole.division_admin, True),
    ("unit", UserRole.owner, True),
    ("division", UserRole.user, False),
])
def test_who_changes_another_unit(
    scope: str, role: UserRole, allowed: bool, method: str, path: str, body: Optional[dict],
) -> None:
    api = Api(scope, role)
    published = set(api.shifts.published)
    response = api.request(method, path, SIBLING, json=body)
    assert response.status_code != 422
    assert (response.status_code != 403) == allowed
    changed = bool(api.entities.written or api.entities.published or api.shifts.published != published)
    assert changed == allowed


# --- Changing the setting: who may ---

@pytest.mark.parametrize("role, allowed", [
    (UserRole.unit_admin, False), (UserRole.division_admin, True), (UserRole.owner, True),
])
@pytest.mark.parametrize("before, after", [("division", "unit"), ("unit", "division")])
def test_changing_the_scope_needs_a_division_admin(role: UserRole, allowed: bool, before: str, after: str) -> None:
    api = Api(before, role)
    response = api.request("PUT", "/generalSettings", json={"shiftLengthHours": 24, "schedulingScope": after})
    assert response.status_code == (200 if allowed else 403)
    current = api.request("GET", "/generalSettings").json()["scheduling_scope"]
    assert current == (after if allowed else before)


@pytest.mark.parametrize("role, allowed", [
    (UserRole.unit_admin, False), (UserRole.division_admin, True), (UserRole.owner, True),
])
def test_changing_whether_units_view_each_other_needs_a_division_admin(role: UserRole, allowed: bool) -> None:
    api = Api("division", role)
    response = api.request("PUT", "/generalSettings", json={"shiftLengthHours": 26, "unitsCanViewEachOther": False})
    assert response.status_code == (200 if allowed else 403)
    current = api.request("GET", "/generalSettings").json()
    assert (current["shift_length_hours"], current["units_can_view_each_other"]) == ((26, False) if allowed else (24, True))


@pytest.mark.parametrize("extra", [{}, {"schedulingScope": "unit"}, {"schedulingScope": "unit", "unitsCanViewEachOther": True}])
def test_unit_admin_saves_the_other_settings(extra: dict) -> None:
    response = Api("unit").request("PUT", "/generalSettings", json={"shiftLengthHours": 26, **extra})
    assert response.status_code == 200
    assert response.json() == {"shift_length_hours": 26, "scheduling_scope": "unit", "units_can_view_each_other": True}


# --- Nurtured units, staffed by the division's residents ---

@pytest.mark.parametrize("is_published", [False, True])
def test_unit_admin_saves_a_nurtured_units_roster_per_unit(is_published: bool) -> None:
    api = Api("unit")
    response = api.save(rosters=[_part(UNIT), _part(NURTURED)], isPublished=is_published)
    assert response.status_code == 200, response.json()
    assert set(api.entities.written) == {UNIT, NURTURED}


def test_unit_admin_still_saves_no_other_plain_units_roster_beside_a_nurtured_one() -> None:
    response = Api("unit").save(rosters=[_part(NURTURED), _part(SIBLING)])
    assert response.status_code == 400
    assert response.json()["error"] == "on_call_unit_scope"


def test_unit_admin_publishes_a_nurtured_units_roster_per_unit() -> None:
    api = Api("unit")
    assert api.request("POST", "/history/1/publish", unit_id=NURTURED).status_code == 404  # past authorization
    assert api.request("POST", "/history/1/publish", unit_id=SIBLING).status_code == 403
