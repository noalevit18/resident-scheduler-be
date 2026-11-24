import os

for _key, _value in {"POSTGRES_USER": "test", "POSTGRES_PASSWORD": "test", "POSTGRES_HOST": "localhost",
                     "POSTGRES_PORT": "5432", "POSTGRES_DB_NAME": "test"}.items():
    os.environ.setdefault(_key, _value)

from types import SimpleNamespace  # noqa: E402
from uuid import UUID  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import dependencies  # noqa: E402
from app.context import bind_current_user  # noqa: E402
from app.main import app  # noqa: E402
from app.services.authorization_service import AuthorizationError  # noqa: E402
from app.services.llm.config import LlmSettings  # noqa: E402
from app.services.llm.errors import llm_refused  # noqa: E402

from tests.ai_fakes import ACCOUNT_ID, DIVISION_ID, UNIT_ID  # noqa: E402

OTHER_UNIT = UUID("00000000-0000-0000-0000-0000000000a2")


class FakeAuthz:
    def get_logged_in_user_or_raise(self, current_user: dict) -> SimpleNamespace:
        return SimpleNamespace(id=UUID(int=7), role="unit_admin")

    def authorize_unit(self, user: SimpleNamespace, unit_id: UUID) -> None:
        if unit_id != UNIT_ID:
            raise AuthorizationError("You can only access your own unit")

    def require_admin_role(self, user: SimpleNamespace) -> None:
        return None


class FakeUnitService:
    def get_unit_details(self, unit_id: UUID) -> dict:
        return {"division_id": DIVISION_ID, "account_id": ACCOUNT_ID}


class RefusingConstraintService:
    def parse(self, reader: object, month: str, text: str) -> None:
        raise llm_refused()


@pytest.fixture
def client():
    app.dependency_overrides = {
        bind_current_user: lambda: {"email": "admin@example.com"},
        dependencies.get_authorization_service: FakeAuthz,
        dependencies.get_unit_service: FakeUnitService,
        dependencies.get_scheduling_reader_factory: lambda: (lambda scope: scope),
        dependencies.get_ai_constraint_service: RefusingConstraintService,
        dependencies.get_llm_client: lambda: object(),
    }
    yield TestClient(app)
    app.dependency_overrides = {}


def test_other_unit_is_forbidden(client: TestClient) -> None:
    response = client.post(f"/api/ai/constraints/parse?unit_id={OTHER_UNIT}&month=2026-12", json={"text": "x"})
    assert response.status_code == 403
    assert response.json()["error"] == "forbidden"


def test_llm_errors_use_the_unified_error_format(client: TestClient) -> None:
    response = client.post(f"/api/ai/constraints/parse?unit_id={UNIT_ID}&month=2026-12", json={"text": "x"})
    assert response.status_code == 422
    assert response.json() == {"error": "llm_refused", "message": "The AI declined this request"}


def test_bad_month_is_rejected(client: TestClient) -> None:
    response = client.post(f"/api/ai/constraints/parse?unit_id={UNIT_ID}&month=2026-13", json={"text": "x"})
    assert response.status_code == 400


def test_missing_api_key_reports_not_configured(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    app.dependency_overrides.pop(dependencies.get_llm_client)
    monkeypatch.setattr(dependencies, "get_llm_settings", lambda: LlmSettings.model_validate({"ANTHROPIC_API_KEY": None}))
    response = client.post(f"/api/ai/onCall/suggest?unit_id={UNIT_ID}&month=2026-12", json={})
    assert response.status_code == 503
    assert response.json()["error"] == "llm_not_configured"


def test_chat_requires_a_trailing_user_message(client: TestClient) -> None:
    response = client.post(
        f"/api/ai/assistant/chat?unit_id={UNIT_ID}",
        json={"messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]},
    )
    assert response.status_code == 422
