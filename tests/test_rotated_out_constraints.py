from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest

from app.dependencies import get_constraint_service, get_on_call_constraint_service, get_unit_service
from app.routers import constraint_router, on_call_constraint_router
from app.schemas.schemas import SubmissionFeature, UserRole
from app.services.constraint_service import ConstraintService
from app.services.staff_member_submission_metadata_service import StaffMemberSubmissionMetadataService
from tests.authorized_client import ACCOUNT, DIVISION, make_authz, make_client, make_user

HOME, ICU, OTHER = uuid4(), uuid4(), uuid4()
ROTATING, STRANGER = uuid4(), uuid4()
MONTH = "2099-01"
VACATION, SICK = 1, 2
FRIDAY = date(2099, 1, 2)
PULLED_AT = datetime(2098, 12, 20, tzinfo=timezone.utc)


class FakeUnits:
    def get_unit_details(self, unit_id: UUID) -> dict:
        return {"division_id": DIVISION, "account_id": ACCOUNT}

    def get_active_resident_mode_unit_ids(self, division_id: UUID) -> list[UUID]:
        return [HOME]


def _row(type_id: Optional[int], day: int, held: list[UUID], pulled: list[UUID], ranks: Optional[dict] = None) -> Any:
    return SimpleNamespace(
        type_id=type_id, date=date(2099, 1, day), staff_member_ids=held, submitted_staff_member_ids=pulled,
        staff_member_ranks=ranks or {},
    )


def _comment(day: Optional[int], comment: str, member: UUID = ROTATING, updated_at: datetime = PULLED_AT) -> Any:
    return SimpleNamespace(
        staff_member_id=member, date=date(2099, 1, day) if day else None, constraint_type_id=VACATION if day else None,
        rank=None, comment=comment, updated_at=updated_at,
    )


def _client(
    role: UserRole = UserRole.unit_admin, unit_id: UUID = HOME, rows: Any = (), submissions: Any = (),
    pulled_at: Optional[datetime] = None,
) -> Any:
    service = ConstraintService(
        SimpleNamespace(get_by_month=lambda unit, month: rows if unit == ICU else []),  # type: ignore[arg-type]
        SimpleNamespace(  # type: ignore[arg-type]
            get_by_unit_month=lambda unit, month: submissions if unit == ICU else [],
        ),
        SimpleNamespace(get_pulled_at=lambda *args: pulled_at),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(  # type: ignore[arg-type]
            get_rotated_out_units=lambda unit, month: {ROTATING: {ICU}} if unit == HOME else {},
        ),
    )
    units: Any = FakeUnits()
    return make_client(
        constraint_router.router, {get_constraint_service: service}, make_authz(make_user(role, unit_id), units),
    )


def _get(client: Any, unit_id: UUID = HOME) -> Any:
    return client.get("/constraints/rotatedOut", params={"unit_id": str(unit_id), "month": MONTH})


def _listed(body: dict) -> set[tuple]:
    return {
        (row["type_id"], row["date"], tuple(row["staff_member_ids"]), row["staff_member_ranks"].get(str(ROTATING)))
        for row in body["constraints"]
    }


def test_a_home_unit_sees_no_request_before_it_is_pulled() -> None:
    body = _get(_client(submissions=[_comment(5, "Wedding"), _comment(None, "Thanks")])).json()
    assert body == {"constraints": [], "user_comments": []}


def test_a_home_unit_sees_what_the_rotation_unit_holds() -> None:
    body = _get(_client(rows=[
        _row(VACATION, 5, [ROTATING, STRANGER], [ROTATING, STRANGER]),
        _row(SICK, 7, [ROTATING], []),
        _row(SICK, 8, [STRANGER], []),
        _row(None, FRIDAY.day, [ROTATING, STRANGER], [ROTATING, STRANGER], {str(ROTATING): 1, str(STRANGER): 2}),
        # Pulled, then removed by the rotation unit.
        _row(VACATION, 9, [], [ROTATING]),
    ])).json()
    assert _listed(body) == {
        (VACATION, "2099-01-05", (str(ROTATING),), None), (SICK, "2099-01-07", (str(ROTATING),), None),
        (None, "2099-01-02", (str(ROTATING),), 1),
    }
    assert {row["unit_id"] for row in body["constraints"]} == {str(ICU)}
    assert str(STRANGER) not in str(body)


def test_a_home_unit_sees_the_comments_submitted_before_the_pull() -> None:
    body = _get(_client(pulled_at=PULLED_AT, submissions=[
        _comment(5, "Wedding"), _comment(None, "Thanks"), _comment(6, "Later", updated_at=PULLED_AT + timedelta(hours=1)),
        _comment(5, "Not theirs", member=STRANGER),
    ])).json()
    [comments] = body["user_comments"]
    assert comments["staff_member_id"] == str(ROTATING)
    assert [entry["comment"] for entry in comments["comments"]] == ["Wedding", "Thanks"]


@pytest.mark.parametrize("pull_information, expected", [
    (None, None), ({}, None), ({"constraints": {"pulled_at": PULLED_AT.isoformat(), "pulled_by": None}}, PULLED_AT),
])
def test_when_a_month_was_pulled(pull_information: Optional[dict], expected: Optional[datetime]) -> None:
    row = SimpleNamespace(pull_information=pull_information) if pull_information is not None else None
    repository: Any = SimpleNamespace(get_by_unit_month=lambda *args: row)
    unused: Any = None
    service = StaffMemberSubmissionMetadataService(repository, unused, unused)
    assert service.get_pulled_at(ICU, MONTH, SubmissionFeature.constraints) == expected


@pytest.mark.parametrize("role, unit_id, expected", [
    (UserRole.user, HOME, 403), (UserRole.unit_admin, OTHER, 403), (UserRole.unit_admin, HOME, 200),
    (UserRole.division_admin, OTHER, 200), (UserRole.owner, OTHER, 200),
])
def test_only_the_home_units_admins_read_them(role: UserRole, unit_id: UUID, expected: int) -> None:
    assert _get(_client(role, unit_id)).status_code == expected


@pytest.mark.parametrize("role, expected", [
    (UserRole.user, 403), (UserRole.unit_admin, 200), (UserRole.division_admin, 200), (UserRole.owner, 200),
])
def test_only_admins_read_on_call_constraints(role: UserRole, expected: int) -> None:
    units: Any = FakeUnits()
    service = SimpleNamespace(
        get_monthly_constraints=lambda *args: {"constraints": [], "user_comments": [], "version": 0},
    )
    client = make_client(
        on_call_constraint_router.router, {get_on_call_constraint_service: service, get_unit_service: units},
        make_authz(make_user(role, HOME), units),
    )
    for path, params in (
        ("/on-call-constraints", {"unit_id": str(HOME)}),
        ("/on-call-constraints/residentUnits", {"division_id": str(DIVISION)}),
    ):
        assert client.get(path, params={**params, "month": MONTH}).status_code == expected
