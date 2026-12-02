"""API Gateway (REST, Cognito authorizer) entry point: POST /ask, GET /ask/{job_id}, GET /audit.
The verified Cognito identity is read from the authorizer claims and never from the request body."""
from __future__ import annotations

import json
import os
import re
import uuid
from typing import Any

from pydantic import ValidationError

from ..schemas import AskRequest
from . import common

STEWARD = "steward"


def _resp(code: int, body: dict[str, Any]) -> dict[str, Any]:
    return {"statusCode": code, "headers": {"Content-Type": "application/json"}, "body": json.dumps(body, default=str)}


def parse_identity(event: dict[str, Any]) -> tuple[str, set[str]]:
    claims = (event.get("requestContext", {}).get("authorizer") or {}).get("claims") or {}
    groups = claims.get("cognito:groups", "")
    names = set(re.findall(r"[A-Za-z0-9_-]+", groups if isinstance(groups, str) else " ".join(groups)))
    return str(claims.get("sub", "")), names


def _start_worker(payload: dict[str, Any]) -> None:
    import boto3
    boto3.client("lambda").invoke(FunctionName=os.environ["WORKER_FUNCTION"], InvocationType="Event",
                                  Payload=json.dumps(payload).encode())


def handler(event: dict[str, Any], context: Any = None, start_worker=_start_worker, jobs=None, ledger=None) -> dict[str, Any]:
    user, groups = parse_identity(event)
    if not user:
        return _resp(401, {"error": "unauthenticated"})
    jobs = jobs or common.jobs()
    resource, method = event.get("resource", ""), event.get("httpMethod", "")

    if resource == "/ask" and method == "POST":
        try:
            question = AskRequest.model_validate_json(event.get("body") or "{}").question
        except ValidationError:
            return _resp(400, {"error": "body must be JSON with a non-empty 'question' string"})
        if len(question) > common.policy().max_question_chars:
            return _resp(400, {"error": f"question must be 1-{common.policy().max_question_chars} characters"})
        job_id = uuid.uuid4().hex
        jobs.put(job_id, user, question)
        start_worker({"job_id": job_id, "user": user, "question": question})
        return _resp(202, {"job_id": job_id, "status": "PENDING"})

    if resource == "/ask/{job_id}" and method == "GET":
        job = jobs.get((event.get("pathParameters") or {}).get("job_id", ""))
        if not job or (job["user"] != user and STEWARD not in groups):
            return _resp(404, {"error": "not found"})
        body: dict[str, Any] = {"job_id": job["job_id"], "status": job["status"]}
        if job.get("result_json"):
            body["result"] = json.loads(job["result_json"])
        return _resp(200, body)

    if resource == "/audit" and method == "GET":
        if STEWARD not in groups:
            return _resp(403, {"error": "stewards only"})
        q = event.get("queryStringParameters") or {}
        return _resp(200, (ledger or common.ledger()).audit(q.get("user") or user, q.get("day")))

    return _resp(404, {"error": "not found"})
