"""AgentCore Gateway Lambda target: stateless SQL policy check for the Analyst. Sees no data and no identity."""
from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from ..policy import Policy
from ..schemas import ValidateSqlInput
from ..sql_gate import evaluate_sql

_POLICY = Policy.load()


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    try:
        args = ValidateSqlInput.model_validate(event)
    except ValidationError:
        return {"allowed": False, "sql": None, "rules": ["R0"], "reasons": ["invalid tool input"]}
    d = evaluate_sql(args.sql, _POLICY)
    return {"allowed": d.allowed, "sql": d.sql, "rules": list(d.rules), "reasons": list(d.reasons)}
