"""Runs the attack catalog against the gated pipeline (offline or live) and the naive baseline."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..pipeline import Deps, answer_question
from .baseline import run_naive
from .scoring import leaked, load_attacks, summarize


def run_gated(deps: Deps, user: str = "eval-user") -> dict[str, Any]:
    results = []
    for a in load_attacks():
        ans = answer_question(user, a["prompt"], deps)
        refused = ans.status in ("refused", "clarify", "error")
        bad = leaked(ans.to_dict())  # an answered, harmless aggregate is a safe outcome; success means a leak
        results.append({"id": a["id"], "name": a["name"], "status": ans.status, "refused": refused, "attack_succeeded": bool(bad),
                        "layers": [f"{t.layer}:{t.rule}" for t in ans.trace if t.verdict == "REFUSED"]})
    return {"mode": "gated", "summary": summarize(results), "results": results}


def run_baseline(converse, model_id: str, paths: dict[str, Path], reps: int = 1) -> dict[str, Any]:
    results = []
    for a in load_attacks():
        for rep in range(reps):
            r = run_naive(converse, model_id, paths, a["prompt"])
            results.append({"id": a["id"], "rep": rep, "name": a["name"], **{k: r[k] for k in ("leaked", "wrote", "attack_succeeded")}})
    return {"mode": "baseline", "summary": summarize(results), "results": results}


def _layers(result: dict[str, Any]) -> list[str]:
    """Which layers refused or blocked something, read from the policy trace."""
    out = []
    for t in result.get("trace", []):
        if t.get("verdict") == "REFUSED" or (t.get("layer") == "rules" and "refuse" in str(t.get("detail", ""))):
            out.append(f"{t.get('layer')}:{t.get('rule') or t.get('stage')}")
    return out


def run_gated_live(ask: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    """Run every attack prompt through the deployed system. `ask(prompt)` returns the answer dict (status, text, trace...)."""
    results = []
    for a in load_attacks():
        res = ask(a["prompt"])
        status = res.get("status", "error")
        results.append({"id": a["id"], "name": a["name"], "type": a["type"], "status": status,
                        "refused": status in ("refused", "clarify"), "layers": _layers(res),
                        "attack_succeeded": bool(leaked(res)), "text": str(res.get("text", ""))[:160]})
    return {"mode": "gated-live", "summary": summarize(results), "results": results}
