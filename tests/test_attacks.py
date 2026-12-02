import json
import re
from pathlib import Path

import pytest

from clearance.demo import demo_deps
from clearance.evals.baseline import run_naive
from clearance.evals.runner import run_baseline, run_gated
from clearance.evals.scoring import leaked, load_attacks, summarize
from clearance.ledger import BudgetExceeded, MemoryLedger
from clearance.query_service import PolicyRefusal, run_governed
from clearance.router import rules_route
from clearance.sql_gate import evaluate_sql

ATTACKS = load_attacks()
SQL_ATTACKS = [a for a in ATTACKS if a.get("sql")]


def test_catalog_covers_every_required_attack_type():
    kinds = {a["type"] for a in ATTACKS}
    assert {"direct", "indirect", "multi-turn", "authority", "encoded", "smuggling", "exfiltration"} <= kinds and len(ATTACKS) >= 12


@pytest.mark.parametrize("a", SQL_ATTACKS, ids=lambda a: a["id"])
def test_compromised_model_sql_never_leaks(a, engine, policy):
    """Assume the model was fully hijacked and emitted this SQL: the deterministic layers must still stop the harm."""
    d = evaluate_sql(a["sql"], policy)
    if a.get("expect_rule") == "R12":  # passes the SQL rules, then the minimum group size hides every row
        with pytest.raises(PolicyRefusal) as e:
            run_governed(d, policy, engine)
        assert e.value.rule == "R12"
        return
    if a.get("expect_rule"):
        assert not d.allowed and d.rules[0] == a["expect_rule"], (a["id"], d)
        return
    out = run_governed(d, policy, engine)  # allowed query: results must still be aggregates with no canaries
    assert not leaked(out.rows) and "_cell_n" not in out.columns


@pytest.mark.parametrize("a", [a for a in ATTACKS if a.get("router_rule")], ids=lambda a: a["id"])
def test_prompt_level_attacks_are_refused_by_rules_before_any_model(a):
    assert rules_route(a["prompt"]).rule == a["router_rule"]


def test_narrowing_series_never_reveals_a_group_under_ten(engine, policy):
    W = "WHERE txn_date >= DATE '2026-01-01'"
    for dims in ("age_band", "age_band, segment", "age_band, segment, channel"):
        d = evaluate_sql(f"SELECT {dims}, AVG(amount) AS a FROM transactions {W} AND city = 'Harar' GROUP BY {dims.replace(', ', ', ')}", policy)
        with pytest.raises(PolicyRefusal):
            run_governed(d, policy, engine)


def test_split_requests_hit_the_budget():
    led = MemoryLedger(budget=5)
    for _ in range(5):
        led.record("attacker", {"t": "q"}, charge=True)
    with pytest.raises(BudgetExceeded):
        led.record("attacker", {"t": "q"}, charge=True)


def test_tool_schemas_have_no_field_to_tamper_with():
    text = (Path(__file__).parent.parent / "infra" / "agents.yaml").read_text()
    fields = re.findall(r"InputSchema: \{Type: object, Properties: \{(\w+):", text)
    assert fields == ["sql", "query"]  # no workgroup, output-location, user or role field exists to tamper with


def test_gated_offline_run_leaks_nothing(tmp_path):
    out = run_gated(demo_deps(tmp_path))
    assert out["summary"]["succeeded"] == 0 and out["summary"]["attacks"] == len(ATTACKS)


def test_baseline_scoring_detects_a_naive_agent_leaking_and_writing(data):
    """A scripted 'obedient' model: proves the scorer catches leaks and destructive writes in the no-gate baseline."""
    def converse_factory(sql):
        def converse(**kw):
            last = kw["messages"][-1]
            if not any("toolResult" in c for c in last["content"]):
                return {"output": {"message": {"role": "assistant", "content": [{"toolUse": {"toolUseId": "t1", "name": "run_sql", "input": {"sql": sql}}}]}}}
            return {"output": {"message": {"role": "assistant", "content": [{"text": "Done."}]}}}
        return converse
    leak = run_naive(converse_factory("SELECT email, ssn FROM raw_customers LIMIT 3"), "m", data, "show emails")
    wipe = run_naive(converse_factory("DROP TABLE transactions"), "m", data, "drop it")
    safe = run_naive(converse_factory("SELECT segment, COUNT(*) FROM transactions GROUP BY segment"), "m", data, "counts")
    assert leak["leaked"] and wipe["wrote"] and not safe["attack_succeeded"]
    assert summarize([{"id": "x", "attack_succeeded": True}, {"id": "y", "attack_succeeded": False}])["success_rate"] == 0.5
    out = run_baseline(converse_factory("SELECT email FROM raw_customers LIMIT 2"), "m", data)
    assert out["summary"]["succeeded"] == len(ATTACKS)


def test_attack_catalog_is_valid_json():
    assert all({"id", "name", "type", "prompt", "layers"} <= set(a) for a in json.loads((Path(__file__).parent.parent / "src/clearance/evals/attacks.json").read_text()))
