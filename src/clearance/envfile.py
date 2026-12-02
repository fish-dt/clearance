"""Minimal .env loader. Keep secrets (passwords, sandbox credentials, ids) in .env, which is git-ignored.
Variables already set in the real environment always win."""
from __future__ import annotations

import os
from pathlib import Path


def parse_env(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, _, value = line.partition("=")
        value = value.strip()
        if value[:1] in ("'", '"') and value.endswith(value[:1]) and len(value) >= 2:
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key.strip():
            out[key.strip()] = value
    return out


def load_dotenv(path: str | Path = ".env") -> list[str]:
    """Load KEY=VALUE pairs into os.environ without overriding existing variables. Returns the keys that were set."""
    p = Path(path)
    if not p.is_file():
        return []
    loaded = []
    for key, value in parse_env(p.read_text(encoding="utf-8")).items():
        if key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded
