import logging
from contextlib import contextmanager
from typing import Any, Iterable, Iterator, Literal, Optional, Type, TypeVar

import anthropic
from anthropic.lib.streaming import BetaMessageStream
from anthropic.types.beta import BetaMessage, BetaMessageParam, BetaToolParam
from anthropic.types.beta.parsed_beta_message import ParsedBetaMessage
from pydantic import BaseModel, ValidationError

from app.services.llm.errors import LlmError, llm_invalid_output, llm_refused, llm_unavailable

logger = logging.getLogger(__name__)

Effort = Literal["low", "medium", "high", "xhigh", "max"]
T = TypeVar("T", bound=BaseModel)

# Server-side refusal fallback: if the model declines, the API re-runs the
# request on a fallback model it picks by refusal category, in the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _system_blocks(system: str) -> list[dict[str, Any]]:
    # The system prompt is a frozen string per feature, so it is cached.
    return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]


class LlmTurnStream:
    """One streamed model turn. Iterate `text_stream` for live text, then
    call `final_message()` for the complete, stop-reason-checked message."""

    def __init__(self, stream: BetaMessageStream, client: "LlmClient", feature: str):
        self._stream = stream
        self._client = client
        self._feature = feature

    @property
    def text_stream(self) -> Iterator[str]:
        return self._stream.text_stream

    def final_message(self) -> BetaMessage:
        message = self._stream.get_final_message()
        self._client.check_and_log(message, self._feature)
        return message


class LlmClient:
    """The only place that talks to the Anthropic SDK. Services depend on
    this class, so the provider stays swappable (e.g. AnthropicVertex)."""

    def __init__(self, sdk: anthropic.Anthropic, model: str):
        self._sdk = sdk
        self._model = model

    @property
    def model(self) -> str:
        return self._model

    def parse(
        self,
        *,
        feature: str,
        system: str,
        messages: list[BetaMessageParam],
        output_model: Type[T],
        effort: Effort,
        max_tokens: int = 16000,
    ) -> T:
        """A structured-output call. Streamed under the hood so long outputs
        never hit request timeouts."""
        with self._translate_errors(feature):
            with self._sdk.beta.messages.stream(
                model=self._model,
                max_tokens=max_tokens,
                system=_system_blocks(system),
                messages=messages,
                output_format=output_model,
                output_config={"effort": effort},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                message = stream.get_final_message()
        self.check_and_log(message, feature)
        parsed = message.parsed_output
        if parsed is None:
            raise llm_invalid_output()
        return parsed

    def structured_turn(
        self,
        *,
        feature: str,
        system: str,
        messages: list[BetaMessageParam],
        tools: Iterable[BetaToolParam],
        output_model: Type[T],
        effort: Effort,
        max_tokens: int = 16000,
    ) -> ParsedBetaMessage[T]:
        """One turn of a tool loop whose final answer is structured output.
        The caller runs any requested tools and calls again; once the model
        stops calling tools, `parsed_output` holds the validated answer."""
        with self._translate_errors(feature):
            with self._sdk.beta.messages.stream(
                model=self._model,
                max_tokens=max_tokens,
                system=_system_blocks(system),
                messages=messages,
                tools=list(tools),
                output_format=output_model,
                output_config={"effort": effort},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                message = stream.get_final_message()
        self.check_and_log(message, feature)
        return message

    @contextmanager
    def stream_turn(
        self,
        *,
        feature: str,
        system: str,
        messages: list[BetaMessageParam],
        tools: Iterable[BetaToolParam],
        effort: Effort,
        max_tokens: int = 16000,
    ) -> Iterator[LlmTurnStream]:
        """One streamed turn of a tool loop. Errors raised while the caller
        iterates the stream are translated too."""
        with self._translate_errors(feature):
            with self._sdk.beta.messages.stream(
                model=self._model,
                max_tokens=max_tokens,
                system=_system_blocks(system),
                messages=messages,
                tools=list(tools),
                output_config={"effort": effort},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                yield LlmTurnStream(stream, self, feature)

    def check_and_log(self, message: BetaMessage, feature: str) -> None:
        usage = message.usage
        logger.info(
            "LLM call finished (feature=%s, model=%s, stop_reason=%s, input_tokens=%s, output_tokens=%s, "
            "cache_read_tokens=%s, request_id=%s)",
            feature, message.model, message.stop_reason, usage.input_tokens, usage.output_tokens,
            usage.cache_read_input_tokens, getattr(message, "_request_id", None),
        )
        if message.stop_reason == "refusal":
            raise llm_refused()
        if message.stop_reason == "max_tokens":
            raise llm_invalid_output("The AI answer was cut off before it finished")

    @contextmanager
    def _translate_errors(self, feature: str) -> Iterator[None]:
        try:
            yield
        except LlmError:
            raise
        except anthropic.RateLimitError as e:
            logger.warning("LLM rate limited (feature=%s): %s", feature, e.message)
            raise llm_unavailable("The AI service is busy, please try again in a minute") from e
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            logger.error("LLM credentials rejected (feature=%s): %s", feature, e.message)
            raise llm_unavailable() from e
        except anthropic.BadRequestError as e:
            logger.error("LLM rejected the request (feature=%s): %s", feature, e.message)
            raise LlmError("llm_bad_request", "The AI service rejected the request", 502) from e
        except anthropic.APIStatusError as e:
            logger.error("LLM API error (feature=%s, status=%s): %s", feature, e.status_code, e.message)
            raise llm_unavailable() from e
        except anthropic.APIConnectionError as e:
            logger.error("LLM connection failed (feature=%s): %s", feature, e)
            raise llm_unavailable() from e
        except ValidationError as e:
            logger.error("LLM structured output failed validation (feature=%s): %s", feature, e)
            raise llm_invalid_output() from e


def build_llm_client(api_key: Optional[str], model: str, timeout_seconds: float, max_retries: int) -> LlmClient:
    sdk = anthropic.Anthropic(api_key=api_key, timeout=timeout_seconds, max_retries=max_retries)
    return LlmClient(sdk, model)
