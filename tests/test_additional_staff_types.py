from datetime import date
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.context import bind_current_user
from app.dependencies import get_additional_staff_type_service, get_authorization_service
from app.models.models import AdditionalStaffType, StaffMember, StaffType, StationAssigneeType
from app.routers import staff_settings_router
from app.services.additional_staff_type_service import AdditionalStaffTypeService
from app.services.staff_service import StaffTypeError
from app.services.station_service import StationService, StationValidationError, VERSIONED_STATION_FIELDS
from tests.test_staff_and_station_types import FakeAuthz, NURSE, NURSES_ONLY, UNIT, member, staff_service

DELETED = 8


# --- The unit's types ---

class FakeTypeRepository:
    def __init__(self, in_use: bool = False) -> None:
        self.types: list[AdditionalStaffType] = []
        self.in_use = in_use

    def get_all(self, unit_id: UUID) -> list[AdditionalStaffType]:
        return [t for t in self.types if t.unit_id == unit_id]

    def get_active(self, type_id: int, unit_id: UUID) -> Optional[AdditionalStaffType]:
        return next((t for t in self.get_all(unit_id) if t.id == type_id and not t.is_deleted), None)

    def find_active_by_name(self, name: str, unit_id: UUID) -> Optional[AdditionalStaffType]:
        return next((t for t in self.get_all(unit_id) if t.name.lower() == name.lower() and not t.is_deleted), None)

    def is_in_use(self, type_id: int, unit_id: UUID, today: date) -> bool:
        return self.in_use

    def create(self, unit_id: UUID, name: str) -> AdditionalStaffType:
        self.types.append(AdditionalStaffType(id=len(self.types) + 1, unit_id=unit_id, name=name, is_deleted=False))
        return self.types[-1]

    def rename(self, staff_type: AdditionalStaffType, name: str) -> AdditionalStaffType:
        staff_type.name = name
        return staff_type

    def soft_delete(self, staff_type: AdditionalStaffType) -> None:
        staff_type.is_deleted = True


class ViewingAuthz(FakeAuthz):
    def authorize_division_view(self, user: SimpleNamespace, unit_id: UUID) -> None:
        pass


def types_client(in_use: bool = False) -> TestClient:
    service = AdditionalStaffTypeService(FakeTypeRepository(in_use))  # type: ignore[arg-type]
    app = FastAPI()
    app.include_router(staff_settings_router.router)
    app.dependency_overrides[bind_current_user] = lambda: {}
    app.dependency_overrides[get_authorization_service] = ViewingAuthz
    app.dependency_overrides[get_additional_staff_type_service] = lambda: service
    return TestClient(app)


URL = "/staff/settings/additionalTypes"


def add(client: TestClient, name: str, unit_id: UUID = UNIT) -> Any:
    return client.post(URL, json={"unitId": str(unit_id), "name": name})


def test_each_unit_has_its_own_types() -> None:
    client = types_client()
    assert add(client, "  Nurse ").json()["name"] == "Nurse"
    assert add(client, "Nurse", uuid4()).status_code == 200
    assert [t["name"] for t in client.get(URL, params={"unit_id": str(UNIT)}).json()] == ["Nurse"]


def test_names_are_unique_in_a_unit_and_not_empty() -> None:
    client = types_client()
    add(client, "Nurse")
    other = add(client, "Clerk").json()["id"]
    assert (add(client, "nurse").status_code, add(client, "nurse").json()["error"]) == (409, "additional_staff_type_name_taken")
    params = {"unit_id": str(UNIT)}
    assert client.patch(f"{URL}/{other}", params=params, json={"name": "NURSE"}).status_code == 409
    assert client.patch(f"{URL}/{other}", params=params, json={"name": "clerk"}).json()["name"] == "clerk"
    assert add(client, "  ").status_code == 422


def test_a_deleted_type_stays_listed_and_frees_its_name() -> None:
    client = types_client()
    params = {"unit_id": str(UNIT)}
    created = add(client, "Nurse").json()["id"]
    assert client.delete(f"{URL}/{created}", params=params).status_code == 204
    assert [t["is_deleted"] for t in client.get(URL, params=params).json()] == [True]
    assert client.delete(f"{URL}/{created}", params=params).status_code == 404
    assert add(client, "Nurse").status_code == 200


def test_a_type_in_use_cant_be_deleted_and_another_units_isnt_found() -> None:
    client = types_client(in_use=True)
    created = add(client, "Nurse").json()["id"]
    refused = client.delete(f"{URL}/{created}", params={"unit_id": str(UNIT)})
    assert (refused.status_code, refused.json()["error"]) == (409, "additional_staff_type_in_use")
    assert client.delete(f"{URL}/{created}", params={"unit_id": str(uuid4())}).status_code == 404


# --- Staff ---

def test_additional_staff_can_have_one_of_the_units_types() -> None:
    nurse = member(StaffType.ADDITIONAL)
    service = staff_service(nurse)
    assert service.update_member(nurse.id, UNIT, {"additional_staff_type_id": NURSE}).additional_staff_type_id == NURSE
    # Another built-in type drops it.
    assert service.update_member(nurse.id, UNIT, {"staff_type": StaffType.INTERN}).additional_staff_type_id is None


@pytest.mark.parametrize("current, update", [
    (member(), {"additional_staff_type_id": NURSE}),
    (member(StaffType.INTERN), {"additional_staff_type_id": NURSE}),
    (member(StaffType.ADDITIONAL), {"staff_type": StaffType.INTERN, "additional_staff_type_id": NURSE}),
    (member(StaffType.ADDITIONAL), {"additional_staff_type_id": DELETED}),
])
def test_other_staff_and_unknown_types_are_refused(current: StaffMember, update: dict) -> None:
    with pytest.raises(StaffTypeError):
        staff_service(current).update_member(current.id, UNIT, update)


def test_a_deleted_type_may_stay_on_whoever_has_it() -> None:
    former = member(StaffType.ADDITIONAL, additional_staff_type_id=DELETED)
    update = {"staff_type": StaffType.ADDITIONAL, "additional_staff_type_id": DELETED, "name": "Noam"}
    assert staff_service(former).update_member(former.id, UNIT, update).name == "Noam"


def test_moving_a_resident_to_one_of_the_units_types() -> None:
    resident = member()
    moved = staff_service(resident).move_member(resident.id, UNIT, StaffType.ADDITIONAL, "2026-12", NURSE)
    assert (moved.staff_type, moved.additional_staff_type_id) == (StaffType.ADDITIONAL, NURSE)


# --- Stations ---

@pytest.mark.parametrize("assignee_type, type_id, current, code", [
    (StationAssigneeType.ADDITIONAL, NURSE, None, None),
    (StationAssigneeType.ADDITIONAL, None, None, None),
    (StationAssigneeType.ADDITIONAL, DELETED, DELETED, None),
    (StationAssigneeType.ADDITIONAL, DELETED, None, "additional_staff_type_not_found"),
    (StationAssigneeType.RESIDENT, NURSE, None, "additional_staff_type_not_allowed"),
])
def test_stations_of_the_units_types(
    assignee_type: StationAssigneeType, type_id: Optional[int], current: Optional[int], code: Optional[str],
) -> None:
    assert "additional_staff_type_id" in VERSIONED_STATION_FIELDS
    service = StationService(None, None, None, NURSES_ONLY)  # type: ignore[arg-type]
    config = {"assignee_type": assignee_type, "additional_staff_type_id": type_id}
    if code is None:
        service._validate_additional_staff_type(UNIT, config, current)
        return
    with pytest.raises(StationValidationError) as error:
        service._validate_additional_staff_type(UNIT, config, current)
    assert error.value.code == code
