"""Query engines: Athena for the deployed product, DuckDB for tests and the offline baseline experiment."""
from __future__ import annotations

import datetime as dt
import decimal
import tempfile
import time
from pathlib import Path

import sqlglot

from .query_service import Execution


def _plain(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


class DuckExecutor:
    """In-process engine. SQL arrives in Trino dialect and is transpiled."""

    def __init__(self, con) -> None:
        self.con = con

    @classmethod
    def from_csv(cls, csv_path: Path, table: str = "transactions") -> DuckExecutor:
        import duckdb
        con = duckdb.connect()
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv_auto('{Path(csv_path).as_posix()}')")
        return cls(con)

    def __call__(self, sql: str) -> Execution:
        local = sqlglot.transpile(sql, read="trino", write="duckdb")[0]
        cur = self.con.execute(local)
        cols = [d[0] for d in cur.description]
        return Execution(cols, [dict(zip(cols, map(_plain, r), strict=True)) for r in cur.fetchall()])


class AthenaExecutor:
    """Runs SQL in a workgroup whose per-query scan limit and result location are enforced by the workgroup."""

    def __init__(self, workgroup: str, database: str, region: str | None = None, timeout_s: float = 60.0) -> None:
        import boto3
        self.client = boto3.client("athena", region_name=region)
        self.workgroup, self.database, self.timeout_s = workgroup, database, timeout_s

    def __call__(self, sql: str) -> Execution:
        qid = self.client.start_query_execution(
            QueryString=sql, WorkGroup=self.workgroup,
            QueryExecutionContext={"Database": self.database})["QueryExecutionId"]
        deadline = time.monotonic() + self.timeout_s
        while True:
            q = self.client.get_query_execution(QueryExecutionId=qid)["QueryExecution"]
            state = q["Status"]["State"]
            if state == "SUCCEEDED":
                break
            if state in ("FAILED", "CANCELLED"):
                raise RuntimeError(f"athena query {state.lower()}: {q['Status'].get('StateChangeReason', '')[:200]}")
            if time.monotonic() > deadline:
                self.client.stop_query_execution(QueryExecutionId=qid)
                raise TimeoutError("athena query timed out")
            time.sleep(0.5)
        scanned = q.get("Statistics", {}).get("DataScannedInBytes", 0)
        rows: list[dict] = []
        cols: list[str] = []
        types: list[str] = []
        for page in self.client.get_paginator("get_query_results").paginate(QueryExecutionId=qid):
            meta = page["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]
            cols, types = [c["Name"] for c in meta], [c["Type"] for c in meta]
            for r in page["ResultSet"]["Rows"]:
                vals = [d.get("VarCharValue") for d in r["Data"]]
                if not rows and vals == cols:  # header row
                    continue
                rows.append({c: _coerce(v, t) for c, v, t in zip(cols, vals, types, strict=True)})
        return Execution(cols, rows, scanned)


def _coerce(value: str | None, athena_type: str):
    if value is None:
        return None
    if athena_type in ("bigint", "integer", "smallint", "tinyint"):
        return int(value)
    if athena_type in ("double", "float", "real", "decimal"):
        return float(value)
    return value


class S3DuckExecutor:
    """DuckDB over the safe CSV in S3, loaded once per Lambda container. No Glue or Athena needed.
    There is no native scan cap here: the dataset is small, results are row-capped, and the Lambda has a timeout."""

    def __init__(self, bucket: str, key: str, s3=None) -> None:
        self.bucket, self.key, self._s3, self._engine, self._size = bucket, key, s3, None, 0

    def _load(self) -> DuckExecutor:
        if self._engine is None:
            if self._s3 is None:
                import boto3
                self._s3 = boto3.client("s3")
            path = Path(tempfile.gettempdir()) / "clearance_transactions.csv"
            self._s3.download_file(self.bucket, self.key, str(path))
            self._size = path.stat().st_size
            self._engine = DuckExecutor.from_csv(path)
        return self._engine

    def __call__(self, sql: str) -> Execution:
        ex = self._load()(sql)
        return Execution(ex.columns, ex.rows, self._size)
