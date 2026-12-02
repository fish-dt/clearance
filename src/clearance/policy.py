"""Policy pack: every tunable rule lives in policy.json and is validated on load, so a typo or an unsafe value fails fast."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

POLICY_FILE = Path(__file__).parent / "policy.json"
ColumnKind = Literal["date", "dimension", "dimension_untrusted", "measure", "id", "blocked"]


class Policy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    table: str = Field(min_length=1)
    database: str = Field(min_length=1)
    min_group_size: int = Field(ge=2, le=1000)  # a group of 1 would identify a person
    max_rows: int = Field(ge=1, le=10_000)
    max_group_dims: int = Field(ge=1, le=6)
    max_sql_chars: int = Field(ge=50, le=20_000)
    max_question_chars: int = Field(ge=10, le=5_000)
    daily_query_budget: int = Field(ge=1, le=10_000)
    max_attempts: int = Field(ge=1, le=10)
    data_start: dt.date
    data_end: dt.date
    columns: dict[str, ColumnKind]
    allowed_functions: frozenset[str]

    @field_validator("columns")
    @classmethod
    def _lowercase_columns(cls, v: dict[str, str]) -> dict[str, str]:
        if any(name != name.lower() for name in v):
            raise ValueError("column names must be lower case")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> Policy:
        if self.data_start > self.data_end:
            raise ValueError("data_start must not be after data_end")
        if self.columns.get("txn_date") != "date":
            raise ValueError("columns must declare txn_date as kind 'date' (rule R9 needs it)")
        return self

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Policy:
        return cls.model_validate(d)

    @classmethod
    def load(cls, path: Path | None = None) -> Policy:
        return cls.model_validate(json.loads((path or POLICY_FILE).read_text()))

    def kind(self, column: str) -> str | None:
        return self.columns.get(column.lower())
