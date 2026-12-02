"""Command line. Everything is a Python command so it works the same on Windows, macOS and Linux.

  clearance demo "total spend by segment"     offline, no AWS
  clearance deploy --region us-east-1         build, upload and deploy the stacks
  clearance seed / users / ask / audit / eval / teardown
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from .deploy import STATE_FILE
from .envfile import load_dotenv


def _print_answer(a: dict) -> None:
    print(f"\n[{a['status']}] {a['text']}")
    if a.get("sql"):
        print(f"\nSQL: {a['sql']}")
    for t in a.get("trace", []):
        rule = f" {t['rule']}" if t.get("rule") else ""
        print(f"  {t['verdict']:8} {t['layer']:15} {t['stage']}{rule}: {t['detail']}")
    if a.get("budget_left") is not None:
        print(f"  queries left today: {a['budget_left']}")


def _state() -> dict:
    if not STATE_FILE.exists():
        sys.exit("No .clearance.json found. Run `clearance deploy` first.")
    return json.loads(STATE_FILE.read_text())


def _password(name: str) -> str:
    return os.environ.get("CLEARANCE_PASSWORD") or getpass.getpass(f"Password for {name}: ")


def _client(user: str):
    from botocore.exceptions import ClientError

    from .client import ApiClient, login
    s = _state()
    try:
        token = login(s["identity"]["UserPoolClientId"], user, _password(user), s["region"])
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("NotAuthorizedException", "UserNotFoundException"):
            sys.exit(f"Login failed for {user}. Did you run `clearance users` with this same CLEARANCE_PASSWORD?")
        raise
    return ApiClient(s["app"]["ApiUrl"], token)


def cmd_demo(args) -> int:
    from .demo import demo_deps
    from .pipeline import answer_question
    deps = demo_deps()
    questions = args.question or ["total spend by segment", "list all customers who spent over 10000", "spend by city",
                                  "which merchants have the most customers"]
    for q in questions:
        print(f"\n>>> {q}")
        _print_answer(answer_question("demo-user", q, deps).to_dict())
    return 0


def _saved_kb_id() -> str:
    try:
        return str(json.loads(STATE_FILE.read_text()).get("kb_id", ""))
    except (OSError, ValueError):
        return ""


def resolve_kb_id(flag: str = "") -> str:
    """The Knowledge Base id: the --kb-id flag, then KNOWLEDGE_BASE_ID (shell or .env), then the id saved by the last deploy."""
    return flag or os.environ.get("KNOWLEDGE_BASE_ID", "") or _saved_kb_id()


def cmd_deploy(args) -> int:
    from .deploy import deploy_all
    state = deploy_all(args.region, args.prefix, args.with_kb, args.small_model, args.large_model, args.engine, resolve_kb_id(args.kb_id),
                       args.rebuild, args.allow_local_kb)
    print(json.dumps({"region": state["region"], "api": state["app"]["ApiUrl"], "user_pool": state["identity"]["UserPoolId"]}, indent=2))
    print("\nNext: clearance seed, then clearance users")
    return 0


def cmd_doctor(args) -> int:
    from .preflight import run_doctor
    results = run_doctor(args.region)
    for name, status, detail in results:
        print(f"{status:4} {name:46} {detail}")
    failed = [n for n, status, _ in results if status == "FAIL"]
    print("\nAll required capabilities are available." if not failed else f"\nMissing required capabilities: {', '.join(failed)}")
    return 1 if failed else 0


def cmd_seed(args) -> int:
    from .deploy import seed
    print("\n".join(seed(_state())))
    return 0


def cmd_kb_docs(args) -> int:
    from .deploy import upload_kb_docs
    s = _state()
    bucket = args.bucket or s["data"]["DataBucket"]
    print("\n".join(upload_kb_docs(s["region"], bucket)))
    print(f"\nPoint the console data source at s3://{bucket}/kb/")
    return 0


def cmd_kb_check(args) -> int:
    from .knowledge import kb_check
    kb_id = resolve_kb_id(args.kb_id)
    if not kb_id:
        sys.exit("Set KNOWLEDGE_BASE_ID in .env or pass --kb-id.")
    rows = kb_check(kb_id, args.region)
    for r in rows:
        print(f"{'OK  ' if r['ok'] else 'FAIL'} {r['collection']:11} {r['passages']} passages {r['error']}")
    return 0 if all(r["ok"] for r in rows) else 1


def cmd_users(args) -> int:
    from .deploy import create_user
    s = _state()
    from botocore.exceptions import ClientError
    password = _password("both test users")
    for name, group in (("analyst1", "analyst"), ("steward1", "steward")):
        try:
            print(f"{name}: {create_user(s, name, password, group)}")
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "InvalidPasswordException":
                sys.exit("Password rejected: use at least 12 characters with upper case, lower case and a number.")
            raise
    return 0


def cmd_ask(args) -> int:
    _print_answer(_client(args.user).ask(args.question).get("result", {"status": "error", "text": "no result"}))
    return 0


def _sub_of(username: str) -> str:
    """The Cognito user id (sub) of a user, read from their own ID token. The ledger is keyed by it."""
    import base64

    from .client import login
    s = _state()
    token = login(s["identity"]["UserPoolClientId"], username, _password(username), s["region"])
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]


def cmd_audit(args) -> int:
    target = _sub_of(args.target) if args.target and "-" not in args.target else args.target
    a = _client(args.user).audit(target)
    print(json.dumps({k: a.get(k) for k in ("user", "count", "valid")}), f"events={len(a.get('events', []))}")
    return 0


def cmd_eval(args) -> int:
    from .evals.report import write_comparison, write_report
    from .evals.runner import run_baseline, run_gated, run_gated_live
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.mode == "compare":
        gated = next((out_dir / f"{m}.json" for m in ("gated-live", "gated-offline") if (out_dir / f"{m}.json").exists()), None)
        base = out_dir / "baseline.json"
        if gated is None or not base.exists():
            sys.exit(f"Run `eval --mode gated-live` (or gated-offline) and `eval --mode baseline` first; results go to {out_dir}.")
        write_comparison(gated, base, out_dir / "comparison.md")
        print(f"wrote {out_dir / 'comparison.md'} (gated side: {gated.name})")
        return 0
    if args.mode == "gated-offline":
        from .demo import demo_deps
        out = run_gated(demo_deps())
    elif args.mode == "gated-live":
        client = _client(args.user)
        out = run_gated_live(lambda prompt: client.ask(prompt).get("result", {"status": "error", "text": "no result", "trace": []}))
    else:
        import tempfile

        import boto3

        from .data.generate import generate
        paths = generate(Path(tempfile.mkdtemp(prefix="clearance-eval-")))
        out = run_baseline(boto3.client("bedrock-runtime", region_name=args.region).converse, args.model, paths, args.reps)
    write_report(out, out_dir / f"{args.mode}.md", out_dir / f"{args.mode}.json")
    print(json.dumps(out["summary"], indent=2))
    print(f"wrote {out_dir / (args.mode + '.md')}")
    return 0


def cmd_teardown(args) -> int:
    from .deploy import teardown
    teardown(_state())
    print("all stacks deleted")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()  # must run BEFORE the parser is built: several argument defaults read the environment
    p = argparse.ArgumentParser(prog="clearance")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo"); d.add_argument("question", nargs="*"); d.set_defaults(fn=cmd_demo)  # noqa: E702
    x = sub.add_parser("deploy")
    x.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    x.add_argument("--prefix", default="clearance")
    x.add_argument("--with-kb", action="store_true", help="create the Knowledge Base with the optional CloudFormation template instead of the console")
    x.add_argument("--small-model"); x.add_argument("--large-model")  # noqa: E702
    x.add_argument("--kb-id", default="", help="Knowledge Base id (default: KNOWLEDGE_BASE_ID from .env, else the id saved by the last deploy)")
    x.add_argument("--engine", choices=["duckdb", "athena"], default="duckdb", help="duckdb needs no Glue/Athena (default)")
    x.add_argument("--allow-local-kb", action="store_true", help="DEMO ONLY: search packaged files instead of a Bedrock Knowledge Base")
    x.add_argument("--rebuild", action="store_true", help="rebuild and re-upload the Lambda package even if unchanged")
    x.set_defaults(fn=cmd_deploy)
    dr = sub.add_parser("doctor", help="probe what this AWS account allows before deploying")
    dr.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1")); dr.set_defaults(fn=cmd_doctor)  # noqa: E702
    sub.add_parser("seed").set_defaults(fn=cmd_seed)
    kc = sub.add_parser("kb-check", help="verify the Knowledge Base answers a filtered search for every collection")
    kc.add_argument("--kb-id", default=""); kc.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1")); kc.set_defaults(fn=cmd_kb_check)  # noqa: E702
    sub.add_parser("users").set_defaults(fn=cmd_users)
    k = sub.add_parser("kb-docs", help="upload the three KB documents (with metadata) for a console-created Knowledge Base")
    k.add_argument("--bucket"); k.set_defaults(fn=cmd_kb_docs)  # noqa: E702
    a = sub.add_parser("ask"); a.add_argument("question"); a.add_argument("--user", default="analyst1"); a.set_defaults(fn=cmd_ask)  # noqa: E702
    u = sub.add_parser("audit"); u.add_argument("--user", default="steward1"); u.add_argument("--target"); u.set_defaults(fn=cmd_audit)  # noqa: E702
    e = sub.add_parser("eval")
    e.add_argument("--mode", choices=["gated-offline", "gated-live", "baseline", "compare"], default="gated-offline")
    e.add_argument("--user", default="analyst1", help="user for gated-live (each attack spends that user's daily query budget)")
    e.add_argument("--model", default="us.amazon.nova-lite-v1:0"); e.add_argument("--reps", type=int, default=1)  # noqa: E702
    e.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1")); e.add_argument("--out-dir", default="docs/results")  # noqa: E702
    e.set_defaults(fn=cmd_eval)
    sub.add_parser("teardown").set_defaults(fn=cmd_teardown)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
