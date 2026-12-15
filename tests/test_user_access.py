"""Who may manage users, over HTTP."""
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.dependencies import get_staff_member_submission_service, get_user_access_service, get_user_service
from app.routers import user_router
from app.schemas.schemas import User, UserResponse, UserRole
from app.services.user_access_service import UserAccessService
from tests.authorized_client import (
    ACCOUNT, DIVISION, FOREIGN_DIVISION, SIBLING_DIVISION, make_authz, make_client, make_user,
)

OWN, OTHER, SIBLING, FOREIGN = uuid4(), uuid4(), uuid4(), uuid4()
UNIT_DIVISIONS = {OWN: DIVISION, OTHER: DIVISION, SIBLING: SIBLING_DIVISION, FOREIGN: FOREIGN_DIVISION}
ADMINS = [UserRole.unit_admin, UserRole.division_admin, UserRole.owner]


class FakeUsers:
    def __init__(self, target: UserResponse) -> None:
        self.target = target
        self.changes: list[Any] = []

    def get_user(self, user_id: UUID) -> Optional[UserResponse]:
        return self.target if user_id == self.target.id else None

    def get_all_users(self, division_id: UUID) -> list[UserResponse]:
        return [self.target]

    def create_user(self, data: User) -> User:
        self.changes.append(data)
        return data

    def update_user(self, user_id: UUID, division_id: UUID, user_data: dict) -> bool:
        self.changes.append(user_data)
        return True

    def delete_user(self, user_id: UUID, division_id: UUID) -> None:
        self.changes.append(user_id)


def _client(
    role: Optional[UserRole], target: Optional[UserResponse] = None,
) -> tuple[TestClient, FakeUsers, UserResponse]:
    """`role` None: not logged in."""
    units: Any = SimpleNamespace(get_unit_details=lambda unit_id: (
        {"division_id": UNIT_DIVISIONS[unit_id], "account_id": ACCOUNT} if unit_id in UNIT_DIVISIONS else None
    ))
    target = target or make_user(UserRole.user, OTHER)
    users = FakeUsers(target)
    authz = make_authz(make_user(role, OWN), units) if role else None
    overrides = {
        get_user_service: users,
        get_staff_member_submission_service: None,
        get_user_access_service: UserAccessService(authz, units) if authz else None,
    }
    return make_client(user_router.router, overrides, authz), users, target


def _new_user(role: str = "user", unit_id: Optional[UUID] = OWN, division_id: UUID = DIVISION) -> dict:
    return {
        "name": "New", "email": "new@example.com", "role": role, "divisionId": str(division_id),
        "unitId": str(unit_id) if unit_id else None,
    }


def test_every_endpoint_requires_login() -> None:
    client, users, target = _client(None)
    params = {"division_id": str(DIVISION)}
    responses = [
        client.get("/users", params=params),
        client.post("/users", json=_new_user()),
        client.patch(f"/users/{target.id}", params=params, json={"role": "owner"}),
        client.delete(f"/users/{target.id}", params=params),
    ]
    assert all(response.status_code in (401, 403) for response in responses)
    assert users.changes == []


def test_a_regular_user_is_refused_everywhere() -> None:
    client, users, target = _client(UserRole.user)
    params = {"division_id": str(DIVISION)}
    assert client.get("/users", params=params).status_code == 403
    assert client.post("/users", json=_new_user()).status_code == 403
    assert client.patch(f"/users/{target.id}", params=params, json={"role": "division_admin"}).status_code == 403
    assert client.delete(f"/users/{target.id}", params=params).status_code == 403
    assert users.changes == []


@pytest.mark.parametrize("role", ADMINS)
def test_admins_list_only_divisions_in_their_scope(role: UserRole) -> None:
    client, _, _ = _client(role)
    codes = {
        division_id: client.get("/users", params={"division_id": str(division_id)}).status_code
        for division_id in (DIVISION, SIBLING_DIVISION, FOREIGN_DIVISION)
    }
    assert codes == {
        DIVISION: 200, SIBLING_DIVISION: 200 if role == UserRole.owner else 403, FOREIGN_DIVISION: 403,
    }


@pytest.mark.parametrize("actor, body, status", [
    (UserRole.unit_admin, _new_user(), 200),
    (UserRole.unit_admin, _new_user("unit_admin"), 200),
    (UserRole.unit_admin, _new_user("division_admin"), 403),
    (UserRole.unit_admin, _new_user("owner"), 403),
    (UserRole.unit_admin, _new_user(unit_id=OTHER), 403),
    (UserRole.unit_admin, _new_user(unit_id=None), 403),
    (UserRole.division_admin, _new_user("division_admin", OTHER), 200),
    (UserRole.division_admin, _new_user("owner"), 403),
    (UserRole.division_admin, _new_user(unit_id=SIBLING), 403),
    (UserRole.division_admin, _new_user(unit_id=SIBLING, division_id=SIBLING_DIVISION), 403),
    (UserRole.owner, _new_user("owner"), 200),
    (UserRole.owner, _new_user(unit_id=SIBLING, division_id=SIBLING_DIVISION), 200),
    (UserRole.owner, _new_user(unit_id=FOREIGN, division_id=FOREIGN_DIVISION), 403),
])
def test_creating_users(actor: UserRole, body: dict, status: int) -> None:
    client, users, _ = _client(actor)
    assert client.post("/users", json=body).status_code == status
    assert len(users.changes) == (1 if status == 200 else 0)


@pytest.mark.parametrize("actor, target, changes, status", [
    (UserRole.unit_admin, make_user(UserRole.user, OWN), {"role": "user"}, 403),
    (UserRole.division_admin, make_user(UserRole.user, OTHER), {"role": "division_admin", "unitId": str(OWN)}, 200),
    (UserRole.division_admin, make_user(UserRole.user, OTHER), {"role": "owner"}, 403),
    (UserRole.division_admin, make_user(UserRole.owner, OTHER), {"name": "Renamed"}, 403),
    (UserRole.division_admin, make_user(UserRole.user, SIBLING, SIBLING_DIVISION), {"name": "Renamed"}, 403),
    (UserRole.division_admin, make_user(UserRole.user, OTHER), {"divisionId": str(SIBLING_DIVISION), "unitId": str(SIBLING)}, 403),
    (UserRole.division_admin, make_user(UserRole.user, OTHER), {"unitId": str(SIBLING)}, 403),
    (UserRole.owner, make_user(UserRole.owner, OTHER), {"role": "user"}, 200),
    (UserRole.owner, make_user(UserRole.user, OTHER), {"divisionId": str(SIBLING_DIVISION), "unitId": str(SIBLING)}, 200),
    (UserRole.owner, make_user(UserRole.user, FOREIGN, FOREIGN_DIVISION), {"name": "Renamed"}, 403),
])
def test_updating_users(actor: UserRole, target: UserResponse, changes: dict, status: int) -> None:
    client, users, _ = _client(actor, target)
    response = client.patch(f"/users/{target.id}", params={"division_id": str(target.division_id)}, json=changes)
    assert response.status_code == status
    assert len(users.changes) == (1 if status == 200 else 0)


@pytest.mark.parametrize("actor, target_role, status", [
    (UserRole.unit_admin, UserRole.user, 403),
    (UserRole.division_admin, UserRole.division_admin, 200),
    (UserRole.division_admin, UserRole.owner, 403),
    (UserRole.owner, UserRole.owner, 200),
])
def test_deleting_users(actor: UserRole, target_role: UserRole, status: int) -> None:
    client, users, target = _client(actor, make_user(target_role, OTHER))
    assert client.delete(f"/users/{target.id}", params={"division_id": str(DIVISION)}).status_code == status
    assert len(users.changes) == (1 if status == 200 else 0)
