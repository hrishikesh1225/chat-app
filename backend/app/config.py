"""All settings, read from environment variables in one place.

Compose supplies every value (see docker-compose.yml). Tests build Settings directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


class ConfigError(ValueError):
    pass


def _int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}, got {value}")
    return value


_TRUE, _FALSE = {"1", "true", "yes", "on"}, {"0", "false", "no", "off"}


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ConfigError(f"{name} must be on or off (true/false, 1/0), got {raw!r}")


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    raw = os.environ.get(name, "").strip().lower() or default
    if raw not in allowed:
        raise ConfigError(f"{name} must be one of {', '.join(allowed)}, got {raw!r}")
    return raw


@dataclass(frozen=True)
class Settings:
    app_dsn: str
    reader_dsn_template: str
    mcp_url: str
    model_id: str = "deepseekv4.1-flash-1214"
    max_model_calls: int = 2  # the brief's limit: model calls in flight, UI and CLI combined
    max_steps: int = 16  # model calls allowed per run (FR-011)
    max_tool_calls_per_reply: int = 8  # MCP tool calls run per model reply; provisional (D42)
    query_timeout_seconds: int = 5  # the MCP server cancels a dataset query after this
    max_output_tokens: int = 8192  # per model call, including its hidden reasoning
    reasoning_effort: str = "low"  # low, high, max or none (D57)
    resend_reasoning: bool = True  # send reasoning_content back within a run (D40)
    demo_mode: bool = False  # a scripted stand-in instead of the model (agent/demo.py)
    sarvam_base_url: str = "https://api.sarvam.ai"
    # repr=False: printing or logging the settings never shows the key.
    sarvam_api_key: str = field(default="", repr=False)

    @property
    def has_api_key(self) -> bool:
        return bool(self.sarvam_api_key)


def load_settings() -> Settings:
    return Settings(
        app_dsn=os.environ.get("APP_DSN", "postgresql://app_user:app@localhost:5432/app"),
        reader_dsn_template=os.environ.get(
            "READER_DSN_TEMPLATE", "postgresql://reader:reader@localhost:5432/{db}"
        ),
        mcp_url=os.environ.get("MCP_URL", "http://localhost:8001/mcp"),
        model_id=os.environ.get("MODEL_ID", "deepseekv4.1-flash-1214"),
        max_model_calls=_int("MAX_MODEL_CALLS", 2),
        max_steps=_int("MAX_STEPS", 16),
        max_tool_calls_per_reply=_int("MAX_TOOL_CALLS_PER_REPLY", 8),
        query_timeout_seconds=_int("QUERY_TIMEOUT_SECONDS", 5),
        max_output_tokens=_int("MAX_OUTPUT_TOKENS", 8192, minimum=256),
        reasoning_effort=_choice("REASONING_EFFORT", "low", ("low", "high", "max", "none")),
        resend_reasoning=_bool("RESEND_REASONING", True),
        demo_mode=_bool("DEMO_MODE", False),
        sarvam_base_url=os.environ.get("SARVAM_BASE_URL", "https://api.sarvam.ai"),
        sarvam_api_key=os.environ.get("SARVAM_API_KEY", "").strip(),
    )
