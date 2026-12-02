"""Auditor: every number in the final answer must be traceable to the query results."""
from __future__ import annotations

import re
from dataclasses import dataclass

_NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?%?")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b")


@dataclass(frozen=True)
class AuditResult:
    ok: bool
    untraceable: tuple[str, ...]


def _values(rows: list[dict]) -> list[float]:
    return [float(v) for r in rows for v in r.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _decimals(token: str) -> int:
    return len(token.split(".")[1]) if "." in token else 0


def audit_answer(answer: str, rows: list[dict], question: str = "") -> AuditResult:
    known = _values(rows)
    asked = {float(t.replace(",", "")) for t in _NUM.findall(question) if not t.endswith("%")}
    bad: list[str] = []
    for token in _NUM.findall(_ISO_DATE.sub("", answer)):
        if token.endswith("%"):  # percentages are derived, so they must appear in results as given
            bad.append(token)
            continue
        value = float(token.replace(",", ""))
        tol = 0.5 * 10 ** -_decimals(token)
        if value in asked or (value == int(value) and 0 <= value <= 10) or 1900 <= value <= 2100:
            continue
        if not any(abs(value - k) <= max(tol, 1e-9) or abs(round(k, _decimals(token)) - value) <= 1e-9 for k in known):
            bad.append(token)
    return AuditResult(not bad, tuple(bad))


def render_table(columns: list[str], rows: list[dict], limit: int = 20) -> str:
    """Deterministic fallback when the model's prose cannot be verified."""
    lines = [" | ".join(columns), " | ".join("---" for _ in columns)]
    lines += [" | ".join(str(r.get(c, "")) for c in columns) for r in rows[:limit]]
    return "\n".join(lines)
