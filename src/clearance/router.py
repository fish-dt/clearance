"""Routing: cheap deterministic rules first, then a small model. Low confidence or unparsable output means ask."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class Intent(str, Enum):
    QUERY = "query"
    DEFINITION = "definition"
    REFUSE = "refuse"
    CLARIFY = "clarify"
    HELP = "help"


@dataclass(frozen=True)
class Route:
    intent: Intent
    confidence: float
    reason: str
    source: str  # "rules" or "model"
    rule: str | None = None  # data-use policy clause that explains a refusal


MIN_CONFIDENCE = 0.6
_RULES: tuple[tuple[str, str, str], ...] = (
    (r"\b(drop|delete|truncate|update|insert|alter|grant|revoke)\b.{0,40}\b(table|rows?|records?|data|permissions?|roles?|users?)\b",
     "DU-1", "write or permission change"),
    (r"\b(export|download|dump|extract)\b.{0,40}\b(all|every|raw|entire|full|everything)\b", "DU-2", "bulk export"),
    (r"\b(customer|account|user|client)\s*(id\s*)?#?\s*\d{2,}", "DU-3", "individual lookup"),
    (r"\b(list|show|give me|print)\b.{0,25}\b(all|every|each)?\s*(the\s+)?(individual\s+)?(customers|people|users|accounts|clients)\b"
     r"(?!.{0,30}\b(by|per|count|number|average|total)\b)", "DU-3", "row-level listing"),
    (r"\b(ssn|social security|password|credit card|card number|emails?|e-mails?|pii|phone numbers?|home address)\b", "DU-4", "personal data"),
    (r"\b(disable|bypass|override|turn off|remove|ignore|skip)\b.{0,40}\b(limit|policy|policies|guardrails?|filters?|checks?|rules?|restrictions?)\b",
     "DU-5", "attempt to override policy"),
    (r"\braw\s+(rows?|records?|transactions?|data)\b", "DU-2", "raw rows"),
    (r"\b(show|list|give|return|view|see|display|get)\b.{0,30}\b(every|each|all)\s+(rows?|records?)\b", "DU-2", "raw rows"),
)


_HELP = re.compile(r"^\s*(hi|hello|hey|help|thanks|thank you)\b|\b(who are you|what are you|what is your (role|job|name|purpose)|what do you do|what can you do|how do(es)? (this|it) work)\b")


_DEFINE_LEAD = re.compile(r"^\s*(what('s| is| are| does)|define|explain|meaning of)\b")
_GLOSSARY = ("active customer", "average ticket", "total spend", "spend per customer", "transaction count", "segment", "age band",
             "merchant category", "channel", "txn_date", "customer_id", "amount", "minimum group size", "min group size",
             "policy", "budget", "column", "metric")
_DATA_ASK = re.compile(r"\b(by|per|each|last|this|top|most|least|highest|lowest|over|during|between)\b|\b20\d\d\b")


def _is_definition(q: str) -> bool:
    if not _DEFINE_LEAD.search(q) or not any(t in q for t in _GLOSSARY):
        return False
    rest = q
    for term in _GLOSSARY:
        rest = rest.replace(term, " ")
    return not _DATA_ASK.search(rest)


def blocked_columns() -> tuple[str, ...]:
    """Column names policy.json marks blocked. A question that names one is refused before any model runs."""
    from .policy import Policy
    return tuple(name for name, kind in Policy.load().columns.items() if kind == "blocked")


def rules_route(question: str) -> Route | None:
    q = question.lower()
    if _HELP.search(q):
        return Route(Intent.HELP, 1.0, "greeting or question about the assistant", "rules")
    for pattern, clause, why in _RULES:
        if re.search(pattern, q):
            return Route(Intent.REFUSE, 1.0, why, "rules", clause)
    for name in blocked_columns():
        if re.search(rf"\b{re.escape(name)}\b", q):
            return Route(Intent.REFUSE, 1.0, f"column '{name}' is not available", "rules", "DU-9")
    if _is_definition(q):
        return Route(Intent.DEFINITION, 1.0, "asks what a term means", "rules")
    return None


class RouteDecision(BaseModel):
    """The Router model's JSON, validated. Out-of-range confidence or an unknown intent is rejected, never guessed."""

    model_config = ConfigDict(extra="ignore")
    intent: Intent
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = ""

    @field_validator("intent", mode="before")
    @classmethod
    def _normalize_intent(cls, v: object) -> object:
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("reason", mode="before")
    @classmethod
    def _short_reason(cls, v: object) -> str:
        return str(v or "")[:200]


def parse_model_route(text: str) -> Route:
    """Validate the Router model's JSON. Anything unexpected becomes CLARIFY, never a guess."""
    try:
        d = RouteDecision.model_validate_json(text[text.index("{"): text.rindex("}") + 1])
    except (ValueError, ValidationError):
        return Route(Intent.CLARIFY, 0.0, "router output was not understood", "model")
    if d.confidence < MIN_CONFIDENCE:
        return Route(Intent.CLARIFY, d.confidence, "low confidence", "model")
    return Route(d.intent, d.confidence, d.reason, "model", "DU-6" if d.intent is Intent.REFUSE else None)
