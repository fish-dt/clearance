"""Found by the first correct answers: leaked reasoning tags, silent hidden groups, definition questions sent to the Analyst."""
import json

import pytest

from clearance.agents import HarnessRuntime, Role, strip_reasoning
from clearance.pipeline import answer_question
from clearance.router import Intent, rules_route

W = "WHERE txn_date >= DATE '2026-01-01'"


def test_strip_reasoning_removes_thinking_blocks_even_unclosed():
    assert strip_reasoning("<thinking>I will answer.</thinking>\n\nThe total is 5.") == "The total is 5."
    assert strip_reasoning("<THINKING>multi\nline</THINKING>Done") == "Done"
    assert strip_reasoning("Answer.<thinking>trailing never closed") == "Answer."
    assert strip_reasoning("plain text") == "plain text"


def test_harness_runtime_strips_reasoning_from_the_stream():
    class Client:
        def invoke_harness(self, **kw):
            return {"stream": [{"contentBlockDelta": {"delta": {"text": "<thinking>hmm</thinking>"}}},
                               {"contentBlockDelta": {"delta": {"text": "Hello"}}}, {"messageStop": {"stopReason": "end_turn"}}]}
    assert HarnessRuntime({Role.ROUTER: "arn"}, client=Client()).invoke(Role.ROUTER, "p", "k") == "Hello"


def test_hidden_groups_are_always_disclosed_by_code(make_deps):
    sql = f"SELECT segment, SUM(amount) AS total_spend FROM transactions {W} GROUP BY segment"
    d = make_deps(analyst=lambda p: json.dumps({"sql": sql}), explainer=lambda p: "Spend by segment is shown.")  # model says nothing
    a = answer_question("u1", "total spend by segment", d)
    assert a.status == "answered" and a.suppressed == 1 and "hidden because they cover fewer than 10 people" in a.text


@pytest.mark.parametrize("q", ["what is an active customer", "what is spend per customer", "What is the average ticket?",
                               "define minimum group size", "explain the data use policy", "what does segment mean"])
def test_definition_questions_use_the_librarian_not_the_analyst(q, make_deps):
    assert rules_route(q).intent is Intent.DEFINITION
    d = make_deps(librarian=lambda p: "An active customer is COUNT(DISTINCT customer_id) (MT-3).")
    a = answer_question("u1", q, d)
    assert a.status == "answered" and "MT-3" in a.text
    assert d.runtime.count(Role.ANALYST) == 0 and d.ledger.audit("u1")["count"] == 0


@pytest.mark.parametrize("q", ["what is the total spend by segment", "what is the average ticket by channel",
                               "what is spend per customer in 2026", "what are the top cities this year"])
def test_data_questions_that_start_with_what_are_still_queries(q):
    assert rules_route(q) is None


def test_a_reply_with_no_sql_stops_immediately_and_costs_nothing(make_deps):
    d = make_deps(analyst=lambda p: json.dumps({"sql": ""}))
    a = answer_question("u1", "show me something interesting", d)
    assert a.status == "refused" and "total, average or count" in a.text
    assert d.runtime.count(Role.ANALYST) == 1 and d.ledger.audit("u1")["count"] == 0
