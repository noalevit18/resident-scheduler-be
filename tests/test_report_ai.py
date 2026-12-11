import json
from datetime import date
from types import SimpleNamespace

import pytest

from app.schemas.report_schemas import RelativePeriod, ReportChartType, ReportDimension, ReportLanguage, ReportMetric
from app.services.llm.errors import LlmError, llm_unavailable
from app.services.llm.prompts.report import LlmReportDateRange, LlmReportSpec, LlmReportSummary
from app.services.reports.report_ai_service import ReportAiService
from app.services.reports.report_data import Assignment, ReportDataset

from tests.ai_fakes import DANA, ER_STATION_ID, NOA, YOSSI, FakeLlm, build_reader, tool_use


class FakeLoader:
    def __init__(self) -> None:
        self.ranges: list[tuple[date, date]] = []

    def load(self, start: date, end: date) -> ReportDataset:
        self.ranges.append((start, end))
        return ReportDataset(
            start=start, end=end,
            staff_names={DANA: "Dana Cohen", YOSSI: "Yossi Levi", NOA: "נועה ברק"},
            station_names={ER_STATION_ID: "ER"},
            assignments=[Assignment(date(2026, 10, 2), DANA, ER_STATION_ID)],
        )


def _llm_spec(**overrides) -> LlmReportSpec:
    values = dict(
        title="Weekend shifts of R1", metrics=[ReportMetric.weekend_shifts], dimensions=[ReportDimension.resident],
        date_range=LlmReportDateRange(relative=RelativePeriod.previous_month), resident_aliases=["R1", "R9"],
        station_ids=[ER_STATION_ID, 999], sort_by="nonsense", sort_direction="desc", limit=None, chart=ReportChartType.bar,
    )
    values.update(overrides)
    return LlmReportSpec(**values)


def _turns(spec: LlmReportSpec) -> list[SimpleNamespace]:
    first = SimpleNamespace(content=[tool_use("get_staff", {"month": "2026-10"})], stop_reason="tool_use", parsed_output=None)
    final = SimpleNamespace(content=[], stop_reason="end_turn", parsed_output=spec)
    return [first, final]


def test_generate_runs_tools_then_computes_and_summarizes() -> None:
    reader, _, _ = build_reader()
    llm = FakeLlm(structured_turns=_turns(_llm_spec()), parse_output=LlmReportSummary(summary="R1 has the most weekends."))
    loader = FakeLoader()

    response = ReportAiService(llm).generate(  # type: ignore[arg-type]
        reader, loader, "Weekend shifts of Dana Cohen last month", ReportLanguage.en, date(2026, 11, 24),  # type: ignore[arg-type]
    )

    # Tool call ran through the scheduling tools and came back pseudonymized.
    tool_result = llm.requests[1]["messages"][-1]["content"][0]
    assert tool_result["is_error"] is False and '"resident": "R1"' in tool_result["content"]
    # The request text never carried the name.
    assert "Dana" not in json.dumps(llm.requests[0]["messages"], default=str)

    spec = response.spec
    assert spec.title == "Weekend shifts of Dana Cohen"
    assert spec.staff_member_ids == [DANA]          # unknown alias R9 dropped
    assert spec.station_ids == [ER_STATION_ID]       # unknown station dropped
    assert spec.sort_by is None                      # invalid sort key dropped
    assert spec.date_range.relative == RelativePeriod.previous_month
    assert loader.ranges[0] == (date(2026, 10, 1), date(2026, 10, 31))

    assert response.result.rows == [{"resident": "Dana Cohen", "weekend_shifts": 1}]  # Oct 2 2026 is a Friday
    assert response.result.summary == "Dana Cohen has the most weekends."
    summary_request = llm.requests[-1]["messages"][0]["content"]
    assert "Dana" not in summary_request and '{"resident": "R1", "weekend_shifts": 1}' in summary_request


def test_summary_failure_still_returns_the_report() -> None:
    reader, _, _ = build_reader()

    class SummaryFails(FakeLlm):
        def parse(self, **kwargs):
            raise llm_unavailable()

    llm = SummaryFails(structured_turns=_turns(_llm_spec(resident_aliases=[], station_ids=[])))
    response = ReportAiService(llm).generate(reader, FakeLoader(), "x", ReportLanguage.he, date(2026, 11, 24))  # type: ignore[arg-type]
    assert response.result.summary is None
    assert len(response.result.rows) == 3  # every resident, zeros included


def test_invalid_spec_from_the_model_is_rejected() -> None:
    reader, _, _ = build_reader()
    bad = _llm_spec(date_range=LlmReportDateRange(), metrics=[])
    llm = FakeLlm(structured_turns=[SimpleNamespace(content=[], stop_reason="end_turn", parsed_output=bad)])
    with pytest.raises(LlmError) as error:
        ReportAiService(llm).generate(reader, FakeLoader(), "x", ReportLanguage.en, date(2026, 11, 24))  # type: ignore[arg-type]
    assert error.value.code == "llm_invalid_output"
