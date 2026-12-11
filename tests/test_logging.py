from __future__ import annotations

import logging

from app.utils.logging import RedactionFilter, redact

URL = "https://discord.com/api/webhooks/123456789012345678/super-secret-token"


def test_redact_removes_webhook_url() -> None:
    text = f"POST failed: {URL}?wait=true"
    cleaned = redact(text)
    assert URL not in cleaned
    assert "REDACTED" in cleaned
    assert "?wait=true" in cleaned


def test_redact_removes_configured_secret() -> None:
    assert redact("secret=my-custom-secret", ["my-custom-secret"]) == (
        "secret=[REDACTED_SECRET]"
    )


def test_redact_keeps_regular_text() -> None:
    assert redact("nothing to hide") == "nothing to hide"


def test_redaction_filter_rewrites_log_record() -> None:
    record = logging.LogRecord(
        name="test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="webhook %s failed",
        args=(URL,),
        exc_info=None,
    )
    RedactionFilter().filter(record)
    assert URL not in record.getMessage()
