"""The preferred number of on-call shifts submitted with the general comment, and admins editing the comments."""
from datetime import date
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.models.models import StaffMemberOnCallSubmission
from app.repositories.on_call_submission_repository import OnCallSubmissionRepository, OnCallSubmitter
from app.schemas.schemas import OnCallSubmissionCommentsUpdate, OnCallSubmissionEntry
from app.services.constraint_service import get_users_comments
from app.services.on_call_submission_service import OnCallSubmissionService

UNIT, MEMBER = uuid4(), uuid4()
MONTH = "2026-12"


def _row(row_date: date | None, comment: str | None = None, count: int | None = None) -> StaffMemberOnCallSubmission:
    return StaffMemberOnCallSubmission(
        unit_id=UNIT, staff_member_id=MEMBER, month=MONTH, date=row_date, comment=comment, preferred_shift_count=count,
    )


def test_the_count_goes_only_with_the_general_comment() -> None:
    assert OnCallSubmissionEntry(date=None, preferred_shift_count=5).preferred_shift_count == 5
    with pytest.raises(ValidationError):
        OnCallSubmissionEntry(date=date(2026, 12, 3), preferred_shift_count=5)
    with pytest.raises(ValidationError):
        OnCallSubmissionEntry(date=None, preferred_shift_count=32)


def test_the_count_is_listed_with_the_comments_even_without_a_comment() -> None:
    other = uuid4()
    rows = [
        _row(None, "Prefer weekends", 4), _row(date(2026, 12, 3), "Exam"),
        StaffMemberOnCallSubmission(unit_id=UNIT, staff_member_id=other, month=MONTH, date=None, preferred_shift_count=0),
    ]
    by_member = {entry.staff_member_id: entry for entry in get_users_comments(rows, lambda s: s.submitter_id)}
    assert by_member[MEMBER].preferred_shift_count == 4
    assert [c.comment for c in by_member[MEMBER].comments] == ["Prefer weekends", "Exam"]
    assert by_member[other].preferred_shift_count == 0
    assert by_member[other].comments == []


class _Session:
    def __init__(self) -> None:
        self.added: list[Any] = []
        self.deleted: list[Any] = []

    def add(self, row: Any) -> None:
        self.added.append(row)

    def delete(self, row: Any) -> None:
        self.deleted.append(row)

    def commit(self) -> None: ...


class _Repository(OnCallSubmissionRepository):
    def __init__(self, rows: list[StaffMemberOnCallSubmission]) -> None:
        self.session = _Session()
        super().__init__(self.session)  # type: ignore[arg-type]
        self.rows = rows

    def get_by_submitter_month(self, unit_id: UUID, submitter: OnCallSubmitter, month: str) -> list[Any]:
        return self.rows


def _not_in_unit(member_id: UUID, unit_id: UUID) -> None:
    if member_id != MEMBER:
        raise ValueError("Staff member not found")


def _service(rows: list[StaffMemberOnCallSubmission], repository: _Repository | None = None) -> OnCallSubmissionService:
    return OnCallSubmissionService(
        repository or _Repository(rows),
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(get_staff_member=_not_in_unit),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(get_by_ids=lambda ids, unit_id: []),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
    )


def test_an_admin_edits_the_comments_and_count() -> None:
    general, exam, other_day = _row(None, "Old", 3), _row(date(2026, 12, 3), "Exam"), _row(date(2026, 12, 4), "Keep")
    result = _service([general, exam, other_day]).update_comments(UNIT, MONTH, OnCallSubmissionCommentsUpdate(
        staff_member_id=MEMBER, general_comment="New", preferred_shift_count=6,
        dated_comments=[{"date": date(2026, 12, 3), "comment": ""}, {"date": date(2026, 12, 9), "comment": "Added"}],
    ))
    assert (general.comment, general.preferred_shift_count) == ("New", 6)
    assert exam.comment is None
    assert other_day.comment == "Keep"
    assert result.preferred_shift_count == 6
    assert [(c.date, c.comment) for c in result.comments] == [(None, "New"), (date(2026, 12, 4), "Keep")]


def test_an_admin_adds_a_comment_for_someone_who_hasnt_submitted_without_submitting_for_them() -> None:
    repository = _Repository([])
    result = _service([], repository).update_comments(
        UNIT, MONTH, OnCallSubmissionCommentsUpdate(staff_member_id=MEMBER, general_comment="Asked by phone", preferred_shift_count=3),
    )
    [added] = repository.session.added
    assert (added.date, added.comment, added.preferred_shift_count, added.added_by_admin) == (None, "Asked by phone", 3, True)
    assert result.preferred_shift_count == 3


def test_an_emptied_comment_an_admin_added_is_removed() -> None:
    added = _row(None, "Asked by phone", 3)
    added.added_by_admin = True
    repository = _Repository([added])
    result = _service([], repository).update_comments(UNIT, MONTH, OnCallSubmissionCommentsUpdate(staff_member_id=MEMBER))
    assert repository.session.deleted == [added]
    assert (result.comments, result.preferred_shift_count) == ([], None)


def test_nothing_is_added_when_the_edit_is_empty() -> None:
    repository = _Repository([])
    _service([], repository).update_comments(UNIT, MONTH, OnCallSubmissionCommentsUpdate(staff_member_id=MEMBER))
    assert repository.session.added == []


def test_an_admin_edits_only_the_units_submitters() -> None:
    with pytest.raises(ValueError):
        _service([]).update_comments(UNIT, MONTH, OnCallSubmissionCommentsUpdate(staff_member_id=uuid4(), general_comment="x"))
    with pytest.raises(ValueError):
        _service([]).update_comments(UNIT, MONTH, OnCallSubmissionCommentsUpdate(external_physician_id=uuid4(), general_comment="x"))


def test_an_edit_names_exactly_one_submitter() -> None:
    with pytest.raises(ValidationError):
        OnCallSubmissionCommentsUpdate(general_comment="x")
