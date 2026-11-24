import json
from datetime import date

from app.schemas.schemas import AiViolationCode
from app.services.ai_roster_suggestion_service import AiRosterSuggestionService
from app.services.llm.prompts.roster_suggestion import LlmRosterAssignment, LlmRosterOutput

from tests.ai_fakes import (
    BLOCKING_TYPE_ID, DANA, ER_STATION_ID, ICU_STATION_ID, NOA, YOSSI,
    FakeLlm, build_reader, constraint_row, member,
)

MONTH = "2026-12"


def _assign(day: str, station_id: int, alias: str) -> LlmRosterAssignment:
    return LlmRosterAssignment(date=day, station_id=station_id, resident_alias=alias)


def _service(assignments: list[LlmRosterAssignment]):
    reader, _, on_call_shift_service = build_reader(
        members=[
            member(DANA, "Dana Cohen"),
            # Yossi is certified for the ER only this month.
            member(YOSSI, "Yossi Levi", certifications={MONTH: {str(ER_STATION_ID): 1}}),
            member(NOA, "נועה ברק"),
        ],
        constraint_rows=[constraint_row(BLOCKING_TYPE_ID, date(2026, 12, 2), [DANA])],
        covered_station_ids=[ER_STATION_ID],
    )
    llm = FakeLlm(parse_output=LlmRosterOutput(assignments=assignments, rationale="R1 and R2 share the weekends."))
    return AiRosterSuggestionService(llm, on_call_shift_service), llm, reader  # type: ignore[arg-type]


def test_draft_drops_unusable_assignments_and_flags_soft_issues() -> None:
    service, _, reader = _service([
        _assign("2026-12-01", ER_STATION_ID, "R1"),
        _assign("2026-12-02", ER_STATION_ID, "R1"),    # Dana has a blocking constraint -> dropped
        _assign("2026-12-03", ICU_STATION_ID, "R2"),   # Yossi not certified for ICU, ICU not covered -> kept, flagged
        _assign("2026-12-03", ER_STATION_ID, "R2"),    # second station same day -> dropped
        _assign("2026-12-04", 999, "R3"),              # unknown station -> dropped
        _assign("2026-12-05", ER_STATION_ID, "R9"),    # unknown resident -> dropped
        _assign("2027-01-01", ER_STATION_ID, "R3"),    # outside month -> dropped
    ])
    result = service.suggest(reader, MONTH, None)  # type: ignore[arg-type]

    assert [(e.date, e.station_assignments) for e in result.entries] == [
        (date(2026, 12, 1), {DANA: ER_STATION_ID}),
        (date(2026, 12, 3), {YOSSI: ICU_STATION_ID}),
    ]
    found = {(v.code, v.dropped) for v in result.violations}
    assert found == {
        (AiViolationCode.blocking_constraint, True),
        (AiViolationCode.not_certified, False),
        (AiViolationCode.station_not_covered, False),
        (AiViolationCode.duplicate_assignment, True),
        (AiViolationCode.unknown_station, True),
        (AiViolationCode.unknown_resident, True),
        (AiViolationCode.date_outside_month, True),
    }
    assert result.rationale == "Dana Cohen and Yossi Levi share the weekends."


def test_prompt_is_pseudonymized_and_only_covered_stations_are_offered() -> None:
    service, llm, reader = _service([])
    service.suggest(reader, MONTH, "Give Yossi Levi fewer weekends")  # type: ignore[arg-type]
    request = llm.requests[0]
    sent = json.dumps(request["messages"], ensure_ascii=False)
    assert "Yossi" not in sent and "Dana" not in sent and str(DANA) not in sent
    assert "Give R2 fewer weekends" in sent
    context = json.loads(sent.split("<context>\\n")[1].split("\\n</context>")[0].replace('\\"', '"'))
    assert [s["id"] for s in context["stations"]] == [ER_STATION_ID]
    assert request["effort"] == "high"
