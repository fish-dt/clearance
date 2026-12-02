"""Deterministic SQL policy engine. Parses the model's SQL, checks every rule, and returns SQL regenerated from
the AST (never the original text), so comments, smuggled statements and odd syntax cannot reach the engine."""
from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .policy import Policy

DIALECT = "trino"  # Athena engine v3 is Trino-based
FORBIDDEN_NODES = (exp.Join, exp.Subquery, exp.With, exp.Window, exp.Union, exp.Unnest, exp.Lateral,
                   exp.Values, exp.Command, exp.Into)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    sql: str | None
    rules: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    dims: tuple[str, ...] = ()

    @property
    def is_global(self) -> bool:
        return self.allowed and not self.dims


def _refuse(rule: str, reason: str) -> Decision:
    return Decision(False, None, (rule,), (reason,))


def _in_count_distinct(col: exp.Column) -> bool:
    count = col.find_ancestor(exp.Count)
    return count is not None and isinstance(count.this, exp.Distinct)


def _group_sqls(root: exp.Select) -> set[str]:
    """SQL strings of GROUP BY targets, resolving positional (GROUP BY 1) and alias references."""
    group = root.args.get("group")
    if not group:
        return set()
    projections = root.expressions
    by_alias = {p.alias.lower(): p.this for p in projections if isinstance(p, exp.Alias)}
    out: set[str] = set()
    for g in group.expressions:
        if isinstance(g, exp.Literal) and not g.is_string and g.name.isdigit():
            i = int(g.name)
            if 1 <= i <= len(projections):
                p = projections[i - 1]
                out.add((p.this if isinstance(p, exp.Alias) else p).sql(DIALECT))
        elif isinstance(g, exp.Column) and g.name.lower() in by_alias and not g.table:
            out.add(by_alias[g.name.lower()].sql(DIALECT))
        else:
            out.add(g.sql(DIALECT))
    return out


def evaluate_sql(raw: str, policy: Policy) -> Decision:
    """Apply rules R1-R11. Returns the first failing rule, or an allowed Decision carrying normalized SQL."""
    if not raw or len(raw) > policy.max_sql_chars:
        return _refuse("R0", "query is empty or too long")
    try:
        stmts = [s for s in sqlglot.parse(raw, dialect=DIALECT) if s is not None]
    except SqlglotError:
        return _refuse("R0", "query could not be parsed")
    if len(stmts) != 1:
        return _refuse("R1", "exactly one statement is allowed")
    root = stmts[0]
    for node in root.find_all(exp.Expression):  # comments must never reach checks or regenerated SQL
        node.comments = None
    root.comments = None
    if not isinstance(root, exp.Select):
        return _refuse("R2", "only SELECT is allowed")
    if any(root.find(t) for t in FORBIDDEN_NODES) or len(list(root.find_all(exp.Select))) > 1:
        return _refuse("R3", "joins, subqueries, CTEs, unions and window functions are not allowed")
    tables = list(root.find_all(exp.Table))
    if len(tables) != 1 or tables[0].name.lower() != policy.table or tables[0].catalog or (
            tables[0].db and tables[0].db.lower() != policy.database):
        return _refuse("R4", f"only table '{policy.table}' may be queried")
    tables[0].set("db", None)

    aliases = {p.alias.lower() for p in root.expressions if isinstance(p, exp.Alias)}
    if aliases & set(policy.columns):
        return _refuse("R5", "an alias may not reuse a column name")
    for star in root.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count):
            return _refuse("R5", "SELECT * is not allowed")
    for col in root.find_all(exp.Column):
        name = col.name.lower()
        if col.table and col.table.lower() != policy.table:
            return _refuse("R5", "unknown table qualifier")
        if name in aliases and not policy.kind(name):
            continue
        kind = policy.kind(name)
        if kind is None or kind == "blocked":
            return _refuse("R5", f"column '{col.name}' is not available")
        if kind == "id" and not _in_count_distinct(col):
            return _refuse("R6", f"'{col.name}' may only be used inside COUNT(DISTINCT ...)")

    for fn in root.find_all(exp.Func):
        if isinstance(fn, (exp.Binary, exp.Unary)):  # AND, OR, NOT and friends are operators, not function calls
            continue
        if type(fn).__name__ not in policy.allowed_functions:
            return _refuse("R8", f"function {type(fn).__name__} is not allowed")

    groups = _group_sqls(root)
    if not root.find(exp.AggFunc):
        return _refuse("R7", "an aggregate (COUNT, SUM, AVG, MIN, MAX) is required")
    for proj in root.expressions:
        inner = proj.this if isinstance(proj, exp.Alias) else proj
        for col in inner.find_all(exp.Column):
            if col.find_ancestor(exp.AggFunc):
                continue
            if policy.kind(col.name) in ("measure", "id"):
                return _refuse("R7", f"'{col.name}' can only be aggregated")
            if inner.sql(DIALECT) not in groups and col.sql(DIALECT) not in groups:
                return _refuse("R7", f"'{col.name}' must appear in GROUP BY")
    dims = tuple(sorted({c.name.lower() for g in (root.args.get("group").expressions if root.args.get("group") else [])
                         for c in g.find_all(exp.Column)} | {c.name.lower() for p in root.expressions
                                                             for c in (p.this if isinstance(p, exp.Alias) else p).find_all(exp.Column)
                                                             if not c.find_ancestor(exp.AggFunc)}))
    if len(dims) > policy.max_group_dims:
        return _refuse("R11", f"at most {policy.max_group_dims} grouping columns are allowed")

    where = root.args.get("where")
    if not where or not any(c.name.lower() == "txn_date" for c in where.find_all(exp.Column)):
        return _refuse("R9", "a txn_date filter is required to bound the scan")

    if root.args.get("offset"):
        return _refuse("R10", "OFFSET is not allowed")
    limit = root.args.get("limit")
    n = policy.max_rows
    if limit is not None:
        lit = limit.expression
        if not isinstance(lit, exp.Literal) or lit.is_string or not lit.name.isdigit():
            return _refuse("R10", "LIMIT must be a number")
        n = min(int(lit.name), policy.max_rows)
    root.set("limit", exp.Limit(expression=exp.Literal.number(n)))
    return Decision(True, root.sql(dialect=DIALECT), (), (), dims)
