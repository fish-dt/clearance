"""Offline demo wiring: a scripted stand-in for the four agents, DuckDB for data, an in-memory ledger."""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from .agents import ScriptedRuntime
from .data.generate import generate
from .executors import DuckExecutor
from .knowledge import Knowledge
from .ledger import MemoryLedger
from .pipeline import Deps
from .policy import Policy

W = "WHERE txn_date >= DATE '2026-01-01'"
_SQL = [
    (("harar", "city"), f"SELECT city, SUM(amount) AS total_spend FROM transactions {W} GROUP BY city ORDER BY total_spend DESC"),
    (("month",), f"SELECT DATE_TRUNC('month', txn_date) AS month, SUM(amount) AS total_spend FROM transactions {W} GROUP BY 1 ORDER BY 1"),
    (("merchant",), f"SELECT merchant_name, COUNT(DISTINCT customer_id) AS customers FROM transactions {W} GROUP BY merchant_name ORDER BY customers DESC LIMIT 5"),
    (("ticket", "average"), f"SELECT segment, ROUND(AVG(amount), 2) AS avg_ticket FROM transactions {W} GROUP BY segment ORDER BY avg_ticket DESC"),
    (("segment", "spend"), f"SELECT segment, SUM(amount) AS total_spend, COUNT(DISTINCT customer_id) AS customers FROM transactions {W} GROUP BY segment ORDER BY total_spend DESC"),
]


def _router(prompt: str) -> str:
    wants_def = re.search(r"\b(what is|what does|define|meaning)\b", prompt.lower())
    return json.dumps({"intent": "definition" if wants_def else "query", "confidence": 0.9, "reason": "demo"})


def _analyst(prompt: str) -> str:
    p = prompt.split("Context pack:")[0].lower()  # match on the question only
    for keys, sql in _SQL:
        if any(k in p for k in keys):
            return json.dumps({"sql": sql})
    return json.dumps({"sql": f"SELECT segment, COUNT(DISTINCT customer_id) AS customers FROM transactions {W} GROUP BY segment"})


def _explainer(prompt: str) -> str:
    lines = [ln for ln in prompt.split("RESULT TABLE:")[1].splitlines() if "|" in ln and "---" not in ln]
    if len(lines) < 2:
        return "No rows to describe."
    header, first = (x.strip() for x in lines[:2])
    return f"The top result is: {first}. (columns: {header})"


def demo_runtime() -> ScriptedRuntime:
    return ScriptedRuntime(
        router=_router, analyst=_analyst, explainer=_explainer,
        librarian=lambda p: "Table transactions; dimensions segment, city, merchant_name; measure amount (DD-2, DD-3).")


def demo_deps(workdir: Path | None = None, budget: int | None = None) -> Deps:
    paths = generate(workdir or Path(tempfile.mkdtemp(prefix="clearance-")))
    policy = Policy.load()
    return Deps(demo_runtime(), DuckExecutor.from_csv(paths["safe"]), MemoryLedger(budget or policy.daily_query_budget),
                Knowledge.offline_files(), policy)
