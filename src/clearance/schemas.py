"""Validated contracts at every trust boundary: API requests, tool inputs, and the Analyst model's output."""
from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class AskRequest(BaseModel):
    """POST /ask body. The user identity is never part of it: it comes from the verified Cognito claims."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000)


class ValidateSqlInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sql: str = Field(default="", max_length=20_000)


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=500)


class AnalystOutput(BaseModel):
    """What the Analyst must return: {"sql": "..."}. Anything else is treated as no query."""

    model_config = ConfigDict(extra="ignore")
    sql: str

    @field_validator("sql", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v


def parse_analyst_output(text: str) -> AnalystOutput | None:
    try:
        return AnalystOutput.model_validate_json(text[text.index("{"): text.rindex("}") + 1])
    except (ValueError, ValidationError):
        return None


__all__ = ["AnalystOutput", "AskRequest", "SearchInput", "ValidateSqlInput", "json", "parse_analyst_output"]
