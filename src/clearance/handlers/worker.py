"""Async worker: runs the pipeline for one job and stores the result."""
from __future__ import annotations

import logging
from typing import Any

from ..pipeline import answer_question
from . import common

log = logging.getLogger(__name__)
logging.getLogger().setLevel(logging.INFO)


def handler(event: dict[str, Any], context: Any = None, deps=None, jobs=None) -> dict[str, str]:
    jobs = jobs or common.jobs()
    try:
        answer = answer_question(event["user"], event["question"], deps or common.deps(), job_id=event["job_id"])
        jobs.finish(event["job_id"], "DONE", answer.to_dict())
        return {"status": "DONE"}
    except Exception as exc:  # noqa: BLE001 - never leak internals to the caller
        log.exception("job %s failed", event.get("job_id"))
        jobs.finish(event["job_id"], "ERROR", {"status": "error", "text": f"Something went wrong ({type(exc).__name__}). Please try again.",
                                               "trace": []})
        return {"status": "ERROR"}
