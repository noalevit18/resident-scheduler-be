"""The unit management page's settings, over HTTP."""
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.dependencies import get_unit_service
from app.routers import unit_router
from app.schemas.schemas import UserRole
from app.services.unit_service import UnitService
from tests.authorized_client import ACCOUNT, DIVISION, FOREIGN_DIVISION, make_authz, make_client, make_user

WARD, OTHER, INACTIVE, NICU, FOREIGN = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()


class FakeDb:
    def __init__(self, taken_name: Optional[str], unit: SimpleNamespace) -> None:
        self.taken_name, self.unit, self.committed, self.rolled_back = taken_name, unit, False, False

    def commit(self) -> None:
        if self.unit.name == self.taken_name:
            raise IntegrityError("update", {}, Exception("units_division_id_name_key"))
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class FakeRepository:
    def __init__(self, unit_id: UUID) -> None:
        division = SimpleNamespace(name="Division", account_id=ACCOUNT, account=None)
        self.unit = SimpleNamespace(
            id=unit_id, name="Ward", division_id=FOREIGN_DIVISION if unit_id == FOREIGN else DIVISION, division=division,
            is_nurtured=unit_id == NICU, on_call_color=None, min_rotational_residents=None, is_schedule_private=False,
        )
        self.permitted: set[UUID] = set()
        self.db = FakeDb("Taken", self.unit)

    def get_by_id(self, unit_id: UUID) -> Optional[SimpleNamespace]:
        return self.unit if unit_id == self.unit.id else None

    def get_active_regular_unit_ids(self, division_id: UUID) -> set[UUID]:
        return {WARD, OTHER}

    def get_permitted_unit_ids(self, unit_id: UUID) -> list[UUID]:
        return sorted(self.permitted)

    def replace_permitted_units(self, unit_id: UUID, permitted_unit_ids: set[UUID]) -> None:
        self.permitted = permitted_unit_ids


def _put(
    body: dict, unit_id: UUID = WARD, role: UserRole = UserRole.unit_admin, home_unit: Optional[UUID] = None,
) -> tuple[Any, FakeRepository]:
    repository = FakeRepository(unit_id)
    service = UnitService(repository)  # type: ignore[arg-type]
    client = make_client(
        unit_router.router, {get_unit_service: service}, make_authz(make_user(role, home_unit or unit_id), service),
    )
    return client.put(f"/units/{unit_id}/settings", json={"name": "Ward", **body}), repository


def test_settings_are_saved_and_returned() -> None:
    response, repository = _put({
        "name": "  New name ", "onCallColor": "#00C07F", "isSchedulePrivate": True, "permittedUnitIds": [str(OTHER)],
    })
    assert response.status_code == 200
    assert response.json() == {
        "unit_id": str(WARD), "is_nurtured": False, "name": "New name", "on_call_color": "#00c07f",
        "min_rotational_residents": None, "is_schedule_private": True,
        "permitted_unit_ids": [str(OTHER)],
    }
    assert repository.db.committed


def test_turning_privacy_off_keeps_the_permitted_units() -> None:
    response, repository = _put({"isSchedulePrivate": False, "permittedUnitIds": [str(OTHER)]})
    assert response.status_code == 200
    assert repository.permitted == {OTHER}


def test_a_nurtured_unit_has_a_minimum_of_residents() -> None:
    response, repository = _put({"minRotationalResidents": 2}, unit_id=NICU)
    assert response.status_code == 200
    assert repository.unit.min_rotational_residents == 2


@pytest.mark.parametrize("unit_id, body, code", [
    (NICU, {"isSchedulePrivate": True}, "unit_privacy_not_supported"),
    (WARD, {"minRotationalResidents": 2}, "unit_min_residents_not_supported"),
    (WARD, {"permittedUnitIds": [str(WARD)]}, "unit_invalid_permitted_units"),
    (WARD, {"permittedUnitIds": [str(NICU)]}, "unit_invalid_permitted_units"),
    (WARD, {"permittedUnitIds": [str(INACTIVE)]}, "unit_invalid_permitted_units"),
    (WARD, {"permittedUnitIds": [str(FOREIGN)]}, "unit_invalid_permitted_units"),
])
def test_invalid_settings_are_rejected(unit_id: UUID, body: dict, code: str) -> None:
    response, repository = _put(body, unit_id=unit_id)
    assert response.status_code == 400
    assert response.json()["error"] == code
    assert not repository.db.committed


@pytest.mark.parametrize("body", [{"name": "  "}, {"onCallColor": "blue"}, {"minRotationalResidents": -1}])
def test_malformed_settings_are_rejected(body: dict) -> None:
    assert _put(body)[0].status_code == 422


def test_a_taken_name_conflicts() -> None:
    response, repository = _put({"name": "Taken"})
    assert response.status_code == 409
    assert response.json()["error"] == "unit_duplicate_name"
    assert repository.db.rolled_back


@pytest.mark.parametrize("unit_id, role, home_unit, status", [
    (WARD, UserRole.user, WARD, 403),
    (WARD, UserRole.unit_admin, OTHER, 403),
    (WARD, UserRole.unit_admin, WARD, 200),
    (WARD, UserRole.division_admin, OTHER, 200),
    (FOREIGN, UserRole.division_admin, OTHER, 403),
    (WARD, UserRole.owner, OTHER, 200),
])
def test_only_the_units_admins_may_save(unit_id: UUID, role: UserRole, home_unit: UUID, status: int) -> None:
    assert _put({}, unit_id, role, home_unit)[0].status_code == status
