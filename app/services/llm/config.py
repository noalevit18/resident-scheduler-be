from functools import lru_cache
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class LlmSettings(BaseSettings):
    """LLM configuration, read from the environment. The API key is read
    from ANTHROPIC_API_KEY (stored in Secret Manager in production)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: Optional[str] = Field(default=None, alias="ANTHROPIC_API_KEY")
    # Only needed when the API key is not scoped to a workspace.
    anthropic_workspace_id: Optional[str] = Field(default=None, alias="ANTHROPIC_WORKSPACE_ID")
    model: str = Field(default="claude-opus-5-5", alias="LLM_MODEL")
    timeout_seconds: float = Field(default=300.0, alias="LLM_TIMEOUT_SECONDS")
    max_retries: int = Field(default=2, alias="LLM_MAX_RETRIES")


@lru_cache
def get_llm_settings() -> LlmSettings:
    return LlmSettings()
