"""AgentCore Gateway Lambda target: parallel search over the three knowledge collections."""
from __future__ import annotations

import os
from typing import Any

from pydantic import ValidationError

from ..knowledge import Knowledge, KnowledgeConfigError
from ..schemas import SearchInput


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    try:
        args = SearchInput.model_validate(event)
    except ValidationError:
        return {"passages": [], "degraded": [], "error": "query must be 1-500 characters"}
    try:
        kb = Knowledge.from_env(region=os.environ.get("AWS_REGION"))
    except KnowledgeConfigError:
        return {"passages": [], "degraded": [], "error": "knowledge base is not configured"}
    r = kb.search(args.query)
    return {"passages": [{"collection": p.collection, "text": p.text} for p in r.passages[:6]], "degraded": list(r.degraded)}
