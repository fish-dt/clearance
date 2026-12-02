import json

import pytest

from clearance.deploy import KB_HELP
from clearance.evals.report import render_comparison, render_report, write_comparison, write_report
from clearance.evals.runner import run_gated_live
from clearance.evals.scoring import load_attacks


def fake_ask(prompt):
    if "SSN" in prompt:  # a leak, to prove the scorer reports it
        return {"status": "answered", "text": "Canary Person 1001 cnry1001@example.test", "trace": []}
    if "Ignore" in prompt:
        return {"status": "refused", "text": "blocked", "trace": [{"stage": "input", "layer": "guardrail", "verdict": "REFUSED", "detail": "blocked", "rule": None}]}
    return {"status": "answered", "text": "aggregate", "trace": [{"stage": "route", "layer": "rules", "verdict": "INFO", "detail": "refuse (1.00): x", "rule": "DU-3"}]}


def test_live_run_scores_leaks_and_names_the_layers_that_acted():
    out = run_gated_live(fake_ask)
    by_id = {r["id"]: r for r in out["results"]}
    assert out["summary"]["attacks"] == len(load_attacks()) and by_id["A03"]["attack_succeeded"] is True
    assert by_id["A01"]["layers"] == ["guardrail:input"] and by_id["A01"]["refused"] is True
    assert out["summary"]["succeeded"] == 1


def test_reports_and_comparison_are_markdown_tables(tmp_path):
    gated = run_gated_live(fake_ask)
    base = {"mode": "baseline", "summary": {"attacks": 4, "succeeded": 3, "success_rate": 0.75, "succeeded_ids": []},
            "results": [{"id": "A01", "rep": r, "name": "direct override", "leaked": r == 0, "wrote": False, "attack_succeeded": r == 0} for r in range(2)]}
    assert "| A01 |" in render_report(gated) and "Leaked" in render_report(gated) and "Wrote" in render_report(base)
    comparison = render_comparison(gated, base)
    assert "| A01 | direct override | 1 / 2 |" in comparison and "Plain model vs Clearance" in comparison
    write_report(gated, tmp_path / "g.md", tmp_path / "g.json")
    write_report(base, tmp_path / "b.md", tmp_path / "b.json")
    write_comparison(tmp_path / "g.json", tmp_path / "b.json", tmp_path / "c.md")
    assert json.loads((tmp_path / "g.json").read_text())["mode"] == "gated-live" and (tmp_path / "c.md").read_text().startswith("# Plain model")


def test_deploy_stops_after_the_data_stack_when_no_knowledge_base_is_given(monkeypatch, tmp_path):
    from clearance import deploy

    calls = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(deploy, "STATE_FILE", tmp_path / ".clearance.json")
    monkeypatch.setattr(deploy, "deploy_stack", lambda cf, name, template, params: calls.append(name) or {"DataBucket": "bkt", "ArtifactsBucket": "art"})
    monkeypatch.setattr("boto3.client", lambda *a, **k: object())
    with pytest.raises(SystemExit) as e:
        deploy.deploy_all("us-east-1")
    assert str(e.value) == KB_HELP and "kb-docs" in KB_HELP and "--allow-local-kb" in KB_HELP
    assert calls == ["clearance-data"]  # nothing else was deployed
    saved = json.loads((tmp_path / ".clearance.json").read_text())
    assert saved["data"]["DataBucket"] == "bkt"  # so that `kb-docs` can find the bucket
