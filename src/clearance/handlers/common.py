"""Dependency wiring for Lambda handlers. All configuration comes from environment variables set by CloudFormation."""
from __future__ import annotations

import os
from functools import lru_cache

from ..agents import HarnessRuntime, Role
from ..executors import AthenaExecutor, S3DuckExecutor
from ..guardrail import allow_all, make_screen
from ..jobs import DynamoJobs
from ..knowledge import Knowledge
from ..ledger import DynamoLedger
from ..pipeline import Deps
from ..policy import Policy

REGION = os.environ.get("AWS_REGION")


@lru_cache(maxsize=1)
def policy() -> Policy:
    return Policy.load()


@lru_cache(maxsize=1)
def ledger() -> DynamoLedger:
    return DynamoLedger(os.environ["LEDGER_TABLE"], policy().daily_query_budget, REGION)


@lru_cache(maxsize=1)
def jobs() -> DynamoJobs:
    return DynamoJobs(os.environ["JOBS_TABLE"], REGION)


@lru_cache(maxsize=1)
def executor():
    if os.environ.get("QUERY_ENGINE", "duckdb") == "athena":
        return AthenaExecutor(os.environ["ATHENA_WORKGROUP"], policy().database, REGION)
    return S3DuckExecutor(os.environ["DATA_BUCKET"], os.environ["DATA_KEY"])


@lru_cache(maxsize=1)
def deps() -> Deps:
    arns = {Role.ROUTER: os.environ["HARNESS_ROUTER"], Role.LIBRARIAN: os.environ["HARNESS_LIBRARIAN"],
            Role.ANALYST: os.environ["HARNESS_ANALYST"], Role.EXPLAINER: os.environ["HARNESS_EXPLAINER"]}
    gid = os.environ.get("GUARDRAIL_ID", "")
    screen = make_screen(gid, os.environ["GUARDRAIL_VERSION"], REGION) if gid else allow_all
    return Deps(HarnessRuntime(arns, REGION), executor(), ledger(), Knowledge.from_env(region=REGION), policy(), screen)
