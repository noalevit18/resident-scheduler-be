import json
from datetime import date

from app.schemas.schemas import AiChatMessage
from app.services.ai_assistant_service import AiAssistantService
from app.services.llm.errors import llm_unavailable
from app.services.llm.tools import SchedulingTools

from tests.ai_fakes import DANA, FakeLlm, FakeTurn, build_reader, text_block, tool_use


def _events(stream) -> list[dict]:
    return [json.loads(chunk.removeprefix("data: ").strip()) for chunk in stream]


def test_tool_loop_streams_restored_names() -> None:
    reader, _, _ = build_reader()
    first = FakeTurn(["Checking."], [text_block("Checking."), tool_use("get_staff", {"month": "2026-12"})], "tool_use")
    second = FakeTurn(["R", "1 is on call"], [text_block("R1 is on call")], "end_turn")
    llm = FakeLlm(turns=[first, second])
    history = [AiChatMessage(role="user", content="Is Dana Cohen on call?")]

    events = _events(AiAssistantService(llm).stream_chat(SchedulingTools(reader), history, date(2026, 12, 1)))  # type: ignore[arg-type]

    text = "".join(e["text"] for e in events if e["type"] == "delta")
    assert text == "Checking.\n\nDana Cohen is on call"
    assert {"type": "status", "status": "looking_up"} in events
    assert events[-1] == {"type": "done"}

    second_request = json.dumps(llm.requests[1]["messages"], default=str, ensure_ascii=False)
    assert "Dana" not in second_request and str(DANA) not in second_request
    tool_results = llm.requests[1]["messages"][-1]["content"]
    assert len(tool_results) == 1 and tool_results[0]["is_error"] is False
    assert '"resident": "R1"' in tool_results[0]["content"]


def test_invalid_tool_input_returns_an_error_result() -> None:
    reader, _, _ = build_reader()
    content, is_error = SchedulingTools(reader).execute("get_on_call_month", {"month": "December"})
    assert is_error and "month" in content
    content, is_error = SchedulingTools(reader).execute("drop_tables", {})
    assert is_error


def test_llm_errors_become_an_error_event() -> None:
    reader, _, _ = build_reader()
    llm = FakeLlm(error=llm_unavailable())
    history = [AiChatMessage(role="user", content="hi")]
    events = _events(AiAssistantService(llm).stream_chat(SchedulingTools(reader), history, date(2026, 12, 1)))  # type: ignore[arg-type]
    assert events == [{"type": "error", "error": "llm_unavailable", "message": "The AI service is currently unavailable"}]


def test_tool_definitions_are_strict_and_stable() -> None:
    definitions = SchedulingTools.definitions()
    assert [d["name"] for d in definitions] == [d["name"] for d in SchedulingTools.definitions()]
    assert all(d["strict"] and d["input_schema"]["additionalProperties"] is False for d in definitions)
