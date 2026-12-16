from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.dependencies import get_staff_service
from app.models.models import StaffMember, StaffType
from app.repositories.staff_repository import StaffRepository
from app.routers import staff_router
from app.schemas.schemas import UserRole
from app.services.staff_service import StaffService
from tests.authorized_client import ACCOUNT, DIVISION, FOREIGN_DIVISION, OTHER_ACCOUNT, make_authz, make_client, make_user

UNIT, SIBLING_UNIT, FOREIGN_UNIT = uuid4(), uuid4(), uuid4()
UNITS = {
    UNIT: {"division_id": DIVISION, "account_id": ACCOUNT},
    SIBLING_UNIT: {"division_id": DIVISION, "account_id": ACCOUNT},
    FOREIGN_UNIT: {"division_id": FOREIGN_DIVISION, "account_id": OTHER_ACCOUNT},
}
URL = "/staff/preferredOnCallStations"


class FakeStaffRepository:
    def __init__(self, members: list[StaffMember]) -> None:
        self.members = members
        self.saved: Optional[tuple[str, dict[UUID, list[int]]]] = None

    def get_by_ids(self, member_ids: set[UUID]) -> list[StaffMember]:
        return [member for member in self.members if member.id in member_ids]

    def set_preferred_on_call_stations(self, month: str, station_ids_by_member: dict[UUID, list[int]]) -> None:
        self.saved = (month, station_ids_by_member)


def member(unit_id: UUID, **overrides: Any) -> StaffMember:
    return StaffMember(**{"id": uuid4(), "unit_id": unit_id, "name": "Dana", "staff_type": StaffType.RESIDENT, **overrides})


def client_as(role: UserRole, *members: StaffMember) -> tuple[TestClient, FakeStaffRepository]:
    repository = FakeStaffRepository(list(members))
    service = StaffService(repository, SimpleNamespace(), SimpleNamespace())  # type: ignore[arg-type]
    authz = make_authz(make_user(role, unit_id=UNIT), SimpleNamespace(get_unit_details=UNITS.get))
    return make_client(staff_router.router, {get_staff_service: service}, authz), repository


def body(*members: StaffMember) -> dict:
    return {"month": "2026-12", "stationIdsByMember": {str(m.id): [8, 7, 8] for m in members}}


def test_a_division_admin_sets_several_units_residents_at_once() -> None:
    own, sibling = member(UNIT), member(SIBLING_UNIT)
    client, repository = client_as(UserRole.division_admin, own, sibling)
    assert client.put(URL, json=body(own, sibling)).status_code == 204
    assert repository.saved == ("2026-12", {own.id: [7, 8], sibling.id: [7, 8]})


@pytest.mark.parametrize("role, unit_id", [
    (UserRole.user, UNIT), (UserRole.unit_admin, SIBLING_UNIT), (UserRole.division_admin, FOREIGN_UNIT),
])
def test_one_member_out_of_reach_refuses_them_all(role: UserRole, unit_id: UUID) -> None:
    own, other = member(UNIT), member(unit_id)
    client, repository = client_as(role, own, other)
    assert client.put(URL, json=body(own, other)).status_code == 403
    assert repository.saved is None


def test_a_unit_admin_sets_their_own_units_and_unknown_members_or_months_are_refused() -> None:
    own = member(UNIT)
    client, repository = client_as(UserRole.unit_admin, own)
    assert client.put(URL, json=body(own, member(UNIT))).status_code == 404
    assert client.put(URL, json={**body(own), "month": "12-2026"}).status_code == 422
    assert client.put(URL, json={"month": "2026-12", "stationIdsByMember": {}}).status_code == 422
    assert repository.saved is None
    assert client.put(URL, json=body(own)).status_code == 204


def test_only_that_months_list_is_replaced() -> None:
    kept = member(UNIT, month_preferred_on_call_stations={"2026-11": [1], "2026-12": [2]})
    unset = member(UNIT, month_preferred_on_call_stations=None)
    chain: Any = SimpleNamespace(all=lambda: [kept, unset])
    for name in ("filter", "order_by", "populate_existing", "with_for_update"):
        setattr(chain, name, lambda *_: chain)
    commits: list[bool] = []
    db = SimpleNamespace(query=lambda *_: chain, commit=lambda: commits.append(True))
    StaffRepository(db).set_preferred_on_call_stations("2026-12", {kept.id: [], unset.id: [3]})  # type: ignore[arg-type]
    assert kept.month_preferred_on_call_stations == {"2026-11": [1], "2026-12": []}
    assert unset.month_preferred_on_call_stations == {"2026-12": [3]}
    assert commits == [True]
