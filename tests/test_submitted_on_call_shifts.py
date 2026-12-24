from datetime import date
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest

from app.schemas.schemas import MemberMonthlySubmissionUpdate, StaffMemberSubmissionEntry, SubmissionFeature
from app.services.staff_member_submission_service import StaffMemberSubmissionService

UNIT, HOME = uuid4(), uuid4()
DIVISION = uuid4()
MONTH = "2099-01"
STATION, DELETED_STATION = 7, 8
MEMBER = SimpleNamespace(id=uuid4(), unit_id=UNIT)
ROTATING = SimpleNamespace(id=uuid4(), unit_id=HOME)


class FakeSubmissionRepository:
    def __init__(self, on_call_rows: Optional[list[Any]] = None, submitter_ids: Optional[set[UUID]] = None) -> None:
        self.saved: list[list[StaffMemberSubmissionEntry]] = []
        self.on_call_rows = on_call_rows or []
        self.submitter_ids = submitter_ids if submitter_ids is not None else {row.staff_member_id for row in self.on_call_rows}
        self.cleared_elsewhere: list[tuple[UUID, UUID, str]] = []
        self.calls: list[str] = []

    def clear_on_call_shifts_in_other_units(self, unit_id: UUID, staff_member_id: UUID, month: str) -> int:
        self.cleared_elsewhere.append((unit_id, staff_member_id, month))
        self.calls.append("clear")
        return 0

    def upsert_many(
        self, unit_id: UUID, staff_member_id: UUID, month: str, entries: list[StaffMemberSubmissionEntry],
        submitted_empty: bool = False,
    ) -> list[Any]:
        self.saved.append(entries)
        self.calls.append("upsert")
        return []

    def get_on_call_shifts(self, unit_id: UUID, month: str) -> list[Any]:
        return self.on_call_rows

    def get_on_call_submitter_ids(self, unit_id: UUID, month: str) -> set[UUID]:
        return self.submitter_ids


class FakeMetadataService:
    def __init__(self) -> None:
        self.opened_checks = 0
        self.pulled: list[tuple[UUID, str, SubmissionFeature, Optional[UUID]]] = []

    def assert_window_open(self, *args: Any) -> None:
        self.opened_checks += 1

    def get_friday_mode(self, *args: Any) -> None:
        return None

    def mark_pulled(self, unit_id: UUID, month: str, feature: SubmissionFeature, pulled_by: Optional[UUID]) -> None:
        self.pulled.append((unit_id, month, feature, pulled_by))


class FakeStaffService:
    def find_logged_in_member(self, *args: Any) -> Any:
        return MEMBER

    def find_logged_in_rotational_resident(self, *args: Any) -> None:
        return None

    def is_rotated_out(self, *args: Any) -> bool:
        return False

    def get_members_by_ids(self, member_ids: set[UUID]) -> list[Any]:
        return [member for member in (MEMBER, ROTATING) if member.id in member_ids]


class FakeStationService:
    def get_by_ids(self, ids: list[int], division_id: UUID, include_deleted: bool = True) -> dict[int, Any]:
        assert division_id == DIVISION and not include_deleted
        return {station_id: SimpleNamespace(id=station_id) for station_id in ids if station_id == STATION}


def _service(
    repository: FakeSubmissionRepository, metadata: FakeMetadataService,
) -> StaffMemberSubmissionService:
    return StaffMemberSubmissionService(
        repository,  # type: ignore[arg-type]
        metadata,  # type: ignore[arg-type]
        FakeStaffService(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(get_existing_ids_for_unit=lambda *args: set()),  # type: ignore[arg-type]
        FakeStationService(),  # type: ignore[arg-type]
        SimpleNamespace(get_unit_details=lambda unit_id: {"division_id": DIVISION}),  # type: ignore[arg-type]
    )


def _update(station_id: int) -> MemberMonthlySubmissionUpdate:
    return MemberMonthlySubmissionUpdate(
        entries=[StaffMemberSubmissionEntry(date=date(2099, 1, 3), on_call_station_id=station_id)],
    )


def test_submits_an_on_call_shift_in_the_open_window() -> None:
    repository, metadata = FakeSubmissionRepository(), FakeMetadataService()
    _service(repository, metadata).update_member_month(UNIT, MONTH, _update(STATION), {"id": "user"})
    assert metadata.opened_checks == 1
    assert repository.saved[0][0].on_call_station_id == STATION


def test_a_submission_takes_off_the_shifts_submitted_before_in_other_units() -> None:
    repository, metadata = FakeSubmissionRepository(), FakeMetadataService()
    _service(repository, metadata).update_member_month(UNIT, MONTH, _update(STATION), {"id": "user"})
    assert repository.cleared_elsewhere == [(UNIT, MEMBER.id, MONTH)]
    assert repository.calls == ["clear", "upsert"]


def test_refuses_a_station_that_is_not_an_active_one_of_the_division() -> None:
    repository, metadata = FakeSubmissionRepository(), FakeMetadataService()
    with pytest.raises(ValueError, match="On-call station not found"):
        _service(repository, metadata).update_member_month(UNIT, MONTH, _update(DELETED_STATION), {"id": "user"})
    assert repository.saved == []


def test_an_on_call_shift_needs_a_date() -> None:
    with pytest.raises(ValueError):
        StaffMemberSubmissionEntry(date=None, on_call_station_id=STATION)


def test_pull_returns_the_submitted_shifts_with_each_member_unit_and_marks_the_pull() -> None:
    rows = [
        SimpleNamespace(staff_member_id=MEMBER.id, date=date(2099, 1, 3), on_call_station_id=STATION),
        SimpleNamespace(staff_member_id=ROTATING.id, date=date(2099, 1, 4), on_call_station_id=STATION),
        SimpleNamespace(staff_member_id=uuid4(), date=date(2099, 1, 5), on_call_station_id=STATION),
    ]
    metadata = FakeMetadataService()
    puller = uuid4()
    result = _service(FakeSubmissionRepository(rows), metadata).pull_on_call_shifts(UNIT, MONTH, puller)
    assert [(shift.unit_id, shift.staff_member_id, shift.date) for shift in result.shifts] == [
        (UNIT, MEMBER.id, date(2099, 1, 3)),
        (HOME, ROTATING.id, date(2099, 1, 4)),
    ]
    assert metadata.pulled == [(UNIT, MONTH, SubmissionFeature.on_call, puller)]


def test_pull_lists_who_submitted_also_without_shifts() -> None:
    rows = [SimpleNamespace(staff_member_id=MEMBER.id, date=date(2099, 1, 3), on_call_station_id=STATION)]
    repository = FakeSubmissionRepository(rows, submitter_ids={MEMBER.id, ROTATING.id})
    result = _service(repository, FakeMetadataService()).pull_on_call_shifts(UNIT, MONTH, None)
    assert {(submitter.unit_id, submitter.staff_member_id) for submitter in result.submitters} == {
        (UNIT, MEMBER.id), (HOME, ROTATING.id),
    }
