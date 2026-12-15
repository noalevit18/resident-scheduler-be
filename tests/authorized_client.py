"""An app with real authorization over fake users, units and divisions, for the HTTP tests of access rules."""
from types import SimpleNamespace
from typing import Any, Callable, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.context import bind_current_user
from app.dependencies import get_authorization_service
from app.schemas.schemas import UserResponse, UserRole
from app.services.authorization_service import AuthorizationError, AuthorizationService

ACCOUNT, OTHER_ACCOUNT = uuid4(), uuid4()
DIVISION, SIBLING_DIVISION, FOREIGN_DIVISION = uuid4(), uuid4(), uuid4()
DIVISION_ACCOUNTS = {DIVISION: ACCOUNT, SIBLING_DIVISION: ACCOUNT, FOREIGN_DIVISION: OTHER_ACCOUNT}


def make_user(role: UserRole, unit_id: Optional[UUID] = None, division_id: UUID = DIVISION) -> UserResponse:
    return UserResponse(
        id=uuid4(), name="Someone", email="someone@example.com", role=role, unit_id=unit_id, division_id=division_id,
    )


def make_authz(user: UserResponse, units: Any) -> AuthorizationService:
    return AuthorizationService(
        SimpleNamespace(get_logged_in_user=lambda current_user: user),  # type: ignore[arg-type]
        units,
        SimpleNamespace(  # type: ignore[arg-type]
            get_division_details=lambda division_id: (
                {"account_id": DIVISION_ACCOUNTS[division_id]} if division_id in DIVISION_ACCOUNTS else None
            ),
        ),
    )


def _provide(value: Any) -> Callable[[], Any]:
    """Not a lambda with a default argument: FastAPI would hand out copies of it."""
    return lambda: value


def make_client(router: APIRouter, overrides: dict[Any, Any], authz: Optional[AuthorizationService] = None) -> TestClient:
    """Without `authz` the caller isn't logged in: the real token check runs."""
    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(AuthorizationError)
    def _forbidden(request: Request, exc: AuthorizationError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": "forbidden", "message": exc.message})

    if authz is not None:
        overrides = {**overrides, bind_current_user: {}}
    for dependency, value in {**overrides, get_authorization_service: authz}.items():
        app.dependency_overrides[dependency] = _provide(value)
    return TestClient(app)
