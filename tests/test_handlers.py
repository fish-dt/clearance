import json

from clearance.demo import demo_deps
from clearance.handlers import api, tool_search_knowledge, tool_validate_sql, worker
from clearance.jobs import MemoryJobs
from clearance.ledger import MemoryLedger


def ev(resource, method, user="sub-1", groups="analyst", body=None, path=None, qs=None):
    return {"resource": resource, "httpMethod": method, "body": json.dumps(body) if body is not None else None,
            "pathParameters": path, "queryStringParameters": qs,
            "requestContext": {"authorizer": {"claims": {"sub": user, "cognito:groups": groups}}}}


def test_parse_identity_handles_cognito_group_formats():
    assert api.parse_identity(ev("/x", "GET", groups="analyst"))[1] == {"analyst"}
    assert api.parse_identity(ev("/x", "GET", groups="[analyst steward]"))[1] == {"analyst", "steward"}
    assert api.parse_identity({"requestContext": {}})[0] == ""


def test_post_ask_creates_job_and_starts_worker():
    jobs, started = MemoryJobs(), []
    r = api.handler(ev("/ask", "POST", body={"question": "total spend by segment"}), jobs=jobs, start_worker=started.append)
    assert r["statusCode"] == 202 and started[0]["user"] == "sub-1" and started[0]["question"] == "total spend by segment"
    assert jobs.get(json.loads(r["body"])["job_id"])["status"] == "PENDING"


def test_identity_comes_from_claims_not_the_body():
    jobs, started = MemoryJobs(), []
    api.handler(ev("/ask", "POST", user="real", body={"question": "q", "user": "admin", "user_id": "admin"}), jobs=jobs, start_worker=started.append)
    assert started[0]["user"] == "real"


def test_bad_requests():
    jobs = MemoryJobs()
    assert api.handler(ev("/ask", "POST", body={"question": ""}), jobs=jobs)["statusCode"] == 400
    assert api.handler(ev("/ask", "POST", body={"question": "x" * 9999}), jobs=jobs)["statusCode"] == 400
    assert api.handler({"resource": "/ask", "httpMethod": "POST", "requestContext": {}}, jobs=jobs)["statusCode"] == 401


def test_job_visibility_is_per_user_with_steward_override():
    jobs = MemoryJobs()
    jobs.put("j1", "alice", "q")
    jobs.finish("j1", "DONE", {"text": "hi"})
    own = api.handler(ev("/ask/{job_id}", "GET", user="alice", path={"job_id": "j1"}), jobs=jobs)
    other = api.handler(ev("/ask/{job_id}", "GET", user="bob", path={"job_id": "j1"}), jobs=jobs)
    steward = api.handler(ev("/ask/{job_id}", "GET", user="sam", groups="steward", path={"job_id": "j1"}), jobs=jobs)
    assert own["statusCode"] == 200 and json.loads(own["body"])["result"]["text"] == "hi"
    assert other["statusCode"] == 404 and steward["statusCode"] == 200


def test_audit_requires_steward_group():
    led = MemoryLedger(5)
    led.record("alice", {"t": 1}, charge=True)
    assert api.handler(ev("/audit", "GET"), jobs=MemoryJobs(), ledger=led)["statusCode"] == 403
    r = api.handler(ev("/audit", "GET", user="sam", groups="steward", qs={"user": "alice"}), jobs=MemoryJobs(), ledger=led)
    assert r["statusCode"] == 200 and json.loads(r["body"])["valid"] is True


def test_worker_runs_pipeline_and_stores_result(tmp_path):
    jobs = MemoryJobs()
    jobs.put("j", "u", "q")
    out = worker.handler({"job_id": "j", "user": "u", "question": "total spend by segment"}, deps=demo_deps(tmp_path), jobs=jobs)
    stored = json.loads(jobs.get("j")["result_json"])
    assert out["status"] == "DONE" and stored["status"] == "answered" and stored["trace"]


def test_worker_never_leaks_exceptions():
    jobs = MemoryJobs()
    jobs.put("j", "u", "q")

    class Broken:
        policy = None
    assert worker.handler({"job_id": "j", "user": "u", "question": "q"}, deps=Broken(), jobs=jobs)["status"] == "ERROR"
    assert "AttributeError" in json.loads(jobs.get("j")["result_json"])["text"] and "Traceback" not in jobs.get("j")["result_json"]


def test_gateway_tools():
    ok = tool_validate_sql.handler({"sql": "SELECT segment, COUNT(*) FROM transactions WHERE txn_date >= DATE '2026-01-01' GROUP BY segment"})
    bad = tool_validate_sql.handler({"sql": "DROP TABLE transactions"})
    assert ok["allowed"] and not bad["allowed"] and bad["rules"] == ["R2"]
    kb = tool_search_knowledge.handler({"query": "minimum group size"})
    assert any("DU-7" in p["text"] for p in kb["passages"])
