import json
from datetime import date

import pytest

from app.services.ai_constraint_service import AiConstraintService
from app.services.llm.errors import LlmError, llm_refused
from app.services.llm.prompts.constraint_parsing import LlmConstraintItem, LlmConstraintParseOutput

from tests.ai_fakes import BLOCKING_TYPE_ID, DANA, NOA, PREFERENCE_TYPE_ID, YOSSI, FakeLlm, build_reader

MONTH = "2026-12"


def _service(output: LlmConstraintParseOutput) -> tuple[AiConstraintService, FakeLlm, object]:
    reader, constraint_service, _ = build_reader()
    llm = FakeLlm(parse_output=output)
    return AiConstraintService(llm, constraint_service), llm, reader  # type: ignore[arg-type]


def test_valid_draft_is_merged_by_type_and_date() -> None:
    output = LlmConstraintParseOutput(
        items=[
            LlmConstraintItem(constraint_type_id=BLOCKING_TYPE_ID, dates=["2026-12-03", "2026-12-04"], resident_aliases=["R1"]),
            LlmConstraintItem(constraint_type_id=BLOCKING_TYPE_ID, dates=["2026-12-04"], resident_aliases=["R2", "R1"]),
            LlmConstraintItem(constraint_type_id=PREFERENCE_TYPE_ID, dates=["2026-12-24"], resident_aliases=["R3"]),
        ],
        unresolved=[],
    )
    service, _, reader = _service(output)
    result = service.parse(reader, MONTH, "Dana away 3-4, Yossi too on the 4th, נועה wants Christmas Eve")  # type: ignore[arg-type]
    by_key = {(e.type_id, e.date): e.staff_member_ids for e in result.entries}
    assert by_key == {
        (BLOCKING_TYPE_ID, date(2026, 12, 3)): [DANA],
        (BLOCKING_TYPE_ID, date(2026, 12, 4)): [DANA, YOSSI],
        (PREFERENCE_TYPE_ID, date(2026, 12, 24)): [NOA],
    }


def test_unknown_types_aliases_and_out_of_month_dates_are_dropped() -> None:
    output = LlmConstraintParseOutput(
        items=[
            LlmConstraintItem(constraint_type_id=999, dates=["2026-12-05"], resident_aliases=["R1"]),
            LlmConstraintItem(constraint_type_id=BLOCKING_TYPE_ID, dates=["2027-01-02", "not-a-date", "2026-12-09"],
                              resident_aliases=["R7", "R2"]),
        ],
        unresolved=["R1 asked about R9"],
    )
    service, _, reader = _service(output)
    result = service.parse(reader, MONTH, "anything")  # type: ignore[arg-type]
    assert [(e.type_id, e.date, e.staff_member_ids) for e in result.entries] == [
        (BLOCKING_TYPE_ID, date(2026, 12, 9), [YOSSI]),
    ]
    assert result.unresolved == ["Dana Cohen asked about R9"]


def test_names_never_reach_the_model() -> None:
    service, llm, reader = _service(LlmConstraintParseOutput(items=[], unresolved=[]))
    service.parse(reader, MONTH, "Dana Cohen and נועה ברק are on vacation")  # type: ignore[arg-type]
    sent = json.dumps(llm.requests[0]["messages"], ensure_ascii=False)
    assert "Dana" not in sent and "נועה" not in sent and str(DANA) not in sent
    assert "R1 and R3 are on vacation" in sent


def test_invalid_month_and_llm_errors_propagate() -> None:
    service, _, reader = _service(LlmConstraintParseOutput(items=[], unresolved=[]))
    with pytest.raises(ValueError):
        service.parse(reader, "2026-13", "x")  # type: ignore[arg-type]
    service.llm = FakeLlm(error=llm_refused())  # type: ignore[assignment]
    with pytest.raises(LlmError) as error:
        service.parse(reader, MONTH, "x")  # type: ignore[arg-type]
    assert error.value.code == "llm_refused"
