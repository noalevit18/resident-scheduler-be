import os

for _key, _value in {"POSTGRES_USER": "test", "POSTGRES_PASSWORD": "test", "POSTGRES_HOST": "localhost",
                     "POSTGRES_PORT": "5432", "POSTGRES_DB_NAME": "test"}.items():
    os.environ.setdefault(_key, _value)

from datetime import date, datetime, timezone  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from typing import Any, Optional  # noqa: E402
from uuid import UUID  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import dependencies  # noqa: E402
from app.context import bind_current_user  # noqa: E402
from app.main import app  # noqa: E402
from app.schemas.report_schemas import RelativePeriod, ReportDateRange, ReportMetric, ReportDimension, ReportSpec, SavedReportWrite  # noqa: E402
from app.services.reports.report_data import Assignment, ReportDataset  # noqa: E402
from app.services.reports.saved_report_service import SavedReportNotFoundError, SavedReportService  # noqa: E402

from tests.ai_fakes import DANA, ER_STATION_ID, UNIT_ID  # noqa: E402
from tests.test_ai_router import FakeAuthz, FakeUnitService  # noqa: E402

SPEC = ReportSpec(
    title="Shifts last month", metrics=[ReportMetric.shifts], dimensions=[ReportDimension.resident],
    date_range=ReportDateRange(relative=RelativePeriod.previous_month),
)


class FakeSavedReportRepository:
    def __init__(self) -> None:
        self.rows: dict[int, SimpleNamespace] = {}

    def get_all(self, unit_id: UUID) -> list[SimpleNamespace]:
        return [r for r in self.rows.values() if r.unit_id == unit_id]

    def get_by_id(self, report_id: int, unit_id: UUID) -> Optional[SimpleNamespace]:
        row = self.rows.get(report_id)
        return row if row and row.unit_id == unit_id else None

    def create(self, unit_id: UUID, name: str, spec: dict[str, Any], created_by: Optional[UUID]) -> SimpleNamespace:
        now = datetime.now(timezone.utc)
        row = SimpleNamespace(id=len(self.rows) + 1, unit_id=unit_id, name=name, spec=spec, created_by=created_by,
                              created_at=now, updated_at=now)
        self.rows[row.id] = row
        return row

    def update(self, obj: SimpleNamespace, name: str, spec: dict[str, Any]) -> SimpleNamespace:
        obj.name, obj.spec = name, spec
        return obj

    def delete(self, obj: SimpleNamespace) -> None:
        del self.rows[obj.id]


def test_saved_report_crud_stores_json_specs_scoped_to_the_unit() -> None:
    service = SavedReportService(FakeSavedReportRepository())  # type: ignore[arg-type]
    created = service.create(UNIT_ID, SavedReportWrite(name="Monthly", spec=SPEC), UUID(int=7))
    assert created.spec == SPEC
    assert isinstance(service.repository.rows[created.id].spec["date_range"]["relative"], str)  # JSON-ready
    with pytest.raises(SavedReportNotFoundError):
        service.get(created.id, UUID(int=99))  # another unit
    service.update(created.id, UNIT_ID, SavedReportWrite(name="Renamed", spec=SPEC))
    assert [r.name for r in service.get_all(UNIT_ID)] == ["Renamed"]
    service.delete(created.id, UNIT_ID)
    assert service.get_all(UNIT_ID) == []


class FakeLoader:
    def load(self, start: date, end: date) -> ReportDataset:
        return ReportDataset(start=start, end=end, staff_names={DANA: "Dana"}, station_names={ER_STATION_ID: "ER"},
                             assignments=[Assignment(start, DANA, ER_STATION_ID)])


@pytest.fixture
def client():
    repo = FakeSavedReportRepository()
    app.dependency_overrides = {
        bind_current_user: lambda: {"email": "admin@example.com"},
        dependencies.get_authorization_service: FakeAuthz,
        dependencies.get_unit_service: FakeUnitService,
        dependencies.get_saved_report_service: lambda: SavedReportService(repo),  # type: ignore[arg-type]
        dependencies.get_report_data_loader_factory: lambda: (lambda scope: FakeLoader()),
    }
    yield TestClient(app)
    app.dependency_overrides = {}


def test_rerunning_a_saved_report_needs_no_llm(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # Any LLM use would fail: the API key is missing and get_llm_client isn't overridden.
    monkeypatch.setattr(dependencies, "get_llm_settings", lambda: SimpleNamespace(anthropic_api_key=None))
    created = client.post(f"/api/ai/reports/saved?unit_id={UNIT_ID}", json={"name": "Monthly", "spec": SPEC.model_dump(mode="json")})
    assert created.status_code == 201
    report_id = created.json()["id"]

    run = client.post(f"/api/ai/reports/saved/{report_id}/run?unit_id={UNIT_ID}&language=en")
    assert run.status_code == 200
    assert run.json()["rows"] == [{"resident": "Dana", "shifts": 1}]

    assert client.post(f"/api/ai/reports/saved/999/run?unit_id={UNIT_ID}").json()["error"] == "saved_report_not_found"
    assert client.delete(f"/api/ai/reports/saved/{report_id}?unit_id={UNIT_ID}").status_code == 204


def test_export_returns_a_file_and_rejects_oversized_ranges(client: TestClient) -> None:
    body = {"spec": SPEC.model_dump(mode="json"), "language": "he"}
    response = client.post(f"/api/ai/reports/export?unit_id={UNIT_ID}&format=xlsx", json=body)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert "filename*=UTF-8''" in response.headers["content-disposition"]

    too_long = SPEC.model_copy(update={"date_range": ReportDateRange(date_from=date(2020, 1, 1), date_to=date(2026, 1, 1))})
    response = client.post(f"/api/ai/reports/run?unit_id={UNIT_ID}", json={"spec": too_long.model_dump(mode="json")})
    assert response.status_code == 400 and response.json()["error"] == "invalid_report"


def test_reports_are_admin_scoped(client: TestClient) -> None:
    other_unit = UUID("00000000-0000-0000-0000-0000000000a2")
    assert client.get(f"/api/ai/reports/saved?unit_id={other_unit}").status_code == 403
