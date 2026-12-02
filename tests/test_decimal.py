"""Regression: the first real run crashed because DynamoDB returns Decimal and json.dumps rejects it."""
import datetime as dt
import json
from decimal import Decimal

from clearance.jobs import DynamoJobs, MemoryJobs
from clearance.ledger import DynamoLedger
from clearance.plain import json_default, to_plain


def decimalize(obj):
    """What boto3 does to numbers it reads back."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, (int, float)):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: decimalize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [decimalize(v) for v in obj]
    return obj


class DynamoLikeTable:
    def __init__(self):
        self.items = {}

    def get_item(self, Key, ConsistentRead=False):
        k = next(iter(Key.values()))
        return {"Item": decimalize(self.items[k])} if k in self.items else {}

    def put_item(self, Item, ConditionExpression=None, ExpressionAttributeValues=None):
        self.items[Item.get("pk") or Item["job_id"]] = Item

    def update_item(self, Key, UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues):
        self.items[Key["job_id"]].update(status=ExpressionAttributeValues[":s"], result_json=ExpressionAttributeValues[":r"])


def test_to_plain_converts_nested_decimals():
    out = to_plain({"a": Decimal("3"), "b": [Decimal("1.5"), {"c": Decimal("40")}], "s": "x"})
    assert out == {"a": 3, "b": [1.5, {"c": 40}], "s": "x"} and type(out["a"]) is int and type(out["b"][1]["c"]) is int
    assert json.dumps({"x": Decimal("2.5"), "y": Decimal("7")}, default=json_default) == '{"x": 2.5, "y": 7}'


def test_ledger_with_decimal_returning_dynamodb_stays_correct():
    led = DynamoLedger.__new__(DynamoLedger)
    led.table, led.budget, led._today = DynamoLikeTable(), 5, lambda: dt.date.today().isoformat()
    left = [led.record("u", {"type": "attempt", "attempt": 1, "rows": 12}, charge=True) for _ in range(3)]
    assert left == [4, 3, 2] and all(type(x) is int for x in left)
    audit = led.audit("u")
    assert audit["valid"] is True and audit["count"] == 3 and len(audit["events"]) == 3
    json.dumps(audit)  # must serialize without a custom encoder


def test_job_store_round_trips_results_that_contain_decimals():
    jobs = DynamoJobs.__new__(DynamoJobs)
    jobs.table, jobs.ttl = DynamoLikeTable(), 60
    jobs.put("j1", "u1", "q")
    jobs.finish("j1", "DONE", {"budget_left": Decimal("39"), "bytes_scanned": Decimal("580000"), "rows": [{"t": Decimal("12.5")}]})
    stored = json.loads(jobs.get("j1")["result_json"])
    assert stored == {"budget_left": 39, "bytes_scanned": 580000, "rows": [{"t": 12.5}]}
    mem = MemoryJobs()
    mem.put("j", "u", "q")
    mem.finish("j", "DONE", {"x": Decimal("1.5")})
    assert json.loads(mem.get("j")["result_json"]) == {"x": 1.5}
