"""An archived staff member (any type) or external physician isn't on call in the months they're archived in."""
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from app.models.models import OnCallShift
from app.services.on_call_shift_service import OnCallShiftService
from app.services.staff_service import StaffService

UNIT, DIVISION = uuid4(), uuid4()
ACTIVE, ARCHIVED, PHYSICIAN, ARCHIVED_PHYSICIAN = (uuid4() for _ in range(4))
MONTH = "2026-12"


def _shift(day: int) -> OnCallShift:
    return OnCallShift(
        id=day, division_id=DIVISION, unit_id=UNIT, date=date(2026, 12, day), version=1,
        station_assignments={str(ACTIVE): 1, str(ARCHIVED): 2, str(PHYSICIAN): 3, str(ARCHIVED_PHYSICIAN): 4},
        submitted_assignments={}, created_at=datetime.now(timezone.utc),
    )


def _service() -> OnCallShiftService:
    members = [
        SimpleNamespace(id=ACTIVE, active_since=None, archived_since=None),
        SimpleNamespace(id=ARCHIVED, active_since=None, archived_since=MONTH),
    ]
    staff = StaffService(SimpleNamespace(get_by_ids=lambda ids: [m for m in members if m.id in ids]), None, None)  # type: ignore[arg-type]
    physicians: Any = SimpleNamespace(get_by_ids=lambda ids, unit_id: {
        PHYSICIAN: SimpleNamespace(activation_date=date(2026, 1, 1), archived_at=None),
        ARCHIVED_PHYSICIAN: SimpleNamespace(activation_date=date(2026, 1, 1), archived_at=datetime(2026, 12, 3)),
    })
    repository: Any = SimpleNamespace(get_by_month=lambda unit_id, month: [_shift(1), _shift(2)], get_version_status=lambda *a: None)
    return OnCallShiftService(repository, None, staff, physicians, None)  # type: ignore[arg-type]


def test_an_archived_residents_and_physicians_shifts_are_left_out_of_the_roster() -> None:
    roster = _service().get_monthly(UNIT, MONTH)
    assert [{str(key): station for key, station in shift.station_assignments.items()} for shift in roster.shifts] == [
        {str(ACTIVE): 1, str(PHYSICIAN): 3},
    ] * 2


def test_they_stay_on_call_in_the_months_before() -> None:
    roster = _service().get_monthly(UNIT, "2026-11")
    assert len(roster.shifts[0].station_assignments) == 4
