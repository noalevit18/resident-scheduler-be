"""Privacy mode: hiding units' daily schedules from the division's other units, over HTTP."""
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.dependencies import (
    get_constraint_service,
    get_metadata_service,
    get_schedule_privacy_service,
    get_schedule_service,
)
from app.models.models import UnitMode
from app.routers import constraint_router, metadata_router, schedule_router
from app.schemas.schemas import UserRole
from app.services.metadata_service import MetadataService
from app.services.schedule_privacy_service import SchedulePrivacyService
from app.services.schedule_service import ScheduleService
from tests.authorized_client import ACCOUNT, DIVISION, FOREIGN_DIVISION, make_authz, make_client, make_user

MONTH = "2099-01"
# PRIVATE permits PERMITTED only; the nurtured NICU sees it anyway. OPEN and the NICU have no privacy.
PRIVATE, PERMITTED, OTHER, OPEN, NICU = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
UNITS = {PRIVATE: False, PERMITTED: False, OTHER: False, OPEN: False, NICU: True}


class FakeUnits:
    def get_unit_details(self, unit_id: UUID) -> Optional[dict]:
        return {"division_id": DIVISION, "account_id": ACCOUNT} if unit_id in UNITS else None

    def get_nurtured_by_unit(self, division_id: UUID) -> dict[UUID, bool]:
        return UNITS

    def get_private_schedule_units(self, division_id: UUID) -> dict[UUID, set[UUID]]:
        return {PRIVATE: {PERMITTED}}


class FakeScheduleRepository:
    """Version 2 is the latest, a draft; version 1 is published."""
    versions = [
        SimpleNamespace(
            id=version, version=version, is_published=version == 1, published_at=None, published_by=None,
            constraints_version=None, on_call_version=None, created_by=None,
            created_at=datetime(2099, 1, version, tzinfo=timezone.utc),
        )
        for version in (2, 1)
    ]

    def get_version_row(self, unit_id: UUID, month: str, version: int) -> Optional[SimpleNamespace]:
        return next((row for row in self.versions if row.version == version), None)

    def get_version_status(self, unit_id: UUID, month: str) -> SimpleNamespace:
        return self.versions[0]

    def get_latest_published(self, unit_id: UUID, month: str) -> SimpleNamespace:
        return self.versions[1]

    def get_version_history(self, unit_id: UUID, month: str) -> list[SimpleNamespace]:
        return self.versions

    def get_stations(self, version_id: int) -> list:
        return []

    def get_seniors(self, version_id: int) -> list:
        return []

    def get_pinned_versions(self, version_id: int) -> list:
        return []


class FakeConstraints:
    def get_monthly_constraints(self, unit_id: UUID, month: str, version: Optional[int] = None) -> dict:
        return {"constraints": [], "user_comments": []}

    def get_version_history(self, unit_id: UUID, month: str) -> list:
        return []


def _client(router: Any, role: UserRole, unit_id: Optional[UUID]) -> TestClient:
    units: Any = FakeUnits()
    stations: Any = SimpleNamespace(
        get_unit_versions=lambda unit_id: {}, get_by_ids=lambda *args, **kwargs: {}, get_on_call_station_ids=lambda ids: {},
    )
    unit_rows = [
        SimpleNamespace(
            id=i, name=str(i), active=True, mode=UnitMode.RESIDENTS, on_call_color=None, is_nurtured=nurtured,
            min_rotational_residents=None,
        )
        for i, nurtured in UNITS.items()
    ]
    schedule_args: Any = (FakeScheduleRepository(), stations, None, None, None, None, None, None)
    metadata_repository: Any = SimpleNamespace(get_units=lambda division_id: unit_rows)
    return make_client(
        router,
        {
            get_schedule_service: ScheduleService(*schedule_args),
            get_constraint_service: FakeConstraints(),
            get_metadata_service: MetadataService(metadata_repository),
            get_schedule_privacy_service: SchedulePrivacyService(units),
        },
        make_authz(make_user(role, unit_id), units),
    )


def _params(unit_id: UUID, **extra: Any) -> dict:
    return {"unit_id": str(unit_id), "month": MONTH, **extra}


VIEWERS = pytest.mark.parametrize("role, home_unit, sees_private", [
    (UserRole.user, PRIVATE, True),
    (UserRole.user, PERMITTED, True),
    (UserRole.user, OTHER, False),
    (UserRole.user, NICU, True),
    (UserRole.user, None, False),
    (UserRole.unit_admin, PRIVATE, True),
    (UserRole.unit_admin, PERMITTED, True),
    (UserRole.unit_admin, OTHER, False),
    (UserRole.unit_admin, NICU, True),
    (UserRole.division_admin, OTHER, True),
    (UserRole.division_admin, None, True),
    (UserRole.owner, None, True),
])


@VIEWERS
def test_schedule_is_refused_only_for_a_hidden_unit(role: UserRole, home_unit: Optional[UUID], sees_private: bool) -> None:
    client = _client(schedule_router.router, role, home_unit)
    expected = 200 if sees_private else 403
    assert client.get("/schedule", params=_params(PRIVATE)).status_code == expected
    assert client.get("/schedule", params=_params(PRIVATE, version=1)).status_code == expected
    for unit_id in (OPEN, NICU):
        assert client.get("/schedule", params=_params(unit_id)).status_code == 200


@VIEWERS
def test_metadata_says_which_schedules_are_visible(role: UserRole, home_unit: Optional[UUID], sees_private: bool) -> None:
    response = _client(metadata_router.router, role, home_unit).get("/metadata", params={"division_id": str(DIVISION)})
    visible = {UUID(unit_id): unit["is_schedule_visible"] for unit_id, unit in response.json()["units"].items()}
    assert visible == {**{unit_id: True for unit_id in UNITS}, PRIVATE: sees_private}


def test_metadata_of_another_division_is_refused() -> None:
    client = _client(metadata_router.router, UserRole.division_admin, None)
    assert client.get("/metadata", params={"division_id": str(FOREIGN_DIVISION)}).status_code == 403


def test_metadata_requires_login() -> None:
    client = make_client(metadata_router.router, {get_metadata_service: None, get_schedule_privacy_service: None})
    assert client.get("/metadata", params={"division_id": str(DIVISION)}).status_code in (401, 403)


@VIEWERS
def test_constraints_are_visible_with_the_schedule(role: UserRole, home_unit: Optional[UUID], sees_private: bool) -> None:
    client = _client(constraint_router.router, role, home_unit)
    assert client.get("/constraints", params=_params(PRIVATE)).status_code == (200 if sees_private else 403)
    assert client.get("/constraints", params=_params(OPEN)).status_code == 200
    # Older versions are history: admins only.
    is_admin = role != UserRole.user
    older = client.get("/constraints", params=_params(PRIVATE, version_id=1)).status_code
    assert older == (200 if is_admin and sees_private else 403)
    assert client.get("/constraints", params=_params(OPEN, version_id=1)).status_code == (200 if is_admin else 403)


@pytest.mark.parametrize("router, path", [
    (schedule_router.router, "/schedule/history"), (constraint_router.router, "/constraints/history"),
])
def test_history_is_for_the_units_admins(router: Any, path: str) -> None:
    for role, home_unit, expected in (
        (UserRole.user, PRIVATE, 403), (UserRole.user, NICU, 403), (UserRole.unit_admin, PERMITTED, 403),
        (UserRole.unit_admin, PRIVATE, 200), (UserRole.division_admin, None, 200), (UserRole.owner, None, 200),
    ):
        assert _client(router, role, home_unit).get(path, params=_params(PRIVATE)).status_code == expected


# --- drafts ---

@pytest.mark.parametrize("role, home_unit, edits", [
    (UserRole.user, OPEN, False),
    (UserRole.user, OTHER, False),
    (UserRole.unit_admin, OTHER, False),
    (UserRole.unit_admin, OPEN, True),
    (UserRole.division_admin, None, True),
    (UserRole.owner, None, True),
])
def test_only_who_manages_the_unit_gets_drafts(role: UserRole, home_unit: Optional[UUID], edits: bool) -> None:
    client = _client(schedule_router.router, role, home_unit)
    assert client.get("/schedule", params=_params(OPEN)).json()["version"] == (2 if edits else 1)
    assert client.get("/schedule", params=_params(OPEN, published_only=False)).json()["version"] == (2 if edits else 1)
    assert client.get("/schedule", params=_params(OPEN, published_only=True)).json()["version"] == 1
    assert client.get("/schedule", params=_params(OPEN, version=2)).status_code == (200 if edits else 404)
    assert client.get("/schedule", params=_params(OPEN, version=1)).json()["version"] == 1


@pytest.mark.parametrize("role, sees_older", [(UserRole.user, False), (UserRole.unit_admin, True)])
def test_only_admins_get_an_older_published_version(
    role: UserRole, sees_older: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    older, latest = (
        SimpleNamespace(**{**vars(FakeScheduleRepository.versions[1]), "id": version, "version": version})
        for version in (1, 2)
    )
    monkeypatch.setattr(FakeScheduleRepository, "versions", [latest, older])
    monkeypatch.setattr(FakeScheduleRepository, "get_latest_published", lambda self, unit_id, month: latest)
    client = _client(schedule_router.router, role, OPEN)
    assert client.get("/schedule", params=_params(OPEN, version=1)).status_code == (200 if sees_older else 404)
    assert client.get("/schedule", params=_params(OPEN, version=2)).status_code == 200
