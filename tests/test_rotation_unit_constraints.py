from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest

from app.dependencies import get_on_call_constraint_service, get_unit_service
from app.routers import on_call_constraint_router
from app.schemas.schemas import ConstraintEntry, MonthlyConstraintsUpdate, SubmissionFeature, UserRole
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


ER = uuid4()
ICU_OWN = uuid4()
NOT_ROTATING = uuid4()
OWN_STAFF = {HOME: [ROTATING, STRANGER, NOT_ROTATING], ICU: [ICU_OWN]}


class FakeConstraints:
    """Each unit's current calendar, as ConstraintRepository keeps it: a save is a new version of the whole month."""

    def __init__(self, by_unit: dict[UUID, list[Any]]) -> None:
        self.by_unit = by_unit
        self.saves: list[UUID] = []

    def get_by_month(self, unit_id: UUID, month: str) -> list[Any]:
        return self.by_unit.get(unit_id, [])

    def get_current_version(self, unit_id: UUID, month: str) -> Optional[int]:
        return self.saves.count(unit_id) or None

    def save_entries_snapshot(
        self, unit_id: UUID, month: str, entries: list[Any], created_by: Optional[UUID],
        carry_forward_untouched: bool = True, submitted_staff_member_ids_by_key: Optional[dict] = None,
    ) -> list[Any]:
        self.saves.append(unit_id)
        previous = {(row.type_id, row.date): row for row in self.by_unit.get(unit_id, [])}
        submitted_by_key = submitted_staff_member_ids_by_key or {}
        touched = {entry.date for entry in entries}
        kept = [row for row in previous.values() if carry_forward_untouched and row.date not in touched]
        self.by_unit[unit_id] = kept + [
            _row(
                entry.type_id, entry.date.day, list(entry.staff_member_ids),
                submitted_by_key.get(
                    (entry.type_id, entry.date),
                    previous[(entry.type_id, entry.date)].submitted_staff_member_ids
                    if (entry.type_id, entry.date) in previous else [],
                ),
                {str(i): rank for i, rank in entry.staff_member_ranks.items()},
            )
            for entry in entries
        ]
        return self.by_unit[unit_id]


def _row(
    type_id: Optional[int], day: int, held: list[UUID], pulled: Optional[list[UUID]] = None, ranks: Optional[dict] = None,
) -> Any:
    return SimpleNamespace(
        id=uuid4().int % 10_000, type_id=type_id, date=date(2099, 1, day), staff_member_ids=held,
        submitted_staff_member_ids=pulled or [], staff_member_ranks=ranks or {}, version=1, created_at=PULLED_AT,
        created_by=None,
    )


def _submission(day: Optional[int], comment: Optional[str] = None, member: UUID = ROTATING) -> Any:
    return SimpleNamespace(
        staff_member_id=member, date=date(2099, 1, day) if day else None, constraint_type_id=VACATION if day else None,
        rank=None, comment=comment, updated_at=PULLED_AT,
    )


def _service(
    constraints: FakeConstraints, submissions: Optional[dict] = None, rotation_units: frozenset = frozenset({ICU}),
) -> ConstraintService:
    submissions = submissions or {}
    rotating = SimpleNamespace(id=ROTATING, unit_id=HOME)
    return ConstraintService(
        constraints,  # type: ignore[arg-type]
        SimpleNamespace(get_by_unit_month=lambda unit, month: submissions.get(unit, [])),  # type: ignore[arg-type]
        SimpleNamespace(mark_pulled=lambda *args: None),  # type: ignore[arg-type]
        SimpleNamespace(get_existing_ids=lambda ids, *args: set(ids)),  # type: ignore[arg-type]
        SimpleNamespace(  # type: ignore[arg-type]
            get_rotational_residents=lambda unit, month: [rotating] if unit in rotation_units and month == MONTH else [],
            get_rotated_out_units=lambda unit, month: (
                {ROTATING: set(rotation_units)} if (unit, month) == (HOME, MONTH) else {}
            ),
            get_unit_member_ids=lambda ids, unit, month=None: set(ids),
            get_all_members=lambda unit: [SimpleNamespace(id=i) for i in OWN_STAFF.get(unit, [])],
        ),
    )


def _held(rows: list[Any]) -> set[tuple]:
    def field(row: Any, name: str) -> Any:
        return row[name] if isinstance(row, dict) else getattr(row, name)

    return {
        (field(row, "type_id"), field(row, "date").day, frozenset(field(row, "staff_member_ids")))
        for row in rows if field(row, "staff_member_ids")
    }


def _calendars() -> FakeConstraints:
    return FakeConstraints({
        HOME: [_row(VACATION, 5, [ROTATING, STRANGER], [ROTATING]), _row(SICK, 7, [STRANGER])],
        ICU: [_row(VACATION, 5, [ROTATING], [ROTATING]), _row(SICK, 6, [ICU_OWN])],
    })


def _save(service: ConstraintService, unit_id: UUID, entries: list[ConstraintEntry]) -> list[Any]:
    return service.update_monthly_constraints(unit_id, MONTH, ACCOUNT, MonthlyConstraintsUpdate(entries=entries), None)


def test_an_edit_in_the_rotation_unit_is_copied_to_the_residents_own_unit() -> None:
    constraints = _calendars()
    _save(_service(constraints), ICU, [
        ConstraintEntry(type_id=VACATION, date=date(2099, 1, 5), staff_member_ids=[]),
        ConstraintEntry(type_id=SICK, date=date(2099, 1, 6), staff_member_ids=[ICU_OWN, ROTATING]),
        ConstraintEntry(type_id=None, date=FRIDAY, staff_member_ids=[ROTATING], staff_member_ranks={ROTATING: 1}),
    ])
    assert _held(constraints.by_unit[ICU]) == {
        (SICK, 6, frozenset({ICU_OWN, ROTATING})), (None, FRIDAY.day, frozenset({ROTATING})),
    }
    # The vacation was removed, a sick day and a Friday rank added; the other residents' constraints stay.
    assert _held(constraints.by_unit[HOME]) == {
        (VACATION, 5, frozenset({STRANGER})), (SICK, 7, frozenset({STRANGER})),
        (SICK, 6, frozenset({ROTATING})), (None, FRIDAY.day, frozenset({ROTATING})),
    }
    [home_rank] = [row for row in constraints.by_unit[HOME] if row.type_id is None]
    assert home_rank.staff_member_ranks == {str(ROTATING): 1}
    # The vacation stays marked as submitted, so a pull doesn't bring it back as new.
    assert [row.submitted_staff_member_ids for row in constraints.by_unit[HOME] if row.date.day == 5] == [[ROTATING]]
    assert constraints.saves == [ICU, HOME]


def test_an_edit_in_the_home_unit_is_copied_to_the_rotation_unit() -> None:
    constraints = _calendars()
    _save(_service(constraints), HOME, [
        ConstraintEntry(type_id=SICK, date=date(2099, 1, 8), staff_member_ids=[ROTATING, STRANGER]),
    ])
    assert _held(constraints.by_unit[ICU]) == {
        (VACATION, 5, frozenset({ROTATING})), (SICK, 6, frozenset({ICU_OWN})), (SICK, 8, frozenset({ROTATING})),
    }
    assert str(STRANGER) not in str(constraints.by_unit[ICU])


def test_an_edit_that_leaves_the_rotating_residents_as_they_were_copies_nothing() -> None:
    constraints = _calendars()
    _save(_service(constraints), ICU, [ConstraintEntry(type_id=SICK, date=date(2099, 1, 6), staff_member_ids=[])])
    assert constraints.saves == [ICU]


def test_a_resident_rotating_into_two_units_is_copied_to_both() -> None:
    constraints = _calendars()
    _save(_service(constraints, rotation_units=frozenset({ICU, ER})), ICU, [
        ConstraintEntry(type_id=SICK, date=date(2099, 1, 9), staff_member_ids=[ROTATING]),
    ])
    assert sorted(map(str, constraints.saves[1:])) == sorted(map(str, [HOME, ER]))
    assert _held(constraints.by_unit[ER]) == {(VACATION, 5, frozenset({ROTATING})), (SICK, 9, frozenset({ROTATING}))}


def test_the_rotation_unit_pulls_the_rotating_residents_submissions_from_their_own_unit() -> None:
    constraints = FakeConstraints({HOME: [_row(SICK, 7, [STRANGER])], ICU: []})
    service = _service(constraints, {
        HOME: [_submission(12, "Wedding"), _submission(13, member=STRANGER)], ICU: [_submission(14, member=ICU_OWN)],
    })
    result = service.pull_member_submissions(ICU, MONTH, None)
    assert _held(constraints.by_unit[ICU]) == {(VACATION, 12, frozenset({ROTATING})), (VACATION, 14, frozenset({ICU_OWN}))}
    assert [comments.staff_member_id for comments in result["user_comments"]] == [ROTATING]
    # Copied to the home unit as pulled, so its own pull won't tell it apart.
    assert [(row.type_id, row.date.day, row.staff_member_ids, row.submitted_staff_member_ids)
            for row in constraints.by_unit[HOME] if ROTATING in row.staff_member_ids] == [
        (VACATION, 12, [ROTATING], [ROTATING]),
    ]


def test_the_rotation_unit_shows_the_latest_constraints_of_their_own_unit_also_before_any_copy() -> None:
    # The rotation was set after the home unit saved them: the rotation unit holds none of them yet.
    constraints = FakeConstraints({
        HOME: [_row(VACATION, 5, [ROTATING, STRANGER], [ROTATING]), _row(SICK, 7, [STRANGER])],
        ICU: [_row(SICK, 6, [ICU_OWN]), _row(SICK, 9, [ROTATING])],
    })
    shown = _service(constraints).get_monthly_constraints(ICU, MONTH)["constraints"]
    assert _held(shown) == {(VACATION, 5, frozenset({ROTATING})), (SICK, 6, frozenset({ICU_OWN}))}
    assert str(STRANGER) not in str(shown)
    assert constraints.saves == []


def test_a_change_in_the_rotation_unit_starts_from_their_own_units_latest_constraints() -> None:
    # The vacation was added by hand.
    constraints = FakeConstraints({
        HOME: [_row(VACATION, 5, [ROTATING, STRANGER])],
        ICU: [_row(SICK, 9, [ROTATING])],
    })
    service = _service(constraints, {HOME: [_submission(12)]})
    service.pull_member_submissions(ICU, MONTH, None)
    # The stale sick day isn't copied back; the vacation and the pulled request are in both calendars.
    expected = {(VACATION, 5, frozenset({ROTATING})), (VACATION, 12, frozenset({ROTATING}))}
    assert _held(constraints.by_unit[ICU]) == expected
    assert {key for key in _held(constraints.by_unit[HOME]) if ROTATING in key[2]} == {
        (VACATION, 5, frozenset({ROTATING, STRANGER})), (VACATION, 12, frozenset({ROTATING})),
    }


def test_the_rotation_unit_hides_its_copies_of_residents_no_longer_rotating_into_it() -> None:
    constraints = FakeConstraints({
        HOME: [_row(VACATION, 8, [NOT_ROTATING])],
        ICU: [_row(SICK, 6, [ICU_OWN, NOT_ROTATING]), _row(SICK, 10, [NOT_ROTATING])],
    })
    shown = _service(constraints).get_monthly_constraints(ICU, MONTH)["constraints"]
    assert _held(shown) == {(SICK, 6, frozenset({ICU_OWN}))}


def test_the_rotation_unit_sees_the_rotating_residents_comments() -> None:
    service = _service(_calendars(), {
        HOME: [_submission(5, "Wedding"), _submission(5, "Not theirs", member=STRANGER)],
        ICU: [_submission(6, "Own", ICU_OWN)],
    })
    comments = {
        c.staff_member_id: [e.comment for e in c.comments]
        for c in service.get_monthly_constraints(ICU, MONTH)["user_comments"]
    }
    assert comments == {ICU_OWN: ["Own"], ROTATING: ["Wedding"]}


@pytest.mark.parametrize("pull_information, expected", [
    (None, None), ({}, None), ({"constraints": {"pulled_at": PULLED_AT.isoformat(), "pulled_by": None}}, PULLED_AT),
])
def test_when_a_month_was_pulled(pull_information: Optional[dict], expected: Optional[datetime]) -> None:
    row = SimpleNamespace(pull_information=pull_information) if pull_information is not None else None
    repository: Any = SimpleNamespace(get_by_unit_month=lambda *args: row)
    unused: Any = None
    service = StaffMemberSubmissionMetadataService(repository, unused, unused)
    assert service.get_pulled_at(ICU, MONTH, SubmissionFeature.constraints) == expected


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
