"""Agent runtimes. Each role is its own AgentCore harness (created by CloudFormation); the worker calls them in a fixed order."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from enum import Enum
from typing import Protocol


class Role(str, Enum):
    ROUTER = "router"
    LIBRARIAN = "librarian"
    ANALYST = "analyst"
    EXPLAINER = "explainer"


class AgentError(RuntimeError):
    pass


class AgentRuntime(Protocol):
    def invoke(self, role: Role, prompt: str, session_key: str) -> str: ...


def session_id(session_key: str, role: Role) -> str:
    """AgentCore requires runtime session ids of at least 33 characters. A sha256 hex digest is 64."""
    return hashlib.sha256(f"{session_key}:{role.value}".encode()).hexdigest()


_REASONING = re.compile(r"<thinking>.*?(</thinking>|$)", re.S | re.I)


def strip_reasoning(text: str) -> str:
    """Some models print their reasoning in <thinking> tags. It is never part of an answer."""
    return _REASONING.sub("", text).strip()


class HarnessRuntime:
    def __init__(self, harness_arns: Mapping[Role, str], region: str | None = None, client=None) -> None:
        if client is None:
            import boto3
            client = boto3.client("bedrock-agentcore", region_name=region)
        self.client, self.arns = client, dict(harness_arns)

    def invoke(self, role: Role, prompt: str, session_key: str) -> str:
        resp = self.client.invoke_harness(
            harnessArn=self.arns[role], runtimeSessionId=session_id(session_key, role),
            messages=[{"role": "user", "content": [{"text": prompt}]}])
        text: list[str] = []
        for event in resp["stream"]:
            if "contentBlockDelta" in event:
                delta = event["contentBlockDelta"].get("delta", {})
                if "text" in delta:
                    text.append(delta["text"])
            elif "runtimeClientError" in event:
                raise AgentError(str(event["runtimeClientError"].get("message", "runtime error"))[:300])
            elif "messageStop" in event:
                reason = event["messageStop"].get("stopReason")
                if reason in ("max_iterations_exceeded", "timeout_exceeded", "max_output_tokens_exceeded", "hook_stopped"):
                    raise AgentError(f"agent stopped: {reason}")
        return strip_reasoning("".join(text))


class ScriptedRuntime:
    """Deterministic stand-in for tests and the offline demo. Each role is a function (prompt) -> text."""

    def __init__(self, **handlers: Callable[[str], str]) -> None:
        self.handlers = {Role(k): v for k, v in handlers.items()}
        self.calls: list[tuple[Role, str]] = []

    def invoke(self, role: Role, prompt: str, session_key: str) -> str:
        self.calls.append((role, prompt))
        if role not in self.handlers:
            raise AgentError(f"no scripted handler for {role.value}")
        return self.handlers[role](prompt)

    def count(self, role: Role) -> int:
        return sum(1 for r, _ in self.calls if r is role)
