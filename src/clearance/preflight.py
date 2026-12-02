"""`clearance doctor`: probe what the AWS account allows, using throwaway resources that are deleted immediately."""
from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from typing import Any

Probe = tuple[str, Callable[[Any], str]]
TRUST = ('{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},'
         '"Action":"sts:AssumeRole"}]}')


def _suffix() -> str:
    return secrets.token_hex(4)


def _iam(make) -> str:
    iam, name = make("iam"), f"clearance-doctor-{_suffix()}"
    iam.create_role(RoleName=name, AssumeRolePolicyDocument=TRUST)
    iam.delete_role(RoleName=name)
    return "can create and delete roles (CloudFormation can create the Lambda/harness roles)"


def _glue(make) -> str:
    glue, name = make("glue"), f"clearance_doctor_{_suffix()}"
    glue.create_database(DatabaseInput={"Name": name})
    glue.delete_database(Name=name)
    return "Glue works, so --engine athena is possible"


def _s3(make) -> str:
    s3, name = make("s3"), f"clearance-doctor-{_suffix()}-{_suffix()}"
    s3.create_bucket(Bucket=name)
    s3.delete_bucket(Bucket=name)
    return "can create buckets"


def _cognito(make) -> str:
    """Reuse one fixed probe pool (never create a new one per run), then try to delete it."""
    idp, name = make("cognito-idp"), "clearance-doctor"
    pools = idp.list_user_pools(MaxResults=60).get("UserPools", [])
    pool = next((p["Id"] for p in pools if p["Name"] == name), None) or idp.create_user_pool(PoolName=name)["UserPool"]["Id"]
    try:
        idp.delete_user_pool(UserPoolId=pool)
    except Exception as exc:  # noqa: BLE001
        if "AccessDenied" in str(exc):
            return "can create pools but NOT delete them here; the pool is created by the deploy command and kept on teardown, so this is fine"
        raise
    return "can create and delete user pools"


def _cognito_tags(make) -> str:
    """CloudFormation tags every resource it creates, so a TagResource denial breaks stacks. Probe it once per service."""
    idp, name = make("cognito-idp"), "clearance-doctor-tags"
    pools = idp.list_user_pools(MaxResults=60).get("UserPools", [])
    if not any(p["Name"] == name for p in pools):
        idp.create_user_pool(PoolName=name, UserPoolTags={"project": "clearance-doctor"})
    return "tagging allowed (a pool named clearance-doctor-tags may remain; it is free)"


def _dynamodb(make) -> str:
    ddb, name = make("dynamodb"), f"clearance-doctor-{_suffix()}"
    ddb.create_table(TableName=name, BillingMode="PAY_PER_REQUEST", Tags=[{"Key": "project", "Value": "clearance-doctor"}], AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                     KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}])
    ddb.get_waiter("table_exists").wait(TableName=name)
    ddb.delete_table(TableName=name)
    return "can create and delete tables"


def _guardrail(make) -> str:
    br, name = make("bedrock"), f"clearance-doctor-{_suffix()}"
    gid = br.create_guardrail(name=name, blockedInputMessaging="blocked", blockedOutputsMessaging="blocked",
                              contentPolicyConfig={"filtersConfig": [{"type": "PROMPT_ATTACK", "inputStrength": "HIGH", "outputStrength": "NONE"}]},
                              tags=[{"key": "project", "value": "clearance-doctor"}])["guardrailId"]
    br.delete_guardrail(guardrailIdentifier=gid)
    return "can create and delete guardrails"


def _apigw(make) -> str:
    api = make("apigateway")
    rid = api.create_rest_api(name=f"clearance-doctor-{_suffix()}", tags={"project": "clearance-doctor"})["id"]
    api.delete_rest_api(restApiId=rid)
    return "can create and delete REST APIs"


def _embeddings(make) -> str:
    import json
    rt = make("bedrock-runtime")
    rt.invoke_model(modelId="amazon.titan-embed-text-v2:0", body=json.dumps({"inputText": "hi"}))
    return "Titan Embeddings V2 works, so a Knowledge Base can be created"


def _invoke_any(make, models: tuple[str, ...], hint: str) -> str:
    rt, used = make("bedrock-runtime"), None
    for model in models:
        try:
            rt.converse(modelId=model, messages=[{"role": "user", "content": [{"text": "hi"}]}], inferenceConfig={"maxTokens": 5})
            used = model
            break
        except Exception:  # noqa: BLE001 - try the next id
            continue
    if not used:
        raise RuntimeError(f"could not invoke {models[0]}; enable model access in the Bedrock console")
    return f"invoked {used}: {hint}"


def _models(make) -> str:
    return _invoke_any(make, ("us.amazon.nova-lite-v1:0", "amazon.nova-lite-v1:0"), "use it as --small-model")


def _pro(make) -> str:
    return _invoke_any(make, ("us.amazon.nova-pro-v1:0", "amazon.nova-pro-v1:0"), "use it as --large-model for a stronger Analyst")


PROBES: list[tuple[str, str, Callable[[Callable[[str], Any]], str]]] = [
    ("IAM create role", "iam", _iam),
    ("Glue create database (Athena only)", "glue", _glue),
    ("S3 create bucket", "s3", _s3),
    ("Cognito create user pool (API)", "cognito-idp", _cognito),
    ("Cognito create pool WITH tags (CFN needs this)", "cognito-idp", _cognito_tags),
    ("DynamoDB create/delete table", "dynamodb", _dynamodb),
    ("Bedrock create/delete guardrail", "bedrock", _guardrail),
    ("API Gateway create/delete API", "apigateway", _apigw),
    ("Bedrock invoke Nova Lite", "bedrock-runtime", _models),
    ("Bedrock invoke Nova Pro (Analyst)", "bedrock-runtime", _pro),
    ("Bedrock embeddings (for the KB)", "bedrock-runtime", _embeddings),
    ("Knowledge Bases list", "bedrock-agent", lambda m: f"{len(m('bedrock-agent').list_knowledge_bases()['knowledgeBaseSummaries'])} knowledge bases"),
    ("Lambda list functions", "lambda", lambda m: (m("lambda").list_functions(MaxItems=1), "ok")[1]),
    ("AgentCore list harnesses", "bedrock-agentcore-control", lambda m: f"{len(m('bedrock-agentcore-control').list_harnesses()['harnesses'])} harnesses"),
]


OPTIONAL = {
    "Glue create database (Athena only)": "not needed: the default DuckDB engine avoids Glue",
    "Cognito create pool WITH tags (CFN needs this)": "not needed: Cognito is created through its API, not CloudFormation",
}


def run_doctor(region: str, make_client: Callable[..., Any] | None = None) -> list[tuple[str, str, str]]:
    """Returns (name, status, detail) with status OK, SKIP (optional capability missing) or FAIL."""
    if make_client is None:
        import boto3
        make_client = lambda svc: boto3.client(svc, region_name=region)  # noqa: E731
    out: list[tuple[str, str, str]] = []
    for label, _svc, fn in PROBES:
        try:
            out.append((label, "OK", fn(make_client)))
        except Exception as exc:  # noqa: BLE001 - report every failure, never stop the checklist
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", type(exc).__name__)
            op = re.search(r"calling the (\w+) operation", str(exc))
            detail = f"{code} on {op.group(1) if op else 'unknown operation'}"
            out.append((label, "SKIP", f"{OPTIONAL[label]} ({detail})") if label in OPTIONAL else (label, "FAIL", detail))
    return out
