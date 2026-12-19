"""What a rule may contain. Checked when a question is saved and when a run is created."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class PlaylistRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["playlist"]
    listener: str | None = Field(default=None, max_length=200)  # None: the dataset has one listener
    window_days: int = Field(ge=1, le=3650)
    min_minutes: float = Field(ge=0, le=10_000)
    max_minutes: float = Field(gt=0, le=10_000)
    unique_by: Literal["artist"] = "artist"

    @model_validator(mode="after")
    def _ordered(self):
        if self.min_minutes > self.max_minutes:
            raise ValueError("min_minutes must not be more than max_minutes")
        return self


def check_rule_spec(rule: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the rule unchanged if valid. Raises ValueError with a readable message."""
    if rule is None:
        return None
    try:
        PlaylistRule.model_validate(rule)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(map(str, p['loc'])) or 'rule'}: {p['msg']}" for p in e.errors())
        raise ValueError(f"invalid rule: {problems}") from None
    return rule
