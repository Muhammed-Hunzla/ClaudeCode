"""Shared validation and serialization helpers."""

import json
from datetime import UTC, datetime
from typing import Any

# Source-ID prefix of user prompts recorded by the native prompt hook (as opposed to
# the same message later read from the client's transcript file).
PROMPT_SOURCE_PREFIX = "prompt:"


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def require_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")
    return value
