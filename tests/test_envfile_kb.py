import json
import os

import pytest

from clearance import deploy
from clearance.envfile import load_dotenv, parse_env
from clearance.knowledge import Knowledge


def test_parse_env_handles_comments_quotes_and_export():
    text = """
# a comment
CLEARANCE_PASSWORD=Clearance#2026Demo     # trailing comment
AWS_REGION = us-east-1
export QUOTED="has spaces # not a comment"
SINGLE='abc'
EMPTY=
no_equals_line
"""
    env = parse_env(text)
    assert env["CLEARANCE_PASSWORD"] == "Clearance#2026Demo" and env["AWS_REGION"] == "us-east-1"
    assert env["QUOTED"] == "has spaces # not a comment" and env["SINGLE"] == "abc" and env["EMPTY"] == "" and "no_equals_line" not in env


def test_dotenv_never_overrides_the_real_environment(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("CL_TEST_A=from_file\nCL_TEST_B=from_file\n")
    monkeypatch.setenv("CL_TEST_A", "from_shell")
    monkeypatch.delenv("CL_TEST_B", raising=False)
    loaded = load_dotenv(f)
    assert os.environ["CL_TEST_A"] == "from_shell" and os.environ["CL_TEST_B"] == "from_file" and loaded == ["CL_TEST_B"]
    monkeypatch.delenv("CL_TEST_B", raising=False)
    assert load_dotenv(tmp_path / "missing.env") == []


def test_env_example_is_safe_and_dotenv_is_ignored_by_git():
    root = os.path.dirname(os.path.dirname(__file__))
    assert ".env" in open(os.path.join(root, ".gitignore")).read().split()
    assert "AWS_SECRET_ACCESS_KEY=" in open(os.path.join(root, ".env.example")).read()  # placeholder only


def test_kb_arn_and_docs_upload_with_collection_metadata():
    assert deploy.kb_arn("us-east-1", "123456789012", "ABCDE12345") == "arn:aws:bedrock:us-east-1:123456789012:knowledge-base/ABCDE12345"

    class S3:
        def __init__(self):
            self.files, self.puts = [], []

        def upload_file(self, path, bucket, key):
            self.files.append(key)

        def put_object(self, Bucket, Key, Body):
            self.puts.append((Key, Body))
    s3 = S3()
    out = deploy.upload_kb_docs("us-east-1", "bkt", s3=s3)
    assert len(out) == 3 and "kb/policy/data_use_policy.md" in s3.files
    assert any(k == "kb/policy/data_use_policy.md.metadata.json" and b'"collection": "policy"' in b for k, b in s3.puts)


def test_a_failing_filtered_search_is_reported_as_degraded_never_silently_retried():
    calls = []

    class Client:
        def retrieve(self, **kw):
            calls.append(kw["retrievalConfiguration"]["vectorSearchConfiguration"].get("filter") is not None)
            raise ValueError("filter not supported")
    r = Knowledge(kb_id="KB", client=Client()).search("minimum group size", collections=("policy",))
    assert r.passages == () and r.degraded == ("policy",) and calls == [True]  # one attempt, with the filter, no fallback


def test_a_deployed_knowledge_object_requires_a_kb_or_an_explicit_opt_in(monkeypatch):
    from clearance.knowledge import KnowledgeConfigError
    monkeypatch.delenv("KNOWLEDGE_BASE_ID", raising=False)
    monkeypatch.delenv("KB_ALLOW_LOCAL", raising=False)
    with pytest.raises(KnowledgeConfigError):
        Knowledge.from_env({})
    assert Knowledge.from_env({"KNOWLEDGE_BASE_ID": "KB9"}).kb_id == "KB9"
    assert Knowledge.from_env({"KB_ALLOW_LOCAL": "true"}).offline is True
    assert Knowledge.from_env({"KB_ALLOW_LOCAL": "false"} | {"KNOWLEDGE_BASE_ID": "K"}).offline is False
    from clearance.knowledge import COLLECTIONS
    r = Knowledge().search("x")  # constructed with nothing: nothing is silently answered from local files
    assert r.passages == () and set(r.degraded) == set(COLLECTIONS)


def test_search_tool_reports_a_missing_kb_instead_of_answering_from_local_files(monkeypatch):
    from clearance.handlers import tool_search_knowledge
    monkeypatch.delenv("KB_ALLOW_LOCAL", raising=False)
    assert tool_search_knowledge.handler({"query": "minimum group size"})["error"] == "knowledge base is not configured"


def test_kb_check_verifies_every_collection_with_its_filter():
    from clearance.knowledge import kb_check

    class Client:
        def retrieve(self, **kw):
            value = kw["retrievalConfiguration"]["vectorSearchConfiguration"]["filter"]["equals"]["value"]
            if value == "metrics":
                return {"retrievalResults": []}
            return {"retrievalResults": [{"content": {"text": f"hit {value}"}, "score": 0.7}]}
    rows = {r["collection"]: r for r in kb_check("KB", client=Client())}
    assert rows["dictionary"]["ok"] and rows["policy"]["ok"] and not rows["metrics"]["ok"] and rows["metrics"]["passages"] == 0


def test_dotenv_is_loaded_before_argument_defaults_are_read(tmp_path, monkeypatch):
    """Regression: deploy ignored KNOWLEDGE_BASE_ID and AWS_REGION from .env because the file was loaded after the parser was built."""
    (tmp_path / ".env").write_text("KNOWLEDGE_BASE_ID=KB123\nAWS_REGION=eu-west-1\n")
    monkeypatch.chdir(tmp_path)
    for key in ("KNOWLEDGE_BASE_ID", "AWS_REGION"):
        monkeypatch.setenv(key, "x")  # lets monkeypatch restore the original state afterwards
        monkeypatch.delenv(key)
    seen = {}
    monkeypatch.setattr("clearance.deploy.deploy_all", lambda *a, **k: seen.update(args=a) or {"region": "r", "app": {"ApiUrl": "u"}, "identity": {"UserPoolId": "p"}})
    from clearance.cli import main
    main(["deploy"])
    assert seen["args"][0] == "eu-west-1" and seen["args"][6] == "KB123"


def test_kb_id_resolution_order_flag_then_env_then_saved_state(tmp_path, monkeypatch):
    from clearance.cli import resolve_kb_id
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KNOWLEDGE_BASE_ID", "x")
    monkeypatch.delenv("KNOWLEDGE_BASE_ID")
    assert resolve_kb_id() == ""
    (tmp_path / ".clearance.json").write_text(json.dumps({"kb_id": "SAVED1"}))
    assert resolve_kb_id() == "SAVED1"                      # remembered from the last deploy
    monkeypatch.setenv("KNOWLEDGE_BASE_ID", "ENV2")
    assert resolve_kb_id() == "ENV2"                        # .env or shell beats the saved id
    assert resolve_kb_id("FLAG3") == "FLAG3"                # an explicit flag beats both
    (tmp_path / ".clearance.json").write_text("not json")
    monkeypatch.delenv("KNOWLEDGE_BASE_ID")
    assert resolve_kb_id() == ""                            # a corrupt state file is ignored, not fatal
