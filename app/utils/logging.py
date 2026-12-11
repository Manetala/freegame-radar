from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterable

_DISCORD_WEBHOOK_RE = re.compile(
    r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api(?:/v\d+)?/webhooks/\d+/[A-Za-z0-9._-]+",
    re.IGNORECASE,
)


def redact(text: str, secrets: Iterable[str] | None = None) -> str:
    """Remove Discord webhook URLs and known secrets from arbitrary text."""
    if not text:
        return text
    cleaned = _DISCORD_WEBHOOK_RE.sub("[REDACTED_DISCORD_WEBHOOK]", text)
    for secret in secrets or ():
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED_SECRET]")
    return cleaned


class RedactionFilter(logging.Filter):
    def __init__(self, secrets: Iterable[str] | None = None) -> None:
        super().__init__()
        self._secrets = tuple(secret for secret in (secrets or ()) if secret)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = redact(message, self._secrets)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


def setup_logging(level: str = "INFO", secrets: Iterable[str] | None = None) -> None:
    root = logging.getLogger()
    root.setLevel(level.upper())

    handler = logging.StreamHandler()
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    handler.addFilter(RedactionFilter(secrets))

    root.handlers.clear()
    root.addHandler(handler)

    # httpx can log request URLs at INFO level; keep it quiet and never let a
    # webhook URL reach the workflow log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
