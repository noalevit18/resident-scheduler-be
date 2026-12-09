from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.context import bind_current_user
from app.dependencies import (
    get_authorization_service,
    get_external_on_call_physician_service,
    get_staff_service,
    get_unit_service,
)
from app.routers import external_on_call_physician_router, staff_router
from app.services.authorization_service import AuthorizationError

DIVISION, OTHER_DIVISION = uuid4(), uuid4()
NICU, WARD = uuid4(), uuid4()


class FakeAuthz:
    def get_logged_in_user_or_raise(self, current_user: dict) -> SimpleNamespace:
        return SimpleNamespace(id=uuid4())

    def authorize_division(self, user: SimpleNamespace, division_id: UUID) -> None:
        if division_id != DIVISION:
            raise AuthorizationError("This division is not yours")


class FakeUnitService:
    def get_active_resident_mode_unit_ids(self, division_id: UUID) -> list[UUID]:
        return [NICU, WARD]


class FakeStaffService:
    def get_all_members(self, unit_id: UUID) -> list[dict]:
        return []


class FakeExternalService:
    def __init__(self) -> None:
        self.include_archived: list[bool] = []

    def get_all(self, unit_id: UUID, include_archived: bool) -> list[dict]:
        self.include_archived.append(include_archived)
        return []


def _client(external: FakeExternalService) -> TestClient:
    app = FastAPI()
    app.include_router(staff_router.router)
    app.include_router(external_on_call_physician_router.router)

    @app.exception_handler(AuthorizationError)
    def _forbidden(request: Request, exc: AuthorizationError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": "forbidden", "message": str(exc)})

    app.dependency_overrides[bind_current_user] = lambda: {}
    app.dependency_overrides[get_authorization_service] = FakeAuthz
    app.dependency_overrides[get_unit_service] = FakeUnitService
    app.dependency_overrides[get_staff_service] = FakeStaffService
    app.dependency_overrides[get_external_on_call_physician_service] = lambda: external
    return TestClient(app)


def test_staff_of_every_resident_unit_by_unit() -> None:
    # Also checks "/staff/residentUnits" isn't taken for "/staff/{member_id}".
    response = _client(FakeExternalService()).get("/staff/residentUnits", params={"division_id": str(DIVISION)})
    assert response.status_code == 200
    assert response.json() == {str(NICU): [], str(WARD): []}


def test_external_physicians_of_every_resident_unit_pass_include_archived() -> None:
    external = FakeExternalService()
    response = _client(external).get(
        "/onCall/externalPhysicians/residentUnits", params={"division_id": str(DIVISION), "include_archived": "true"},
    )
    assert response.json() == {str(NICU): [], str(WARD): []}
    assert external.include_archived == [True, True]


def test_resident_units_are_division_authorized() -> None:
    response = _client(FakeExternalService()).get("/staff/residentUnits", params={"division_id": str(OTHER_DIVISION)})
    assert response.status_code == 403
