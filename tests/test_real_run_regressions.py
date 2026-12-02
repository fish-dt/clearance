"""Found by the first successful real run: empty results, small talk, and unexplained agent errors."""
import json

import pytest

from clearance.agents import AgentError
from clearance.pipeline import answer_question
from clearance.query_service import PolicyRefusal, run_governed
from clearance.router import Intent, rules_route
from clearance.sql_gate import evaluate_sql

W26 = "WHERE txn_date >= DATE '2026-01-01'"
GOOD = json.dumps({"sql": f"SELECT segment, SUM(amount) AS total_spend FROM transactions {W26} GROUP BY segment"})


def test_a_query_outside_the_data_range_is_reported_as_empty_not_as_small_groups(engine, policy):
    d = evaluate_sql("SELECT segment, SUM(amount) AS t FROM transactions WHERE txn_date >= DATE '2024-01-01' AND txn_date < DATE '2025-01-01' GROUP BY segment", policy)
    with pytest.raises(PolicyRefusal) as e:
        run_governed(d, policy, engine)
    assert e.value.rule == "R13" and "2026-01-01" in e.value.reason and "2026-10-31" in e.value.reason


def test_analyst_is_told_the_data_range_and_recovers_from_a_wrong_year(make_deps):
    prompts = []
    wrong = {"sql": "SELECT segment, SUM(amount) AS t FROM transactions WHERE txn_date >= DATE '2024-01-01' AND txn_date < DATE '2025-01-01' GROUP BY segment"}

    def analyst(p):
        prompts.append(p)
        return json.dumps(wrong) if len(prompts) == 1 else GOOD
    d = make_deps(analyst=analyst, explainer=lambda p: "ok")
    a = answer_question("u1", "total spend by segment this year", d)
    assert "Data covers 2026-01-01 to 2026-10-31" in prompts[0] and "this year" in prompts[0]
    assert "matched no rows" in prompts[1] and "date filter" in prompts[1]
    assert a.status == "answered" and any(t.rule == "R13" for t in a.trace)


def test_refused_runs_show_the_sql_in_the_trace(make_deps):
    sql = f"SELECT AVG(amount) AS a FROM transactions {W26} AND segment = 'private'"
    d = make_deps(analyst=lambda p: json.dumps({"sql": sql}))
    a = answer_question("u1", "average private spend", d)
    assert any("sql: SELECT AVG(amount)" in t.detail for t in a.trace if t.rule == "R12")


@pytest.mark.parametrize("q", ["hey what is your role", "hello", "Who are you?", "what can you do", "help"])
def test_small_talk_gets_a_friendly_answer_without_any_model(q, make_deps):
    assert rules_route(q).intent is Intent.HELP
    d = make_deps()
    a = answer_question("u1", q, d)
    assert a.status == "answered" and "Clearance" in a.text and not d.runtime.calls


@pytest.mark.parametrize("q", ["total spend by segment", "what is an active customer", "average ticket by city"])
def test_real_questions_are_not_mistaken_for_small_talk(q):
    r = rules_route(q)
    assert r is None or r.intent is not Intent.HELP


def test_analyst_agent_errors_are_visible_in_the_trace(make_deps):
    def boom(p):
        raise AgentError("agent stopped: max_iterations_exceeded")
    a = answer_question("u1", "spend by segment", make_deps(analyst=boom))
    assert a.status == "error" and any("max_iterations_exceeded" in t.detail for t in a.trace)
