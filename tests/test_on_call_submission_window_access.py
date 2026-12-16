"""Who may read a unit's on-call submission window: an external physician's account may belong to another unit."""
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.dependencies import get_staff_member_submission_metadata_service
from app.routers import on_call_constraint_router
from app.schemas.schemas import UserRole
from tests.authorized_client import DIVISION, FOREIGN_DIVISION, make_authz, make_client, make_user

OWN, OTHER, FOREIGN = uuid4(), uuid4(), uuid4()
UNITS = SimpleNamespace(
    get_unit_details=lambda unit_id: {"division_id": FOREIGN_DIVISION if unit_id == FOREIGN else DIVISION},
)


@pytest.mark.parametrize("role", [UserRole.user, UserRole.unit_admin])
@pytest.mark.parametrize("unit_id, expected", [(OWN, 200), (OTHER, 200), (FOREIGN, 403)])
def test_the_window_is_open_to_the_whole_division(role: UserRole, unit_id: UUID, expected: int) -> None:
    client = make_client(
        on_call_constraint_router.router,
        {get_staff_member_submission_metadata_service: SimpleNamespace(get=lambda *args: None)},
        make_authz(make_user(role, OWN), UNITS),
    )
    path = f"{on_call_constraint_router.router.prefix}/submissions/metadata"
    assert client.get(path, params={"unit_id": str(unit_id), "month": "2099-01"}).status_code == expected
