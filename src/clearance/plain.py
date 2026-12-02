"""DynamoDB returns numbers as Decimal. Convert to plain Python before hashing, comparing or serializing."""
from __future__ import annotations

from decimal import Decimal
from typing import Any


def to_plain(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    if isinstance(obj, dict):
        return {k: to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    return obj


def json_default(obj: Any) -> Any:
    """json.dumps fallback: never fail a write because of a stray Decimal or other value."""
    if isinstance(obj, Decimal):
        return to_plain(obj)
    return str(obj)
