import types
from pathlib import Path

import pytest

from clearance import deploy
from clearance.executors import S3DuckExecutor
from clearance.preflight import PROBES, run_doctor
from clearance.query_service import run_governed
from clearance.sql_gate import evaluate_sql

W = "WHERE txn_date >= DATE '2026-01-01'"


class FakeS3:
    def __init__(self, src):
        self.src, self.downloads = src, 0

    def download_file(self, bucket, key, dest):
        self.downloads += 1
        Path(dest).write_bytes(Path(self.src).read_bytes())


def test_s3_duck_engine_loads_once_and_runs_governed_queries(data, policy):
    s3 = FakeS3(data["safe"])
    engine = S3DuckExecutor("bucket", "safe/transactions/transactions.csv", s3=s3)
    d = evaluate_sql(f"SELECT segment, SUM(amount) AS t FROM transactions {W} GROUP BY segment", policy)
    r = run_governed(d, policy, engine)
    run_governed(d, policy, engine)
    assert s3.downloads == 1 and r.bytes_scanned > 100_000 and {x["segment"] for x in r.rows} >= {"retail", "premium"}


RESPONSES = {"TableNames": [], "harnesses": [], "UserPool": {"Id": "p"}, "UserPools": [], "functions": [], "guardrailId": "g",
             "id": "r", "knowledgeBaseSummaries": []}


def test_doctor_reports_each_failure_without_stopping():
    class Denied(Exception):
        response = {"Error": {"Code": "AccessDenied"}}

    class Client:
        def __init__(self, svc):
            self.svc = svc

        def __getattr__(self, name):
            if name == "get_waiter":
                return lambda *a, **k: types.SimpleNamespace(wait=lambda **kw: None)

            def call(*a, **k):
                if self.svc == "glue":
                    raise Denied("An error occurred (AccessDeniedException) when calling the CreateDatabase operation: denied")
                return RESPONSES
            return call
    results = run_doctor("us-east-1", make_client=lambda svc: Client(svc))
    by_name = {n: (status, d) for n, status, d in results}
    assert len(results) == len(PROBES) and by_name["Glue create database (Athena only)"][0] == "SKIP"  # optional, so not a FAIL
    assert "on CreateDatabase" in by_name["Glue create database (Athena only)"][1] and "DuckDB" in by_name["Glue create database (Athena only)"][1]
    assert by_name["S3 create bucket"][0] == "OK"
    assert "CreateDatabase" not in by_name["S3 create bucket"][1]


def test_a_missing_required_capability_is_a_fail_and_a_nonzero_exit():
    class Denied(Exception):
        response = {"Error": {"Code": "AccessDeniedException"}}

    class Client:
        def __init__(self, svc):
            self.svc = svc

        def __getattr__(self, name):
            if name == "get_waiter":
                return lambda *a, **k: types.SimpleNamespace(wait=lambda **kw: None)

            def call(*a, **k):
                if self.svc == "iam":
                    raise Denied("An error occurred (AccessDeniedException) when calling the CreateRole operation: denied")
                return RESPONSES
            return call
    results = run_doctor("us-east-1", make_client=lambda svc: Client(svc))
    assert [n for n, s, _ in results if s == "FAIL"] == ["IAM create role"]


def test_data_template_makes_glue_and_athena_optional():
    text = (Path(deploy.INFRA) / "data.yaml").read_text()
    assert "QueryEngine" in text and text.count("Condition: UseAthena") >= 4
    app = (Path(deploy.INFRA) / "app.yaml").read_text()
    assert "QUERY_ENGINE" in app and "DATA_KEY" in app


def test_deploy_cleans_a_stuck_stack_before_creating(tmp_path, monkeypatch):
    cleaned = []
    monkeypatch.setattr(deploy, "delete_stack_force", lambda cf, name: cleaned.append(name))

    class CF:
        def describe_stacks(self, StackName):
            return {"Stacks": [{"StackStatus": "ROLLBACK_FAILED"}]}

        def create_change_set(self, **kw):
            assert kw["ChangeSetType"] == "CREATE"  # treated as a fresh create after cleanup
            raise RuntimeError("stop here")
    t = tmp_path / "t.yaml"
    t.write_text("x")
    with pytest.raises(RuntimeError, match="stop here"):
        deploy.deploy_stack(CF(), "stuck-stack", t, {})
    assert cleaned == ["stuck-stack"]


def test_failure_reasons_lists_the_failing_resource():
    class CF:
        def describe_stack_events(self, StackName):
            return {"StackEvents": [{"LogicalResourceId": "Database", "ResourceStatus": "CREATE_FAILED", "ResourceStatusReason": "glue:CreateDatabase denied"},
                                    {"LogicalResourceId": "Bucket", "ResourceStatus": "CREATE_COMPLETE"}]}
    out = deploy.failure_reasons(CF(), "s")
    assert "Database" in out and "glue:CreateDatabase denied" in out and "Bucket" not in out
