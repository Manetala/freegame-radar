from __future__ import annotations


def truncate(value: str, limit: int) -> str:
    value = value.strip()
    if len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit]
    return value[: limit - 1].rstrip() + "…"


def normalize_whitespace(value: str) -> str:
    return " ".join(value.split())


def is_http_url(value: str | None) -> bool:
    if not value:
        return False
    lowered = value.strip().lower()
    return lowered.startswith("https://") or lowered.startswith("http://")
