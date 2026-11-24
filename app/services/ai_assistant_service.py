import json
import logging
from datetime import date
from typing import Any, Iterator

from anthropic.types.beta import BetaMessageParam

from app.schemas.schemas import AiChatMessage
from app.services.llm.client import LlmClient
from app.services.llm.errors import LlmError
from app.services.llm.prompts import assistant
from app.services.llm.pseudonymizer import StreamingAliasRestorer
from app.services.llm.tools import SchedulingTools
from app.context import get_current_user_label

logger = logging.getLogger(__name__)

MAX_TOOL_TURNS = 8


def sse_event(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


class AiAssistantService:
    """Read-only scheduling Q&A. Streams Server-Sent Events:
    {"type": "delta", "text"} chunks, {"type": "status", "status": "looking_up"}
    while tools run, then {"type": "done"} or {"type": "error", "error", "message"}."""

    def __init__(self, llm: LlmClient):
        self.llm = llm

    def stream_chat(self, tools: SchedulingTools, history: list[AiChatMessage], today: date) -> Iterator[str]:
        pseudonymizer = tools.reader.pseudonymizer
        messages: list[BetaMessageParam] = []
        for index, message in enumerate(history):
            content = pseudonymizer.pseudonymize_text(message.content)
            if index == 0:
                content = assistant.build_first_user_prefix(today.isoformat(), today.strftime("%Y-%m")) + content
            messages.append({"role": message.role, "content": content})

        restorer = StreamingAliasRestorer(pseudonymizer)
        emitted_text = False
        needs_break = False
        try:
            for _ in range(MAX_TOOL_TURNS):
                with self.llm.stream_turn(
                    feature="assistant_chat",
                    system=assistant.SYSTEM_PROMPT,
                    messages=messages,
                    tools=SchedulingTools.definitions(),
                    effort="low",
                ) as turn:
                    for text in turn.text_stream:
                        chunk = restorer.feed(text)
                        if not chunk:
                            continue
                        if needs_break:
                            chunk = "\n\n" + chunk
                            needs_break = False
                        emitted_text = True
                        yield sse_event({"type": "delta", "text": chunk})
                    final = turn.final_message()

                messages.append({"role": "assistant", "content": final.content})
                tail = restorer.flush()
                if tail:
                    emitted_text = True
                    yield sse_event({"type": "delta", "text": tail})

                tool_uses = [block for block in final.content if block.type == "tool_use"]
                if final.stop_reason != "tool_use" or not tool_uses:
                    logger.info(
                        "Answered assistant chat (unit_id=%s, turns=%d) by %s",
                        tools.reader.scope.unit_id, len(messages), get_current_user_label(),
                    )
                    yield sse_event({"type": "done"})
                    return

                yield sse_event({"type": "status", "status": "looking_up"})
                needs_break = emitted_text
                results = []
                for block in tool_uses:
                    content, is_error = tools.execute(block.name, block.input)
                    results.append({"type": "tool_result", "tool_use_id": block.id, "content": content, "is_error": is_error})
                # All results of one turn go back in a single user message.
                messages.append({"role": "user", "content": results})

            logger.warning("Assistant chat hit the tool-turn limit (unit_id=%s)", tools.reader.scope.unit_id)
            yield sse_event({"type": "error", "error": "llm_too_many_steps", "message": "The question needed too many lookups"})
        except LlmError as e:
            yield sse_event({"type": "error", "error": e.code, "message": e.message})
