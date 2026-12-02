"""Job records for the async API. Results are stored as a JSON string because DynamoDB rejects Python floats."""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Protocol

from .plain import json_default, to_plain


class JobStore(Protocol):
    def put(self, job_id: str, user_id: str, question: str) -> None: ...
    def finish(self, job_id: str, status: str, result: dict[str, Any]) -> None: ...
    def get(self, job_id: str) -> dict[str, Any] | None: ...


class MemoryJobs:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def put(self, job_id: str, user_id: str, question: str) -> None:
        with self._lock:
            self.items[job_id] = {"job_id": job_id, "user": user_id, "status": "PENDING", "created": int(time.time())}

    def finish(self, job_id: str, status: str, result: dict[str, Any]) -> None:
        with self._lock:
            self.items[job_id].update(status=status, result_json=json.dumps(result, default=json_default))

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = self.items.get(job_id)
            return dict(item) if item else None


class DynamoJobs:
    def __init__(self, table_name: str, region: str | None = None, ttl_s: int = 86400) -> None:
        import boto3
        self.table, self.ttl = boto3.resource("dynamodb", region_name=region).Table(table_name), ttl_s

    def put(self, job_id: str, user_id: str, question: str) -> None:
        now = int(time.time())
        self.table.put_item(Item={"job_id": job_id, "user": user_id, "status": "PENDING", "created": now, "expires_at": now + self.ttl})

    def finish(self, job_id: str, status: str, result: dict[str, Any]) -> None:
        self.table.update_item(Key={"job_id": job_id}, UpdateExpression="SET #s = :s, result_json = :r",
                               ExpressionAttributeNames={"#s": "status"},
                               ExpressionAttributeValues={":s": status, ":r": json.dumps(result, default=json_default)})

    def get(self, job_id: str) -> dict[str, Any] | None:
        item = self.table.get_item(Key={"job_id": job_id}, ConsistentRead=True).get("Item")
        return to_plain(item) if item else None
