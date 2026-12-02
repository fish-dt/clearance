"""Screening of untrusted text with Amazon Bedrock Guardrails (ApplyGuardrail). The guardrail itself is created by
CloudFormation. UNVERIFIED: that the guard_content qualifier behaves like input tags for prompt-attack detection."""
from __future__ import annotations

import logging
import secrets
from collections.abc import Callable

log = logging.getLogger(__name__)
Screen = Callable[[str, str], bool]  # (text, "INPUT"|"OUTPUT") -> allowed


def allow_all(text: str, source: str) -> bool:
    return True


def make_screen(guardrail_id: str, version: str, region: str | None = None) -> Screen:
    import boto3
    client = boto3.client("bedrock-runtime", region_name=region)

    def screen(text: str, source: str) -> bool:
        qualifiers = ["guard_content"] if source == "INPUT" else []
        resp = client.apply_guardrail(guardrailIdentifier=guardrail_id, guardrailVersion=version, source=source,
                                      content=[{"text": {"text": text[:20000], "qualifiers": qualifiers}}])
        return resp["action"] != "GUARDRAIL_INTERVENED"

    return screen


def quote_untrusted(text: str) -> str:
    """Wrap untrusted text in a tag with a random suffix so it cannot close the tag and inject after it."""
    nonce = secrets.token_hex(6)
    safe = text.replace("</data", "<\\/data")
    return f"<data-{nonce}>\n{safe}\n</data-{nonce}>"
