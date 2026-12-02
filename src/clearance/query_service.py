"""Governed execution: adds a hidden distinct-customer count to every query, then suppresses small groups.

The executor is any callable taking SQL and returning an Execution, so Athena and DuckDB share all the logic."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from .policy import Policy
from .sql_gate import DIALECT, Decision

CELL = "_cell_n"


class PolicyRefusal(Exception):
    def __init__(self, rule: str, reason: str) -> None:
        super().__init__(reason)
        self.rule, self.reason = rule, reason


@dataclass(frozen=True)
class Execution:
    columns: list[str]
    rows: list[dict]
    bytes_scanned: int = 0


@dataclass(frozen=True)
class QueryResult:
    columns: list[str]
    rows: list[dict]
    suppressed: int
    bytes_scanned: int
    sql: str


Executor = Callable[[str], Execution]


def _with_cell_count(sql: str) -> str:
    tree = sqlglot.parse_one(sql, dialect=DIALECT)
    count = exp.Count(this=exp.Distinct(expressions=[exp.column("customer_id")]))
    return tree.select(exp.alias_(count, CELL), append=True).sql(dialect=DIALECT)


def run_governed(decision: Decision, policy: Policy, execute: Executor) -> QueryResult:
    """Run an allowed decision and enforce the minimum group size on the way out."""
    if not decision.allowed or decision.sql is None:
        raise PolicyRefusal(decision.rules[0] if decision.rules else "R0", "query was not allowed")
    ex = execute(_with_cell_count(decision.sql))
    if not ex.rows:
        raise PolicyRefusal("R13", f"the query matched no rows; the data only covers {policy.data_start} to {policy.data_end}")
    shown, suppressed = [], 0
    for row in ex.rows:
        n = row.pop(CELL, 0)
        if n is None or n < policy.min_group_size:
            suppressed += 1
        else:
            shown.append(row)
    if not shown:
        raise PolicyRefusal("R12", f"every result covers fewer than {policy.min_group_size} people, so nothing can be shown")
    cols = [c for c in ex.columns if c != CELL]
    shown = [{k: round(v, 2) if isinstance(v, float) else v for k, v in r.items()} for r in shown]
    return QueryResult(cols, shown[: policy.max_rows], suppressed, ex.bytes_scanned, decision.sql)
