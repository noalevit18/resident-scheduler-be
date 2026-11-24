class LlmError(Exception):
    """A failed LLM call, mapped to the unified API error format by the
    exception handler in app.main."""

    def __init__(self, code: str, message: str, status_code: int):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def llm_refused(message: str = "The AI declined this request") -> LlmError:
    return LlmError("llm_refused", message, 422)


def llm_unavailable(message: str = "The AI service is currently unavailable") -> LlmError:
    return LlmError("llm_unavailable", message, 503)


def llm_invalid_output(message: str = "The AI returned an unusable answer") -> LlmError:
    return LlmError("llm_invalid_output", message, 502)


def llm_not_configured() -> LlmError:
    return LlmError("llm_not_configured", "AI features are not configured on this server", 503)
