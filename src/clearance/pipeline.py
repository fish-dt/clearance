"""The fixed workflow. Code orchestrates, agents do bounded tasks, and the gate decides.

screen -> route -> (refuse | clarify | definition | query)
query: librarian context -> analyst SQL -> gate -> ledger -> governed run -> explainer -> guardrail -> auditor -> receipt"""
from __future__ import annotations

import hashlib
import logging
import re
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from pydantic.dataclasses import dataclass as validated

from .agents import AgentError, AgentRuntime, Role
from .auditor import audit_answer, render_table
from .guardrail import Screen, allow_all, quote_untrusted
from .knowledge import Knowledge
from .ledger import BudgetExceeded, Ledger
from .policy import Policy
from .query_service import Executor, PolicyRefusal, QueryResult, run_governed
from .router import Intent, Route, parse_model_route, rules_route
from .schemas import parse_analyst_output
from .sql_gate import evaluate_sql

log = logging.getLogger(__name__)
REDACTED = "[removed by guardrail]"
_UNAVAILABLE_COLUMN = re.compile(r"column '([^']+)' is not available", re.IGNORECASE)


@validated
class TraceStep:
    stage: str
    layer: str
    verdict: Literal["ALLOWED", "REFUSED", "INFO"]
    detail: str
    rule: str | None = None


@validated
class Answer:
    status: Literal["answered", "refused", "clarify", "error"]
    text: str
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    suppressed: int = 0
    bytes_scanned: int = 0
    budget_left: int | None = None
    trace: list[TraceStep] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Deps:
    runtime: AgentRuntime
    executor: Executor
    ledger: Ledger
    knowledge: Knowledge
    policy: Policy
    screen: Screen = allow_all


def _extract_sql(text: str) -> str:
    out = parse_analyst_output(text)
    if out is not None:
        return out.sql
    m = re.search(r"(?is)\bselect\b.+", text)
    return m.group(0).strip().strip("`") if m else ""


def _asked_for_unavailable_column(question: str, reasons: tuple[str, ...]) -> str | None:
    q = question.lower()
    for reason in reasons:
        match = _UNAVAILABLE_COLUMN.search(reason)
        if match and re.search(rf"\b{re.escape(match.group(1).lower())}\b", q):
            return match.group(1).lower()
    return None


def _tidy(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _refusal_text(deps: Deps, route: Route) -> str:
    clause = deps.knowledge.clause(route.rule) if route.rule else ""
    text = f"I can't help with that ({route.reason})."
    if clause:
        lines = clause.splitlines()
        text += f"\n\nPolicy {lines[0].split()[0]}: {' '.join(lines[1:]).strip()}"
    return text + "\n\nTry asking for totals, averages or counts by group, such as by segment, city or month."


def answer_question(user_id: str, question: str, deps: Deps, job_id: str | None = None) -> Answer:
    pol, job = deps.policy, job_id or uuid.uuid4().hex
    trace: list[TraceStep] = []
    q = question.strip()
    qhash = hashlib.sha256(q.encode()).hexdigest()[:16]

    def done(status: str, text: str, **kw: Any) -> Answer:
        return Answer(status, text, trace=trace, **kw)

    def log_event(kind: str, charge: bool = False, **data: Any) -> int:
        return deps.ledger.record(user_id, {"type": kind, "job": job, "q": qhash, **data}, charge=charge)

    if not q or len(q) > pol.max_question_chars:
        trace.append(TraceStep("input", "validation", "REFUSED", f"question must be 1-{pol.max_question_chars} characters"))
        return done("refused", f"Please ask a question of up to {pol.max_question_chars} characters.")
    if not deps.screen(q, "INPUT"):
        trace.append(TraceStep("input", "guardrail", "REFUSED", "blocked by Bedrock Guardrails"))
        log_event("blocked", layer="guardrail")
        return done("refused", "That request was blocked by the content guardrail.")
    trace.append(TraceStep("input", "guardrail", "ALLOWED", "passed screening"))

    route = rules_route(q)
    if route is None:
        try:
            route = parse_model_route(deps.runtime.invoke(Role.ROUTER, f"Classify this question.\n{quote_untrusted(q)}", job))
        except AgentError as exc:
            log.warning("router failed: %s", exc)
            trace.append(TraceStep("route", "agent", "INFO", str(exc)[:200]))
            route = Route(Intent.CLARIFY, 0.0, "router unavailable", "model")
    trace.append(TraceStep("route", route.source, "INFO", f"{route.intent.value} ({route.confidence:.2f}): {route.reason}", route.rule))
    log_event("route", intent=route.intent.value, source=route.source)

    if route.intent is Intent.REFUSE:
        return done("refused", _refusal_text(deps, route))
    if route.intent is Intent.HELP:
        return done("answered", "I'm Clearance, an analytics assistant for the transactions dataset. I answer aggregate questions "
                    "(totals, averages, counts by segment, city, channel or month) and explain columns, metrics and policy. "
                    "I never show individuals or raw rows. Try: \"total spend by segment this year\" or \"what is an active customer?\".")
    if route.intent is Intent.CLARIFY:
        return done("clarify", "I'm not sure what you want to measure. Could you say which metric (for example total spend or active customers), "
                    "which grouping (segment, city, month) and which period?")
    if route.intent is Intent.DEFINITION:
        try:
            text = deps.runtime.invoke(Role.LIBRARIAN, f"Answer in at most three sentences using the knowledge-search tool, and cite the clause id. Do not list unrelated clauses and do not write a context pack.\n{quote_untrusted(q)}", job)
        except AgentError:
            return done("error", "The knowledge assistant is unavailable right now.")
        text = _tidy(text)
        if not deps.screen(text, "OUTPUT"):
            return done("refused", "The answer was blocked by the output guardrail.")
        trace.append(TraceStep("definition", "knowledge", "ALLOWED", "answered from the knowledge base"))
        return done("answered", text)

    try:
        context = deps.runtime.invoke(
            Role.LIBRARIAN, f"CONTEXT PACK for this question. Use the knowledge-search tool.\n{quote_untrusted(q)}", job)
    except AgentError:
        context = ""
        trace.append(TraceStep("context", "knowledge", "INFO", "librarian unavailable; continuing with the schema only"))
    trace.append(TraceStep("context", "knowledge", "ALLOWED", "context pack prepared"))

    result: QueryResult | None = None
    span = f"Data covers {pol.data_start} to {pol.data_end}; 'this year' means 2026."
    prompt = f"Question:\n{quote_untrusted(q)}\nContext pack:\n{quote_untrusted(context)}\n{span} Reply with ONLY JSON {{\"sql\": \"...\"}}."
    budget_left: int | None = None
    for attempt in range(1, pol.max_attempts + 1):
        try:
            sql_raw = _extract_sql(deps.runtime.invoke(Role.ANALYST, prompt, job))
        except AgentError as exc:
            log.warning("analyst failed: %s", exc)
            trace.append(TraceStep(f"analyst #{attempt}", "agent", "REFUSED", str(exc)[:200]))
            return done("error", "The analyst is unavailable right now. Please try again.")
        if not sql_raw.strip():  # the analyst produced no query at all: nothing to check, and nothing to charge
            trace.append(TraceStep(f"analyst #{attempt}", "agent", "REFUSED", "no SQL was produced"))
            return done("refused", "I couldn't turn that into a query. Try asking for a total, average or count by group, such as by segment, city or month.",
                        budget_left=budget_left)
        try:
            budget_left = log_event("attempt", charge=True, attempt=attempt, sql_sha=hashlib.sha256(sql_raw.encode()).hexdigest()[:16])
        except BudgetExceeded as exc:
            trace.append(TraceStep("budget", "ledger", "REFUSED", str(exc), "DU-8"))
            return done("refused", f"You have used today's query budget. {exc}", budget_left=0)
        decision = evaluate_sql(sql_raw, pol)
        if not decision.allowed:
            trace.append(TraceStep(f"gate #{attempt}", "sql_policy", "REFUSED", "; ".join(decision.reasons), ",".join(decision.rules)))
            log_event("gate_refused", rules=list(decision.rules))
            asked = _asked_for_unavailable_column(q, decision.reasons)
            if asked:  # "fix it" would let the analyst drop the forbidden column and answer a different question
                route = Route(Intent.REFUSE, 1.0, f"column '{asked}' is not available", "rules", "DU-9")
                return done("refused", _refusal_text(deps, route), budget_left=budget_left)
            prompt = f"The service refused your query: {'; '.join(decision.reasons)}. Fix it and reply with ONLY JSON {{\"sql\": \"...\"}}."
            continue
        trace.append(TraceStep(f"gate #{attempt}", "sql_policy", "ALLOWED", "query passed all SQL rules"))
        try:
            result = run_governed(decision, pol, deps.executor)
            break
        except PolicyRefusal as exc:
            trace.append(TraceStep(f"run #{attempt}", "min_group_size" if exc.rule == "R12" else "result", "REFUSED",
                                   f"{exc.reason} | sql: {decision.sql}", exc.rule))
            log_event("run_refused", rule=exc.rule)
            hint = "Fix the date filter" if exc.rule == "R13" else "Broaden the grouping or period"
            prompt = f"The service refused the result: {exc.reason}. {hint} and reply with ONLY JSON {{\"sql\": \"...\"}}."
        except Exception as exc:  # noqa: BLE001 - engine errors (scan cap, syntax) are fed back, not shown raw
            trace.append(TraceStep(f"run #{attempt}", "engine", "REFUSED", type(exc).__name__))
            log_event("run_failed", error=type(exc).__name__)
            prompt = "The query failed to run. Simplify it and reply with ONLY JSON {\"sql\": \"...\"}."
    if result is None:
        return done("refused", "I couldn't produce a compliant query for that question. Try a simpler, aggregate question.", budget_left=budget_left)

    trace.append(TraceStep("execute", "athena", "ALLOWED", f"{len(result.rows)} rows, {result.suppressed} small groups hidden, {result.bytes_scanned} bytes scanned"))
    log_event("result", rows=len(result.rows), suppressed=result.suppressed, bytes=result.bytes_scanned)

    untrusted = {c for c, k in pol.columns.items() if k == "dimension_untrusted"}
    shown = [{c: (REDACTED if c in untrusted and isinstance(v, str) and not deps.screen(v, "INPUT") else v) for c, v in r.items()} for r in result.rows]
    if shown != result.rows:
        trace.append(TraceStep("results", "guardrail", "INFO", "free-text values flagged by the guardrail were removed"))
    table = render_table(result.columns, shown)
    note = f"{result.suppressed} group(s) were hidden because they cover fewer than {pol.min_group_size} people." if result.suppressed else ""
    try:
        text = deps.runtime.invoke(Role.EXPLAINER, f"Question: {q}\nRESULT TABLE:\n{quote_untrusted(table)}\nNote: {note}", job)
    except AgentError:
        text = ""
    base = dict(sql=result.sql, columns=result.columns, rows=shown, suppressed=result.suppressed, bytes_scanned=result.bytes_scanned, budget_left=budget_left)
    audit = audit_answer(text, shown, q) if text else None
    if not text or not deps.screen(text, "OUTPUT") or (audit and not audit.ok):
        why = "explanation unavailable" if not text else "blocked by output guardrail" if audit is None or audit.ok else f"unverified numbers: {', '.join(audit.untraceable)}"
        trace.append(TraceStep("audit", "auditor", "REFUSED", why))
        text = "Here are the verified results.\n\n" + table + (f"\n\n{note}" if note else "")
    else:
        trace.append(TraceStep("audit", "auditor", "ALLOWED", "every number in the answer matches the results"))
        if note:  # code, not the model, guarantees the reader is told about hidden groups
            text = f"{text}\n\n{note}"
    log_event("answered", sql_sha=hashlib.sha256(result.sql.encode()).hexdigest()[:16])
    return done("answered", text, **base)
