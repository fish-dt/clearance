"""Cross-platform deployment (pure Python + boto3, no shell scripts). Stack order: data -> [knowledge] -> agents -> app."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from .prompts import ROLE_PROMPTS

PKG = Path(__file__).parent
INFRA = PKG.parent.parent / "infra"
STATE_FILE = Path(".clearance.json")
KB_HELP = """The data stack is ready. A Bedrock Knowledge Base is required before the rest can be deployed.
  1. python -m clearance kb-docs                 (uploads the three documents with their collection metadata)
  2. Create the Knowledge Base in the console (README, "Knowledge Base") and click Sync.
  3. Put KNOWLEDGE_BASE_ID=<id> in .env, run python -m clearance kb-check, then run the same deploy command again.
For a demo without a Knowledge Base only, pass --allow-local-kb (the packaged files are searched instead)."""
CAPS = ["CAPABILITY_IAM"]


def stack_name(prefix: str, kind: str) -> str:
    return f"{prefix}-{kind}"


_IGNORED_DIRS = ("__pycache__", "samples", "evals")


def source_digest(engine: str) -> str:
    """Hash of the packaged source plus the engine, so an unchanged package is never rebuilt or re-uploaded."""
    h = hashlib.sha256(engine.encode())
    for f in sorted(PKG.rglob("*")):
        if f.is_file() and not any(part in _IGNORED_DIRS for part in f.relative_to(PKG).parts) and f.suffix != ".pyc":
            h.update(f.relative_to(PKG).as_posix().encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:12]


def ensure_lambda_package(s3, bucket: str, engine: str, force: bool = False) -> str:
    """Return the S3 key of the Lambda zip, building and uploading it only when the source changed (or force=True)."""
    from botocore.exceptions import ClientError
    key = f"lambda/clearance-{engine}-{source_digest(engine)}.zip"
    if not force:
        try:
            s3.head_object(Bucket=bucket, Key=key)
            print("Lambda package is unchanged; reusing the uploaded one")
            return key
        except ClientError:
            pass
    print("building the Lambda package (downloads Linux wheels, about 20 MB for duckdb; this can take a minute) ...")
    with tempfile.TemporaryDirectory() as tmp:
        zpath = build_lambda_zip(Path(tmp), engine)
        s3.upload_file(str(zpath), bucket, key)
    return key


def build_lambda_zip(dest_dir: Path, engine: str = "duckdb") -> Path:
    """One zip for all four functions. Dependencies are fetched as Linux x86_64 wheels so this works on Windows too."""
    packages = ["sqlglot", "pydantic"] + (["duckdb"] if engine == "duckdb" else [])
    with tempfile.TemporaryDirectory() as tmp:
        build = Path(tmp)
        shutil.copytree(PKG, build / "clearance", ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "samples", "evals"))
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--target", str(build), "--platform", "manylinux2014_x86_64",
                        "--python-version", "3.12", "--implementation", "cp", "--only-binary=:all:", "--disable-pip-version-check", *packages], check=True)
        raw = dest_dir / "clearance-lambda.zip"
        with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(build.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(build).as_posix())
    digest = hashlib.sha256(raw.read_bytes()).hexdigest()[:12]
    final = dest_dir / f"clearance-lambda-{digest}.zip"
    raw.replace(final)
    return final


def delete_stack_force(cf, name: str) -> None:
    """Delete a stack; if the account denies deleting some resources, retain exactly those and finish the delete."""
    from botocore.exceptions import WaiterError
    for _ in range(3):
        status = stack_status(cf, name)
        if status is None:
            return
        retain: list[str] = []
        if status in ("DELETE_FAILED", "ROLLBACK_FAILED"):
            res = cf.list_stack_resources(StackName=name)["StackResourceSummaries"]
            retain = [r["LogicalResourceId"] for r in res if r["ResourceStatus"] == "DELETE_FAILED"]
        cf.delete_stack(StackName=name, **({"RetainResources": retain} if retain else {}))
        try:
            cf.get_waiter("stack_delete_complete").wait(StackName=name)
            return
        except WaiterError:
            continue
    raise RuntimeError(f"could not delete {name}:\n{failure_reasons(cf, name)}")


def stack_status(cf, name: str) -> str | None:
    from botocore.exceptions import ClientError
    try:
        return cf.describe_stacks(StackName=name)["Stacks"][0]["StackStatus"]
    except ClientError:
        return None


def failure_reasons(cf, name: str) -> str:
    events = cf.describe_stack_events(StackName=name)["StackEvents"]
    bad = [e for e in reversed(events) if "FAILED" in e["ResourceStatus"]]
    return "\n".join(f"  {e['LogicalResourceId']}: {e['ResourceStatus']} - {e.get('ResourceStatusReason', '')[:300]}" for e in bad)


def deploy_stack(cf, name: str, template: Path, params: dict[str, str]) -> dict[str, str]:
    from botocore.exceptions import WaiterError
    status = stack_status(cf, name)
    if status in ("ROLLBACK_FAILED", "DELETE_FAILED", "ROLLBACK_COMPLETE", "CREATE_FAILED"):  # failed first create: clean up, retry
        print(f"  {name} is in {status}; cleaning it up first")
        delete_stack_force(cf, name)
        status = None
    update = status is not None
    cs = f"cs-{int(time.time())}"
    cf.create_change_set(StackName=name, TemplateBody=template.read_text(), ChangeSetName=cs,
                         ChangeSetType="UPDATE" if update else "CREATE", Capabilities=CAPS,
                         Parameters=[{"ParameterKey": k, "ParameterValue": v} for k, v in params.items()])
    try:
        cf.get_waiter("change_set_create_complete").wait(StackName=name, ChangeSetName=cs)
    except WaiterError:
        reason = cf.describe_change_set(StackName=name, ChangeSetName=cs).get("StatusReason", "")
        cf.delete_change_set(StackName=name, ChangeSetName=cs)
        if "didn't contain changes" in reason or "No updates" in reason:
            return outputs(cf, name)
        raise RuntimeError(f"change set for {name} failed: {reason}") from None
    cf.execute_change_set(StackName=name, ChangeSetName=cs)
    try:
        cf.get_waiter("stack_update_complete" if update else "stack_create_complete").wait(StackName=name)
    except WaiterError:
        raise RuntimeError(f"{name} failed:\n{failure_reasons(cf, name)}") from None
    return outputs(cf, name)


def outputs(cf, name: str) -> dict[str, str]:
    stack = cf.describe_stacks(StackName=name)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def deploy_all(region: str, prefix: str = "clearance", with_kb: bool = False, small_model: str | None = None,
               large_model: str | None = None, engine: str = "duckdb", kb_id: str = "", force_build: bool = False,
               allow_local_kb: bool = False) -> dict[str, Any]:
    import boto3
    cf, s3 = boto3.client("cloudformation", region_name=region), boto3.client("s3", region_name=region)
    print("deploying data stack ...")
    data = deploy_stack(cf, stack_name(prefix, "data"), INFRA / "data.yaml", {"Prefix": prefix, "QueryEngine": engine})
    if not (kb_id or with_kb or allow_local_kb):
        # the data bucket now exists, so `kb-docs` can upload the documents; the next deploy completes the rest
        STATE_FILE.write_text(json.dumps({"region": region, "prefix": prefix, "engine": engine, "data": data}, indent=2))
        raise SystemExit(KB_HELP)
    print("creating Cognito user pool, client and groups (API, not CloudFormation) ...")
    identity = ensure_identity(region, prefix)
    key = ensure_lambda_package(s3, data["ArtifactsBucket"], engine, force_build)
    kb: dict[str, str] = {}
    if kb_id:  # a Knowledge Base created in the console
        account = boto3.client("sts", region_name=region).get_caller_identity()["Account"]
        kb = {"KnowledgeBaseId": kb_id, "KnowledgeBaseArn": kb_arn(region, account, kb_id)}
    elif with_kb:
        kb = deploy_stack(cf, stack_name(prefix, "knowledge"), INFRA / "optional" / "knowledge.yaml", {"Prefix": prefix})
    code = {"CodeBucket": data["ArtifactsBucket"], "CodeKey": key}
    models = {k: v for k, v in (("SmallModelId", small_model), ("LargeModelId", large_model)) if v}
    prompts = {f"{role.capitalize()}Prompt": text for role, text in ROLE_PROMPTS.items()}
    print("deploying agents stack (gateway, tool Lambdas, harnesses) ...")
    agents = deploy_stack(cf, stack_name(prefix, "agents"), INFRA / "agents.yaml",
                          {"Prefix": prefix, **code, **models, **prompts, "KnowledgeBaseId": kb.get("KnowledgeBaseId", ""),
                           "KnowledgeBaseArn": kb.get("KnowledgeBaseArn", ""),
                           "AllowLocalKb": "true" if (allow_local_kb and not kb) else "false"})
    print("deploying app stack (API, worker, guardrail) ...")
    app = deploy_stack(cf, stack_name(prefix, "app"), INFRA / "app.yaml", {
        "Prefix": prefix, **code, "UserPoolArn": identity["UserPoolArn"], "LedgerTable": data["LedgerTable"], "JobsTable": data["JobsTable"], "WorkGroup": data.get("WorkGroup", ""),
        "DataBucket": data["DataBucket"], "ResultsBucket": data["ResultsBucket"], "RouterArn": agents["RouterArn"],
        "LibrarianArn": agents["LibrarianArn"], "AnalystArn": agents["AnalystArn"], "ExplainerArn": agents["ExplainerArn"],
        "KnowledgeBaseId": kb.get("KnowledgeBaseId", ""), "AllowLocalKb": "true" if (allow_local_kb and not kb) else "false"})
    state = {"region": region, "prefix": prefix, "engine": engine, "kb_id": kb_id, "data": data, "identity": identity, "knowledge": kb, "agents": agents, "app": app}
    STATE_FILE.write_text(json.dumps(state, indent=2))
    return state


def ensure_identity(region: str, prefix: str = "clearance", idp=None) -> dict[str, str]:
    """Create the Cognito pool, client and groups with the Cognito API (idempotent, no tags, no deletes).
    Not done in CloudFormation: it tags every resource, and some sandboxes deny cognito-idp:TagResource."""
    if idp is None:
        import boto3
        idp = boto3.client("cognito-idp", region_name=region)
    name = f"{prefix}-users"
    pools = [p for page in idp.get_paginator("list_user_pools").paginate(MaxResults=60) for p in page["UserPools"]]
    pool_id = next((p["Id"] for p in pools if p["Name"] == name), None)
    if pool_id is None:
        pool_id = idp.create_user_pool(
            PoolName=name, AdminCreateUserConfig={"AllowAdminCreateUserOnly": True},
            Policies={"PasswordPolicy": {"MinimumLength": 12, "RequireLowercase": True, "RequireUppercase": True,
                                         "RequireNumbers": True, "RequireSymbols": False}})["UserPool"]["Id"]
    client_name = f"{prefix}-cli"
    clients = idp.list_user_pool_clients(UserPoolId=pool_id, MaxResults=60)["UserPoolClients"]
    client_id = next((c["ClientId"] for c in clients if c["ClientName"] == client_name), None)
    if client_id is None:
        client_id = idp.create_user_pool_client(
            UserPoolId=pool_id, ClientName=client_name, GenerateSecret=False, PreventUserExistenceErrors="ENABLED",
            ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"])["UserPoolClient"]["ClientId"]
    existing = {g["GroupName"] for g in idp.list_groups(UserPoolId=pool_id).get("Groups", [])}
    for group in ("analyst", "steward"):
        if group not in existing:
            idp.create_group(UserPoolId=pool_id, GroupName=group)
    arn = idp.describe_user_pool(UserPoolId=pool_id)["UserPool"]["Arn"]
    return {"UserPoolId": pool_id, "UserPoolArn": arn, "UserPoolClientId": client_id}


def kb_arn(region: str, account: str, kb_id: str) -> str:
    return f"arn:aws:bedrock:{region}:{account}:knowledge-base/{kb_id}"


def upload_kb_docs(region: str, bucket: str, s3=None) -> list[str]:
    """Upload each KB document under kb/<collection>/ with a .metadata.json so searches can filter by collection."""
    from .knowledge import COLLECTIONS, KB_DIR
    if s3 is None:
        import boto3
        s3 = boto3.client("s3", region_name=region)
    done = []
    for collection, fname in COLLECTIONS.items():
        key = f"kb/{collection}/{fname}"
        s3.upload_file(str(KB_DIR / fname), bucket, key)
        s3.put_object(Bucket=bucket, Key=key + ".metadata.json",
                      Body=json.dumps({"metadataAttributes": {"collection": collection}}).encode())
        done.append(f"s3://{bucket}/{key} (+ metadata collection={collection})")
    return done


def seed(state: dict[str, Any]) -> list[str]:
    """Generate the synthetic dataset, upload the SAFE file, and (if a KB exists) upload and ingest the KB documents."""
    import boto3

    from .data.generate import generate
    from .knowledge import COLLECTIONS, KB_DIR
    s3, done = boto3.client("s3", region_name=state["region"]), []
    with tempfile.TemporaryDirectory() as tmp:
        paths = generate(Path(tmp))
        s3.upload_file(str(paths["safe"]), state["data"]["DataBucket"], "safe/transactions/transactions.csv")
        done.append("uploaded safe transactions (PII zone is not uploaded or registered)")
    kb = state.get("knowledge") or {}
    if kb:
        for collection, fname in COLLECTIONS.items():
            key = f"{collection}/{fname}"
            s3.upload_file(str(KB_DIR / fname), kb["DocsBucket"], key)
            s3.put_object(Bucket=kb["DocsBucket"], Key=key + ".metadata.json",
                          Body=json.dumps({"metadataAttributes": {"collection": collection}}).encode())
        boto3.client("bedrock-agent", region_name=state["region"]).start_ingestion_job(
            knowledgeBaseId=kb["KnowledgeBaseId"], dataSourceId=kb["DataSourceId"])
        done.append("uploaded KB documents and started ingestion")
    return done


def _denied(exc: Exception) -> bool:
    return getattr(exc, "response", {}).get("Error", {}).get("Code") in ("AccessDeniedException", "NotAuthorizedException")


def create_user(state: dict[str, Any], username: str, password: str, group: str, idp=None) -> str:
    """Create (or repair) a user and add it to a group. Safe to re-run. Where setting a permanent password is denied,
    the user keeps the temporary password and the first sign-in completes the change (see client.login)."""
    from botocore.exceptions import ClientError
    if idp is None:
        import boto3
        idp = boto3.client("cognito-idp", region_name=state["region"])
    pool = state["identity"]["UserPoolId"]
    notes = []
    try:
        idp.admin_create_user(UserPoolId=pool, Username=username, MessageAction="SUPPRESS", TemporaryPassword=password)
        notes.append("created")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "UsernameExistsException":
            raise
        notes.append("already existed")
    try:
        idp.admin_set_user_password(UserPoolId=pool, Username=username, Password=password, Permanent=True)
    except ClientError as exc:
        if not _denied(exc):
            raise
        notes.append("permanent password is set at first sign-in")
    try:
        idp.admin_add_user_to_group(UserPoolId=pool, Username=username, GroupName=group)
        notes.append(f"in group {group}")
    except ClientError as exc:
        if not _denied(exc):
            raise
        notes.append(f"WARNING: not added to group {group} (denied)")
    return ", ".join(notes)


def teardown(state: dict[str, Any]) -> None:
    import boto3
    region = state["region"]
    s3, cf = boto3.resource("s3", region_name=region), boto3.client("cloudformation", region_name=region)
    buckets = [state["data"][k] for k in ("DataBucket", "ResultsBucket", "ArtifactsBucket")]
    if state.get("knowledge"):
        buckets.append(state["knowledge"]["DocsBucket"])
    for b in buckets:
        try:
            s3.Bucket(b).objects.all().delete()
        except Exception:  # noqa: BLE001 - bucket may already be gone
            pass
    try:  # deleting a pool is denied in some sandboxes; that is fine, it is free
        boto3.client("cognito-idp", region_name=region).delete_user_pool(UserPoolId=state["identity"]["UserPoolId"])
        print("deleted Cognito user pool")
    except Exception:  # noqa: BLE001
        print("kept Cognito user pool (delete not permitted or already gone)")
    for kind in ("app", "agents", "knowledge", "identity", "data"):  # 'identity' covers a legacy stack from an earlier version
        print(f"deleting {kind} stack ...")
        delete_stack_force(cf, stack_name(state["prefix"], kind))
    STATE_FILE.unlink(missing_ok=True)
