"""Knowledge: three collections (data dictionary, metric definitions, data-use policy) searched in parallel.

A deployed Clearance requires an Amazon Bedrock Knowledge Base (KNOWLEDGE_BASE_ID). The packaged markdown files are used
only by tests, the offline demo, and an explicit KB_ALLOW_LOCAL=true opt-in. A failing search is reported as degraded, never
silently retried or replaced."""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)
KB_DIR = Path(__file__).parent / "kb"
COLLECTIONS = {"dictionary": "data_dictionary.md", "metrics": "metrics.md", "policy": "data_use_policy.md"}
PROBE_QUERIES = {"dictionary": "customer_id column", "metrics": "average ticket", "policy": "minimum group size"}


class KnowledgeConfigError(RuntimeError):
    """No Knowledge Base is configured and local files were not explicitly allowed."""


@dataclass(frozen=True)
class Passage:
    collection: str
    text: str
    score: float


@dataclass(frozen=True)
class Retrieval:
    passages: tuple[Passage, ...]
    degraded: tuple[str, ...]


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+", text.lower()))


def _local(collection: str, query: str, k: int) -> list[Passage]:
    chunks = [c.strip() for c in (KB_DIR / COLLECTIONS[collection]).read_text().split("\n## ")[1:]]
    q = _words(query)
    ranked = sorted(((len(q & _words(c)), c) for c in chunks), key=lambda t: -t[0])
    return [Passage(collection, c, float(s)) for s, c in ranked[:k] if s > 0]


class Knowledge:
    def __init__(self, kb_id: str = "", region: str | None = None, timeout_s: float = 10.0, client=None,
                 offline: bool = False) -> None:
        self.kb_id, self.region, self.timeout_s, self._client, self.offline = kb_id, region, timeout_s, client, offline

    @classmethod
    def offline_files(cls) -> Knowledge:
        """Packaged files, for tests and the offline demo only."""
        return cls(offline=True)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, region: str | None = None) -> Knowledge:
        e = os.environ if env is None else env
        if e.get("KNOWLEDGE_BASE_ID"):
            return cls(e["KNOWLEDGE_BASE_ID"], region or e.get("AWS_REGION"))
        if e.get("KB_ALLOW_LOCAL", "").lower() == "true":
            log.warning("KB_ALLOW_LOCAL=true: searching packaged files instead of a Bedrock Knowledge Base (demo only)")
            return cls(offline=True)
        raise KnowledgeConfigError("KNOWLEDGE_BASE_ID is not set. Create the Knowledge Base (see README) or opt in to demo mode.")

    def _bedrock(self, collection: str, query: str, k: int) -> list[Passage]:
        if self._client is None:
            import boto3
            self._client = boto3.client("bedrock-agent-runtime", region_name=self.region)
        resp = self._client.retrieve(
            knowledgeBaseId=self.kb_id, retrievalQuery={"text": query[:1000]},
            retrievalConfiguration={"vectorSearchConfiguration": {
                "numberOfResults": k, "filter": {"equals": {"key": "collection", "value": collection}}}})
        return [Passage(collection, r["content"]["text"], float(r.get("score", 0))) for r in resp["retrievalResults"]]

    def _search_one(self, collection: str, query: str, k: int) -> list[Passage]:
        if self.kb_id:
            return self._bedrock(collection, query, k)
        if self.offline:
            return _local(collection, query, k)
        raise KnowledgeConfigError("no Knowledge Base configured")

    def search(self, query: str, k: int = 2, collections: tuple[str, ...] | None = None) -> Retrieval:
        degraded: list[str] = []
        found: list[Passage] = []
        wanted = collections or tuple(COLLECTIONS)
        with ThreadPoolExecutor(max_workers=len(wanted)) as pool:
            futures = {c: pool.submit(self._search_one, c, query, k) for c in wanted}
            for name, fut in futures.items():
                try:
                    found += fut.result(timeout=self.timeout_s)
                except (FutureTimeout, Exception) as exc:  # noqa: BLE001 - one collection must not fail the request
                    log.warning("collection %s degraded: %s", name, type(exc).__name__)
                    degraded.append(name)
        unique, seen = [], set()
        for p in sorted(found, key=lambda p: -p.score):
            key = " ".join(p.text.split()).lower()[:120]
            if key not in seen:
                seen.add(key)
                unique.append(p)
        return Retrieval(tuple(unique), tuple(degraded))

    def clause(self, clause_id: str) -> str:
        """Exact policy clause text from the code-controlled policy pack. Refusals cite it without any model or retrieval."""
        for chunk in (KB_DIR / COLLECTIONS["policy"]).read_text().split("\n## ")[1:]:
            if chunk.startswith(clause_id + " "):
                return chunk.strip()
        return ""


def kb_check(kb_id: str, region: str | None = None, client=None) -> list[dict]:
    """Verify a Knowledge Base end to end: every collection must answer a filtered search with at least one passage."""
    kb = Knowledge(kb_id, region, client=client)
    rows = []
    for collection, query in PROBE_QUERIES.items():
        try:
            hits = kb._bedrock(collection, query, 2)
            rows.append({"collection": collection, "passages": len(hits), "ok": bool(hits), "error": ""})
        except Exception as exc:  # noqa: BLE001
            rows.append({"collection": collection, "passages": 0, "ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
    return rows
