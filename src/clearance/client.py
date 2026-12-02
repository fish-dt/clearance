"""Tiny API client (standard library only): Cognito login, ask, poll."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

PERMANENT_SUFFIX = "!"  # where AdminSetUserPassword is denied, the first login sets <password>! as the permanent password


def login(client_id: str, username: str, password: str, region: str, idp=None) -> str:
    """Sign in and return an ID token. Users created by an administrator start with a temporary password and Cognito
    answers the first sign-in with a NEW_PASSWORD_REQUIRED challenge, which this completes (no admin permission needed)."""
    from botocore.exceptions import ClientError
    if idp is None:
        import boto3
        idp = boto3.client("cognito-idp", region_name=region)
    last: Exception | None = None
    for candidate in (password + PERMANENT_SUFFIX, password):
        try:
            resp = idp.initiate_auth(ClientId=client_id, AuthFlow="USER_PASSWORD_AUTH",
                                     AuthParameters={"USERNAME": username, "PASSWORD": candidate})
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "NotAuthorizedException":
                raise
            last = exc
            continue
        if "AuthenticationResult" in resp:
            return resp["AuthenticationResult"]["IdToken"]
        if resp.get("ChallengeName") == "NEW_PASSWORD_REQUIRED":
            done = idp.respond_to_auth_challenge(
                ClientId=client_id, ChallengeName="NEW_PASSWORD_REQUIRED", Session=resp["Session"],
                ChallengeResponses={"USERNAME": username, "NEW_PASSWORD": password + PERMANENT_SUFFIX})
            return done["AuthenticationResult"]["IdToken"]
        raise RuntimeError(f"unsupported sign-in challenge: {resp.get('ChallengeName')}")
    raise last  # type: ignore[misc]


class ApiClient:
    def __init__(self, api_url: str, id_token: str) -> None:
        self.base, self.token = api_url.rstrip("/"), id_token

    def _call(self, method: str, path: str, body: dict | None = None) -> dict[str, Any]:
        req = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 - https URL from our own stack output
                return json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return {"error": f"http {exc.code}", "detail": exc.read().decode()[:300]}

    def ask(self, question: str, timeout_s: float = 180, poll_s: float = 2.0) -> dict[str, Any]:
        job = self._call("POST", "/ask", {"question": question})
        if "job_id" not in job:
            return job
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            res = self._call("GET", f"/ask/{job['job_id']}")
            if res.get("status") in ("DONE", "ERROR"):
                return res
            time.sleep(poll_s)
        return {"error": "timed out waiting for the answer"}

    def audit(self, user: str | None = None) -> dict[str, Any]:
        return self._call("GET", "/audit" + (f"?user={user}" if user else ""))
