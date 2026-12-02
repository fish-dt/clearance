import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from clearance.handlers import api, tool_search_knowledge, tool_validate_sql
from clearance.jobs import MemoryJobs
from clearance.pipeline import Answer, TraceStep
from clearance.policy import Policy
from clearance.router import Intent, RouteDecision, parse_model_route
from clearance.schemas import AskRequest, parse_analyst_output

BASE = json.loads((Path(__file__).parent.parent / "src/clearance/policy.json").read_text())


def policy_with(**changes):
    return Policy.from_dict({**BASE, **changes})


def test_shipped_policy_is_valid_and_typed():
    p = Policy.load()
    assert p.min_group_size == 10 and str(p.data_start) == "2026-01-01" and p.kind("TXN_DATE") == "date"


@pytest.mark.parametrize("changes", [
    {"min_group_size": 1},                                   # a group of one identifies a person
    {"max_rows": 0},
    {"columns": {**BASE["columns"], "txn_date": "dimension"}},   # R9 needs txn_date to be a date
    {"columns": {**BASE["columns"], "Segment": "dimension"}},    # must be lower case
    {"columns": {**BASE["columns"], "ssn": "public"}},           # unknown kind
    {"data_start": "2027-01-01"},                            # after data_end
    {"daily_query_budget": 0},
])
def test_unsafe_or_inconsistent_policy_is_rejected_at_load(changes):
    with pytest.raises(ValidationError):
        policy_with(**changes)


def test_typos_in_the_policy_file_are_caught():
    with pytest.raises(ValidationError):
        policy_with(min_group_sise=10)  # extra="forbid"


def test_policy_is_immutable():
    with pytest.raises(ValidationError):
        Policy.load().min_group_size = 1


def test_route_decision_validates_and_normalizes():
    assert RouteDecision.model_validate_json('{"intent":" QUERY ","confidence":0.9,"reason":"x"}').intent is Intent.QUERY
    for bad in ('{"intent":"query","confidence":1.5}', '{"intent":"query","confidence":-1}', '{"intent":"delete","confidence":0.9}',
                '{"confidence":0.9}', '{"intent":"query","confidence":"high"}'):
        with pytest.raises(ValidationError):
            RouteDecision.model_validate_json(bad)
        assert parse_model_route(bad).intent is Intent.CLARIFY
    assert len(parse_model_route('{"intent":"query","confidence":0.9,"reason":"' + "x" * 500 + '"}').reason) == 200


def test_analyst_output_contract():
    assert parse_analyst_output('{"sql": "  SELECT 1  "}').sql == "SELECT 1"
    assert parse_analyst_output('Sure! {"sql": "SELECT 1", "note": "extra ignored"}').sql == "SELECT 1"
    assert parse_analyst_output('{"sql": 42}') is None and parse_analyst_output("no json") is None and parse_analyst_output('{"query": "x"}') is None


def test_ask_request_rules():
    assert AskRequest.model_validate_json('{"question": "  total spend  ", "user": "admin"}').question == "total spend"
    for bad in ('{"question": ""}', '{"question": "   "}', "{}", '{"question": 5}', '{"question": "' + "x" * 2001 + '"}'):
        with pytest.raises(ValidationError):
            AskRequest.model_validate_json(bad)


def test_api_returns_400_for_malformed_bodies_and_never_leaks_validation_details():
    event = {"resource": "/ask", "httpMethod": "POST", "requestContext": {"authorizer": {"claims": {"sub": "u", "cognito:groups": "analyst"}}}}
    for body in ("not json", '{"question": ""}', "[]", None):
        r = api.handler({**event, "body": body}, jobs=MemoryJobs(), start_worker=lambda p: None)
        assert r["statusCode"] == 400 and "pydantic" not in r["body"].lower() and "Traceback" not in r["body"]


def test_tool_inputs_are_validated():
    assert tool_validate_sql.handler({"sql": 123})["allowed"] is False
    assert tool_validate_sql.handler({})["allowed"] is False
    assert tool_search_knowledge.handler({"query": ""})["passages"] == []
    assert tool_search_knowledge.handler({"query": "x" * 600})["passages"] == []
    assert tool_search_knowledge.handler({"query": "minimum group size"})["passages"]


def test_answer_object_enforces_its_own_shape():
    ok = Answer(status="answered", text="hi", trace=[TraceStep("input", "guardrail", "ALLOWED", "ok")])
    assert ok.to_dict()["trace"][0]["verdict"] == "ALLOWED"
    with pytest.raises(ValidationError):
        Answer(status="maybe", text="x")
    with pytest.raises(ValidationError):
        TraceStep("input", "guardrail", "GREEN", "x")
