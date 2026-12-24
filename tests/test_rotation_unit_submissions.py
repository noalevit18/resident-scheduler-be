from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.context import bind_current_user
from app.dependencies import get_authorization_service, get_staff_member_submission_service
from app.models.models import StaffType
from app.repositories.staff_repository import is_active_in_month
from app.routers import staff_member_submission_router
from app.schemas.schemas import UserRole
from app.services.authorization_service import AuthorizationError, AuthorizationService
from app.services.staff_member_submission_service import StaffMemberSubmissionService
from app.services.staff_service import StaffService

HOME, ICU = uuid4(), uuid4()
DIVISION = uuid4()
MONTH, OTHER_MONTH = "2099-01", "2099-02"
USER, STRANGER_USER = uuid4(), uuid4()


def _member(unit_id: UUID, name: str, **fields: Any) -> SimpleNamespace:
    return SimpleNamespace(**{
        "id": uuid4(), "unit_id": unit_id, "name": name, "staff_type": StaffType.RESIDENT,
        "active_since": None, "archived_since": None, **fields,
    })


ROTATING = _member(HOME, "Rotating")
STAYING = _member(HOME, "Staying")
# Moved from resident to additional staff from OTHER_MONTH on: a record per period.
MOVED_USER = uuid4()
MOVED_RESIDENT = _member(HOME, "Moved", archived_since=OTHER_MONTH)
MOVED_ADDITIONAL = _member(HOME, "Moved", staff_type=StaffType.ADDITIONAL, active_since=OTHER_MONTH)
INTERN_USER = uuid4()
INTERN = _member(HOME, "Intern", staff_type=StaffType.INTERN)
ARCHIVED = _member(HOME, "Archived", archived_since=MONTH)


class FakeStaffRepository:
    """ROTATING (the user) and ARCHIVED rotate from HOME into ICU in MONTH; ICU has no residents of its own."""

    def get_all(self, unit_id: UUID) -> list[Any]:
        return [ROTATING, STAYING] if unit_id == HOME else []

    def get_by_user_id(self, user_id: UUID, unit_id: UUID) -> list[Any]:
        records = {USER: [ROTATING], MOVED_USER: [MOVED_RESIDENT, MOVED_ADDITIONAL], INTERN_USER: [INTERN]}
        return records.get(user_id, []) if unit_id == HOME else []

    def get_rotational_resident_by_user_id(self, user_id: UUID, unit_id: UUID, month: str) -> Optional[Any]:
        return ROTATING if (user_id, unit_id, month) == (USER, ICU, MONTH) else None

    def get_rotational_residents(self, unit_id: UUID, month: str) -> list[Any]:
        return [ROTATING, ARCHIVED] if (unit_id, month) == (ICU, MONTH) else []

    def get_rotational_resident_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        return set(ids) & {ROTATING.id} if (unit_id, month) == (ICU, MONTH) else set()

    def get_existing_ids(self, ids: list[UUID], unit_id: UUID) -> set[UUID]:
        return {m.id for m in self.get_all(unit_id)} & set(ids)

    def get_rotated_out_units(self, unit_id: UUID, month: str) -> dict[UUID, set[UUID]]:
        return {ROTATING.id: {ICU}} if (unit_id, month) == (HOME, MONTH) else {}


class FakeSubmissionRepository:
    def __init__(self) -> None:
        self.saved: list[tuple[UUID, UUID, str]] = []
        self.read: list[tuple[UUID, UUID, str]] = []

    def get_by_member_month(self, unit_id: UUID, staff_member_id: UUID, month: str) -> list[Any]:
        self.read.append((unit_id, staff_member_id, month))
        return []

    def get_submitted_staff_ids(self, unit_id: UUID, month: str) -> set[UUID]:
        return {member_id for unit, member_id, saved_month in self.saved if (unit, saved_month) == (unit_id, month)}

    def clear_on_call_shifts_in_other_units(self, unit_id: UUID, staff_member_id: UUID, month: str) -> int:
        return 0

    def upsert_many(
        self, unit_id: UUID, staff_member_id: UUID, month: str, entries: list, submitted_empty: bool = False,
    ) -> list[Any]:
        self.saved.append((unit_id, staff_member_id, month))
        return []


def _service() -> tuple[StaffMemberSubmissionService, FakeSubmissionRepository]:
    repository = FakeSubmissionRepository()
    users = SimpleNamespace(get_logged_in_user_id=lambda current_user: current_user["id"])
    service = StaffMemberSubmissionService(
        repository,  # type: ignore[arg-type]
        SimpleNamespace(get_friday_mode=lambda *args: None),  # type: ignore[arg-type]
        StaffService(FakeStaffRepository(), users, SimpleNamespace()),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(get_existing_ids_for_unit=lambda *args: set()),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
    )
    return service, repository


def _client(role: UserRole, user_id: UUID = USER) -> tuple[TestClient, FakeSubmissionRepository]:
    """A client logged in with the real authorization rules, as a HOME user of `role`."""
    service, repository = _service()
    user = SimpleNamespace(id=user_id, role=role, unit_id=HOME, division_id=DIVISION)
    authz = AuthorizationService(
        SimpleNamespace(get_logged_in_user=lambda current_user: user),  # type: ignore[arg-type]
        SimpleNamespace(get_unit_details=lambda unit_id: {"division_id": DIVISION}),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
    )
    app = FastAPI()
    app.include_router(staff_member_submission_router.router)
    app.dependency_overrides[bind_current_user] = lambda: {"id": user_id}
    app.dependency_overrides[get_authorization_service] = lambda: authz
    app.dependency_overrides[get_staff_member_submission_service] = lambda: service
    return TestClient(app), repository


@pytest.mark.parametrize("role", [UserRole.user, UserRole.unit_admin])
def test_rotating_resident_submits_in_the_rotation_unit(role: UserRole) -> None:
    client, repository = _client(role)
    params = {"unit_id": str(ICU), "month": MONTH}
    assert client.post("/submissions", params=params, json={"entries": []}).status_code == 200
    assert client.get("/submissions", params=params).status_code == 200
    assert repository.saved == repository.read == [(ICU, ROTATING.id, MONTH)]


@pytest.mark.parametrize("user_id, month", [(USER, OTHER_MONTH), (STRANGER_USER, MONTH)])
def test_not_rotating_that_month_is_denied(user_id: UUID, month: str) -> None:
    client, repository = _client(UserRole.user, user_id)
    with pytest.raises(AuthorizationError):
        client.post("/submissions", params={"unit_id": str(ICU), "month": month}, json={"entries": []})
    assert repository.saved == []


@pytest.mark.parametrize("role", [UserRole.user, UserRole.unit_admin])
def test_rotating_resident_submits_at_home_only_in_the_other_months(role: UserRole) -> None:
    client, repository = _client(role)
    with pytest.raises(AuthorizationError):
        client.post("/submissions", params={"unit_id": str(HOME), "month": MONTH}, json={"entries": []})
    assert repository.saved == []
    params = {"unit_id": str(HOME), "month": OTHER_MONTH}
    assert client.post("/submissions", params=params, json={"entries": []}).status_code == 200
    assert repository.saved == [(HOME, ROTATING.id, OTHER_MONTH)]


def test_rotating_unit_admin_reads_only_their_own_submission_there() -> None:
    client, repository = _client(UserRole.unit_admin)
    params = {"unit_id": str(ICU), "month": MONTH, "staff_member_id": str(STAYING.id)}
    with pytest.raises(AuthorizationError):
        client.get("/submissions", params=params)
    assert repository.read == []


def test_admin_views_a_rotating_residents_submission_only_in_their_month() -> None:
    client, repository = _client(UserRole.division_admin)
    params = {"unit_id": str(ICU), "staff_member_id": str(ROTATING.id)}
    assert client.get("/submissions", params={**params, "month": MONTH}).status_code == 200
    assert client.get("/submissions", params={**params, "month": OTHER_MONTH}).status_code == 404
    assert repository.read == [(ICU, ROTATING.id, MONTH)]


@pytest.mark.parametrize("user_id, month, expected", [
    (INTERN_USER, MONTH, INTERN),
    (MOVED_USER, MONTH, MOVED_RESIDENT),
    (MOVED_USER, OTHER_MONTH, MOVED_ADDITIONAL),
])
def test_non_resident_staff_submit_as_the_record_of_the_month(user_id: UUID, month: str, expected: SimpleNamespace) -> None:
    client, repository = _client(UserRole.user, user_id)
    params = {"unit_id": str(HOME), "month": month}
    assert client.post("/submissions", params=params, json={"entries": []}).status_code == 200
    assert client.get("/submissions", params=params).status_code == 200
    assert repository.saved == repository.read == [(HOME, expected.id, month)]


def test_status_lists_non_resident_staff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeStaffRepository, "get_all", lambda self, unit_id: [STAYING, INTERN])
    service, _ = _service()
    assert [row["name"] for row in service.get_submission_status(HOME, MONTH)] == ["Staying", "Intern"]


def test_status_lists_residents_where_they_submit() -> None:
    service, repository = _service()

    def names(unit_id: UUID, month: str) -> list[str]:
        return [row["name"] for row in service.get_submission_status(unit_id, month)]

    assert names(ICU, MONTH) == ["Rotating"]
    assert names(HOME, MONTH) == ["Staying"]
    assert names(ICU, OTHER_MONTH) == []
    assert names(HOME, OTHER_MONTH) == ["Rotating", "Staying"]
    # Already submitted at home: still listed there.
    repository.saved.append((HOME, ROTATING.id, MONTH))
    assert names(HOME, MONTH) == ["Rotating", "Staying"]


def test_is_active_in_month() -> None:
    assert is_active_in_month(None, None, MONTH)
    assert is_active_in_month(MONTH, OTHER_MONTH, MONTH)
    assert not is_active_in_month(OTHER_MONTH, None, MONTH)
    assert not is_active_in_month(None, MONTH, MONTH)
