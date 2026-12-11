import logging
from datetime import date
from typing import Optional

from anthropic.types.beta import BetaMessageParam
from pydantic import ValidationError

from app.schemas.report_schemas import (
    ReportDateRange,
    ReportGenerateResponse,
    ReportLanguage,
    ReportResult,
    ReportSpec,
)
from app.services.llm.client import LlmClient
from app.services.llm.errors import LlmError, llm_invalid_output
from app.services.llm.prompts import report as report_prompts
from app.services.llm.prompts.report import LlmReportSpec, LlmReportSummary
from app.services.llm.tools import SchedulingDataReader, SchedulingTools
from app.services.reports.report_data import ReportDataLoader
from app.services.reports.report_engine import ResidentLabeler, resolve_date_range, run_report
from app.context import get_current_user_label

logger = logging.getLogger(__name__)

MAX_SPEC_TURNS = 6


def compute_report(
    spec: ReportSpec, loader: ReportDataLoader, language: ReportLanguage, today: date,
    resident_label: Optional[ResidentLabeler] = None,
) -> ReportResult:
    start, end = resolve_date_range(spec.date_range, today)
    return run_report(spec, loader.load(start, end), language, resident_label)


class ReportAiService:
    """Free-language reports: the LLM picks a `ReportSpec` (looking things up
    through the scheduling tools), the deterministic engine computes the numbers,
    and the LLM writes a short summary of the computed table."""

    def __init__(self, llm: LlmClient):
        self.llm = llm

    def generate(
        self, reader: SchedulingDataReader, loader: ReportDataLoader, text: str, language: ReportLanguage, today: date,
    ) -> ReportGenerateResponse:
        pseudonymizer = reader.pseudonymizer
        request = pseudonymizer.pseudonymize_text(text)
        llm_spec = self._interpret(reader, request, today)
        spec = self._to_spec(llm_spec, reader)
        try:
            result = compute_report(spec, loader, language, today)
            # The same table with aliases, for the summary call.
            aliased = compute_report(spec, loader, language, today, lambda staff_id: pseudonymizer.alias(staff_id) or "unknown")
        except ValueError as e:
            raise llm_invalid_output(str(e)) from e
        result.summary = self._summarize(spec.title, aliased, language, reader)
        logger.info(
            "Generated free-language report '%s': %d rows (unit_id=%s) by %s",
            spec.title, len(result.rows), reader.scope.unit_id, get_current_user_label(),
        )
        return ReportGenerateResponse(spec=spec, result=result)

    def _interpret(self, reader: SchedulingDataReader, request: str, today: date) -> LlmReportSpec:
        tools = SchedulingTools(reader)
        messages: list[BetaMessageParam] = [
            {"role": "user", "content": report_prompts.build_spec_user_content(today.isoformat(), request)},
        ]
        for _ in range(MAX_SPEC_TURNS):
            message = self.llm.structured_turn(
                feature="report_spec",
                system=report_prompts.SPEC_SYSTEM_PROMPT,
                messages=messages,
                tools=SchedulingTools.definitions(),
                output_model=LlmReportSpec,
                effort="low",
            )
            tool_uses = [block for block in message.content if block.type == "tool_use"]
            if message.stop_reason != "tool_use" or not tool_uses:
                if message.parsed_output is None:
                    raise llm_invalid_output()
                return message.parsed_output
            messages.append({"role": "assistant", "content": message.content})
            results = []
            for block in tool_uses:
                content, is_error = tools.execute(block.name, block.input)
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": content, "is_error": is_error})
            messages.append({"role": "user", "content": results})
        raise LlmError("llm_too_many_steps", "The request needed too many lookups", 502)

    @staticmethod
    def _to_spec(llm_spec: LlmReportSpec, reader: SchedulingDataReader) -> ReportSpec:
        staff_ids = [sid for sid in (reader.pseudonymizer.staff_id(a) for a in llm_spec.resident_aliases) if sid is not None]
        known_stations = {station["id"] for station in reader.stations()}
        keys = {m.value for m in llm_spec.metrics} | {d.value for d in llm_spec.dimensions}
        try:
            return ReportSpec(
                title=reader.pseudonymizer.restore_text(llm_spec.title)[:120],
                metrics=llm_spec.metrics[:4],
                dimensions=llm_spec.dimensions[:2],
                date_range=ReportDateRange(
                    relative=llm_spec.date_range.relative,
                    date_from=llm_spec.date_range.date_from if llm_spec.date_range.relative is None else None,
                    date_to=llm_spec.date_range.date_to if llm_spec.date_range.relative is None else None,
                ),
                staff_member_ids=staff_ids,
                station_ids=[sid for sid in llm_spec.station_ids if sid in known_stations],
                sort_by=llm_spec.sort_by if llm_spec.sort_by in keys else None,
                sort_desc=llm_spec.sort_direction == "desc",
                limit=llm_spec.limit if llm_spec.limit and 0 < llm_spec.limit <= 200 else None,
                chart=llm_spec.chart,
            )
        except ValidationError as e:
            logger.error("AI report spec failed validation (unit_id=%s): %s", reader.scope.unit_id, e)
            raise llm_invalid_output() from e

    def _summarize(
        self, title: str, aliased: ReportResult, language: ReportLanguage, reader: SchedulingDataReader,
    ) -> Optional[str]:
        """Best effort: the report is still useful without a summary."""
        table = {"columns": [c.key for c in aliased.columns], "rows": aliased.rows[:100]}
        try:
            output = self.llm.parse(
                feature="report_summary",
                system=report_prompts.SUMMARY_SYSTEM_PROMPT,
                messages=[{
                    "role": "user",
                    "content": report_prompts.build_summary_user_content(
                        language.value, reader.pseudonymizer.pseudonymize_text(title), table,
                    ),
                }],
                output_model=LlmReportSummary,
                effort="low",
                max_tokens=4000,
            )
        except LlmError as e:
            logger.warning("Report summary skipped (unit_id=%s): %s", reader.scope.unit_id, e.code)
            return None
        return reader.pseudonymizer.restore_text(output.summary)
