from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.context import bind_current_user
from app.dependencies import get_authorization_service, get_staff_service
from app.repositories.staff_repository import rotation_ids_in_effect, staff_on_call_in_stations
from app.routers import staff_router
from app.schemas.schemas import ScheduleAssignmentEntry, ScheduleDayEntry, ScheduleStationEntry, UnitMode
from app.services.metadata_service import MetadataService
from app.services.schedule_service import ScheduleService, ScheduleValidationError
from app.services.staff_service import StaffService

ICU = uuid4()
MONTH = "2099-01"
OWN, ROTATING, ON_CALL, STRANGER = uuid4(), uuid4(), uuid4(), uuid4()
NURTURING_RESIDENT = uuid4()
PHYSICIAN, ARCHIVED_PHYSICIAN, OTHER_UNIT_PHYSICIAN, ATTACHED_PHYSICIAN = uuid4(), uuid4(), uuid4(), uuid4()


# --- GET /staff?month ---

class FakeAuthz:
    def get_logged_in_user_or_raise(self, current_user: dict) -> SimpleNamespace:
        return SimpleNamespace(id=uuid4())

    def authorize_division_view(self, user: SimpleNamespace, unit_id: UUID) -> None:
        pass


class RecordingStaffService:
    def __init__(self) -> None:
        self.calls: list[tuple[UUID, Optional[str]]] = []

    def get_all_members(self, unit_id: UUID, month: Optional[str] = None) -> list[Any]:
        self.calls.append((unit_id, month))
        return []


def _client(staff: RecordingStaffService) -> TestClient:
    app = FastAPI()
    app.include_router(staff_router.router)
    app.dependency_overrides[bind_current_user] = lambda: {}
    app.dependency_overrides[get_authorization_service] = FakeAuthz
    app.dependency_overrides[get_staff_service] = lambda: staff
    return TestClient(app)


def test_staff_list_passes_month_to_service() -> None:
    staff = RecordingStaffService()
    client = _client(staff)
    assert client.get("/staff", params={"unit_id": str(ICU), "month": MONTH}).status_code == 200
    assert client.get("/staff", params={"unit_id": str(ICU)}).status_code == 200
    assert staff.calls == [(ICU, MONTH), (ICU, None)]


@pytest.mark.parametrize("month", ["2099-13", "2099-1", "January"])
def test_staff_list_rejects_malformed_month(month: str) -> None:
    staff = RecordingStaffService()
    assert _client(staff).get("/staff", params={"unit_id": str(ICU), "month": month}).status_code == 422
    assert staff.calls == []


# --- StaffService ---

class FakeStaffRepository:
    """ICU's own member is OWN; in MONTH, ROTATING rotates into it, and ON_CALL
    and ROTATING are on call in an on-call station attached to it."""

    def get_all(self, unit_id: UUID) -> list[Any]:
        return [SimpleNamespace(id=OWN)]

    def get_rotational_residents(self, unit_id: UUID, month: str) -> list[Any]:
        return [SimpleNamespace(id=ROTATING)] if month == MONTH else []

    def get_existing_ids(self, ids: list[UUID], unit_id: UUID) -> set[UUID]:
        return set(ids) & {OWN}

    def get_rotational_resident_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        return set(ids) & {ROTATING} if month == MONTH else set()

    def get_attached_on_call_residents(self, unit_id: UUID, month: str) -> list[Any]:
        return [SimpleNamespace(id=ROTATING), SimpleNamespace(id=ON_CALL)] if month == MONTH else []

    def get_pulled_member_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        return set()

    def get_attached_on_call_resident_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        return set(ids) & {ROTATING, ON_CALL} if month == MONTH else set()

    def get_nurturing_unit_resident_ids(self, ids: list[UUID], unit_id: UUID, month: str) -> set[UUID]:
        return set(ids) & {NURTURING_RESIDENT}


def _staff_service() -> StaffService:
    return StaffService(FakeStaffRepository(), SimpleNamespace(), SimpleNamespace())  # type: ignore[arg-type]


def test_rotational_residents_join_the_staff_list_only_with_a_month() -> None:
    service = _staff_service()
    assert [m.id for m in service.get_all_members(ICU)] == [OWN]
    assert [m.id for m in service.get_all_members(ICU, MONTH)] == [OWN, ROTATING, ON_CALL]
    assert [m.id for m in service.get_all_members(ICU, "2099-02")] == [OWN]


def test_unit_member_ids_count_rotational_residents_only_with_a_month() -> None:
    service = _staff_service()
    ids = [OWN, ROTATING, ON_CALL, STRANGER]
    assert service.get_unit_member_ids(ids, ICU) == {OWN}
    assert service.get_unit_member_ids(ids, ICU, MONTH) == {OWN, ROTATING}


def test_schedule_member_ids_add_the_attached_on_call_residents_of_the_month() -> None:
    service = _staff_service()
    ids = [OWN, ROTATING, ON_CALL, STRANGER]
    assert service.get_schedule_member_ids(ids, ICU, MONTH) == {OWN, ROTATING, ON_CALL}
    assert service.get_schedule_member_ids(ids, ICU, "2099-02") == {OWN}


def test_schedule_member_ids_add_the_nurturing_units_residents_placed_by_hand() -> None:
    """A resident of a nurturing unit who neither rotates in nor is on call here can still be placed by an admin."""
    service = _staff_service()
    assert service.get_schedule_member_ids([NURTURING_RESIDENT, STRANGER], ICU, MONTH) == {NURTURING_RESIDENT}


def test_staff_on_call_in_stations_reads_the_rows_station_maps() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    rows = [{str(a): 7, str(b): 8}, None, {str(c): 7, str(a): 9}]
    assert staff_on_call_in_stations(rows, {7}) == {a, c}
    assert staff_on_call_in_stations(rows, set()) == set()


# --- rotation_ids_in_effect ---

def test_rotation_carries_forward_until_a_later_month_changes_it() -> None:
    month_rotation = {"2099-01": [7], "2099-04": [], "2099-06": [7, 8]}
    assert rotation_ids_in_effect(month_rotation, "2098-12") == []
    assert rotation_ids_in_effect(month_rotation, "2099-01") == [7]
    assert rotation_ids_in_effect(month_rotation, "2099-03") == [7]
    assert rotation_ids_in_effect(month_rotation, "2099-04") == []
    assert rotation_ids_in_effect(month_rotation, "2099-05") == []
    assert rotation_ids_in_effect(month_rotation, "2100-02") == [7, 8]


def test_no_rotation_set_means_none_in_effect() -> None:
    assert rotation_ids_in_effect(None, MONTH) == []
    assert rotation_ids_in_effect({}, MONTH) == []


# --- ScheduleAssignmentEntry ---

def test_assignment_is_a_staff_member_or_an_external_physician() -> None:
    assert ScheduleAssignmentEntry.model_validate({"staffMemberId": str(OWN)}).external_physician_id is None
    assert ScheduleAssignmentEntry.model_validate({"externalPhysicianId": str(PHYSICIAN)}).staff_member_id is None
    with pytest.raises(ValidationError):
        ScheduleAssignmentEntry.model_validate({"staffMemberId": str(OWN), "externalPhysicianId": str(PHYSICIAN)})
    with pytest.raises(ValidationError):
        ScheduleAssignmentEntry.model_validate({"isStandBy": True})


# --- ScheduleService._validate_staff ---

def _physician(activation: date, archived_at: Optional[datetime] = None) -> SimpleNamespace:
    return SimpleNamespace(activation_date=activation, archived_at=archived_at)


ICU_PHYSICIANS = {
    PHYSICIAN: _physician(date(2098, 6, 1)),
    ARCHIVED_PHYSICIAN: _physician(date(2098, 6, 1), datetime(2098, 12, 15, tzinfo=timezone.utc)),
}


def _schedule_service() -> ScheduleService:
    staff = SimpleNamespace(
        get_schedule_member_ids=lambda ids, unit_id, month: (
            set(ids) & ({OWN, ROTATING, ON_CALL} if month == MONTH else {OWN})
        ),
        get_attached_on_call_external_physicians=lambda unit_id, month: (
            [SimpleNamespace(id=ATTACHED_PHYSICIAN)] if month == MONTH else []
        ),
    )
    external = SimpleNamespace(
        get_by_ids=lambda ids, unit_id: {i: ICU_PHYSICIANS[i] for i in ids if i in ICU_PHYSICIANS},
    )
    return ScheduleService(None, None, staff, None, None, None, None, external)  # type: ignore[arg-type]


def _days(*assignments: dict) -> list[ScheduleDayEntry]:
    station = ScheduleStationEntry(
        station_id=1, assignments=[ScheduleAssignmentEntry.model_validate(a) for a in assignments],
    )
    return [ScheduleDayEntry(date=date(2099, 1, 5), stations=[station])]


def test_nurtured_schedule_accepts_rotational_and_on_call_residents_and_active_physicians() -> None:
    _schedule_service()._validate_staff(
        _days(
            {"staff_member_id": OWN}, {"staff_member_id": ROTATING}, {"staff_member_id": ON_CALL},
            {"external_physician_id": PHYSICIAN},
        ),
        ICU, MONTH,
    )


@pytest.mark.parametrize("assignment, code", [
    ({"staff_member_id": STRANGER}, "schedule_staff_member_not_found"),
    ({"external_physician_id": OTHER_UNIT_PHYSICIAN}, "schedule_external_physician_not_found"),
    ({"external_physician_id": ARCHIVED_PHYSICIAN}, "schedule_external_physician_not_found"),
])
def test_schedule_rejects_assignees_not_of_the_unit_this_month(assignment: dict, code: str) -> None:
    with pytest.raises(ScheduleValidationError) as error:
        _schedule_service()._validate_staff(_days(assignment), ICU, MONTH)
    assert error.value.code == code


def test_rotational_resident_is_rejected_in_another_month() -> None:
    with pytest.raises(ScheduleValidationError) as error:
        _schedule_service()._validate_staff(_days({"staff_member_id": ROTATING}), ICU, "2099-02")
    assert error.value.code == "schedule_staff_member_not_found"


def test_nurtured_schedule_accepts_another_units_physician_on_call_in_an_attached_station() -> None:
    _schedule_service()._validate_staff(_days({"external_physician_id": ATTACHED_PHYSICIAN}), ICU, MONTH)
    with pytest.raises(ScheduleValidationError) as error:
        _schedule_service()._validate_staff(_days({"external_physician_id": ATTACHED_PHYSICIAN}), ICU, "2099-02")
    assert error.value.code == "schedule_external_physician_not_found"


def test_physician_twice_on_one_station_is_rejected() -> None:
    with pytest.raises(ScheduleValidationError) as error:
        _schedule_service()._validate_staff(
            _days({"external_physician_id": PHYSICIAN}, {"external_physician_id": PHYSICIAN}), ICU, MONTH,
        )
    assert error.value.code == "schedule_duplicate_assignment"


# --- metadata ---

def test_metadata_exposes_nurtured_fields() -> None:
    unit = SimpleNamespace(
        id=ICU, name="ICU", active=True, mode=UnitMode.residents, on_call_color=None,
        is_nurtured=True, min_rotational_residents=2,
    )
    service = MetadataService(SimpleNamespace(get_units=lambda division_id: [unit]))  # type: ignore[arg-type]
    meta = service.get_division_metadata(uuid4(), set())["units"][str(ICU)]
    assert meta["is_nurtured"] is True
    assert meta["min_rotational_residents"] == 2


def test_metadata_of_a_division_without_units() -> None:
    service = MetadataService(SimpleNamespace(get_units=lambda division_id: []))  # type: ignore[arg-type]
    assert service.get_division_metadata(uuid4(), set()) == {"units": {}}
