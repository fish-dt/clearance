"""Per-user, per-day query ledger: a budget plus a hash-chained audit log, with version-checked writes."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

from .plain import to_plain

GENESIS = "0" * 64
MAX_RETRIES = 4


class BudgetExceeded(Exception):
    pass


class ConflictError(Exception):
    pass


def chain_hash(prev: str, event: dict[str, Any]) -> str:
    return hashlib.sha256((prev + json.dumps(event, sort_keys=True, separators=(",", ":"))).encode()).hexdigest()


def verify_chain(events: list[dict[str, Any]]) -> bool:
    prev = GENESIS
    for ev in events:
        body = {k: v for k, v in ev.items() if k != "hash"}
        prev = chain_hash(prev, body)
        if ev.get("hash") != prev:
            return False
    return True


class Ledger(Protocol):
    def record(self, user_id: str, event: dict[str, Any], charge: bool = False) -> int: ...
    def audit(self, user_id: str, day: str | None = None) -> dict[str, Any]: ...


def _today() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


class MemoryLedger:
    def __init__(self, budget: int, today: Callable[[], str] = _today) -> None:
        self.budget, self._today, self._items, self._lock = budget, today, {}, threading.Lock()

    def record(self, user_id: str, event: dict[str, Any], charge: bool = False) -> int:
        key = f"{user_id}#{self._today()}"
        with self._lock:
            item = self._items.setdefault(key, {"count": 0, "events": [], "head": GENESIS, "version": 0})
            if charge and item["count"] >= self.budget:
                raise BudgetExceeded(f"daily budget of {self.budget} queries is used up")
            item["head"] = chain_hash(item["head"], event)
            item["events"].append({**event, "hash": item["head"]})
            item["count"] += int(charge)
            item["version"] += 1
            return self.budget - item["count"]

    def audit(self, user_id: str, day: str | None = None) -> dict[str, Any]:
        item = self._items.get(f"{user_id}#{day or self._today()}", {"events": [], "count": 0})
        return {"user": user_id, "count": item["count"], "events": list(item["events"]),
                "valid": verify_chain(item["events"])}


class DynamoLedger:
    def __init__(self, table_name: str, budget: int, region: str | None = None, today: Callable[[], str] = _today) -> None:
        import boto3
        self.table = boto3.resource("dynamodb", region_name=region).Table(table_name)
        self.budget, self._today = budget, today

    def _get(self, key: str) -> dict[str, Any] | None:
        item = self.table.get_item(Key={"pk": key}, ConsistentRead=True).get("Item")
        return to_plain(item) if item else None

    def record(self, user_id: str, event: dict[str, Any], charge: bool = False) -> int:
        from botocore.exceptions import ClientError
        key = f"{user_id}#{self._today()}"
        for _ in range(MAX_RETRIES):
            item = self._get(key) or {"pk": key, "count": 0, "events": [], "head": GENESIS, "version": 0}
            if charge and item["count"] >= self.budget:
                raise BudgetExceeded(f"daily budget of {self.budget} queries is used up")
            head = chain_hash(item["head"], event)
            new = {**item, "head": head, "events": [*item["events"], {**event, "hash": head}],
                   "count": item["count"] + int(charge), "version": item["version"] + 1,
                   "expires_at": int(time.time()) + 14 * 86400}
            try:
                self.table.put_item(Item=new, ConditionExpression="attribute_not_exists(pk) OR version = :v",
                                    ExpressionAttributeValues={":v": item["version"]})
                return self.budget - new["count"]
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
        raise ConflictError("could not record ledger entry after retries")

    def audit(self, user_id: str, day: str | None = None) -> dict[str, Any]:
        item = self._get(f"{user_id}#{day or self._today()}") or {"events": [], "count": 0}
        events = [dict(e) for e in item["events"]]
        return {"user": user_id, "count": int(item["count"]), "events": events, "valid": verify_chain(events)}
