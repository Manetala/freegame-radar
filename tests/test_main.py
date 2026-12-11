from __future__ import annotations

from pathlib import Path

from app.config import Settings
from app.database import Database
from app.main import build_parser, run
from app.notifications.discord_webhook import WebhookPermanentError
from app.sources.base import OfferSource
from tests.helpers import NOW, make_draft

DUMMY_WEBHOOK = "https://discord.com/api/webhooks/123456789012345678/test-token"


class FakeSource(OfferSource):
    def __init__(self, name: str, drafts: list, error: Exception | None = None) -> None:
        self.name = name
        self._drafts = drafts
        self._error = error

    def fetch_offers(self, now):
        if self._error is not None:
            raise self._error
        return list(self._drafts)


class FakeWebhook:
    def __init__(self, errors: list[Exception] | None = None) -> None:
        self.calls: list[str] = []
        self._errors = list(errors or [])

    def send_offer(self, offer, now) -> str | None:
        self.calls.append(offer.title)
        if self._errors:
            raise self._errors.pop(0)
        return "message-1"


def settings_for(tmp_path: Path, webhook: str | None = DUMMY_WEBHOOK) -> Settings:
    return Settings(
        database_path=tmp_path / "radar.db",
        discord_webhook_url=webhook,
    )


def test_full_check_scans_enqueues_and_sends(tmp_path) -> None:
    settings = settings_for(tmp_path)
    source = FakeSource("steam", [make_draft()])
    webhook = FakeWebhook()

    code = run(
        build_parser().parse_args(["--check"]),
        settings=settings,
        sources=[source],
        webhook=webhook,
        now=NOW,
    )
    assert code == 0
    assert webhook.calls == ["Example Game"]

    db = Database(tmp_path / "radar.db")
    try:
        notification = db.get_notification(make_draft().dedupe_key)
        assert notification is not None
        assert notification["status"] == "sent"
        assert notification["discord_message_id"] == "message-1"
    finally:
        db.close()


def test_second_check_does_not_resend(tmp_path) -> None:
    settings = settings_for(tmp_path)
    source = FakeSource("steam", [make_draft()])
    webhook = FakeWebhook()
    args = build_parser().parse_args(["--check"])

    assert run(args, settings=settings, sources=[source], webhook=webhook, now=NOW) == 0
    assert run(args, settings=settings, sources=[source], webhook=webhook, now=NOW) == 0
    assert webhook.calls == ["Example Game"]


def test_scan_only_leaves_a_pending_notification(tmp_path) -> None:
    settings = settings_for(tmp_path, webhook=None)
    source = FakeSource("steam", [make_draft()])
    webhook = FakeWebhook()

    code = run(
        build_parser().parse_args(["--scan-only"]),
        settings=settings,
        sources=[source],
        webhook=webhook,
        now=NOW,
    )
    assert code == 0
    assert webhook.calls == []

    db = Database(tmp_path / "radar.db")
    try:
        assert db.count_retryable_notifications() == 1
        notification = db.get_notification(make_draft().dedupe_key)
        assert notification is not None
        assert notification["status"] == "pending"
    finally:
        db.close()


def test_send_only_delivers_a_saved_pending_queue(tmp_path) -> None:
    settings = settings_for(tmp_path, webhook=None)
    source = FakeSource("steam", [make_draft()])
    args = build_parser()

    assert run(
        args.parse_args(["--scan-only"]),
        settings=settings,
        sources=[source],
        now=NOW,
    ) == 0

    settings.discord_webhook_url = DUMMY_WEBHOOK
    webhook = FakeWebhook()
    assert run(
        args.parse_args(["--send-only"]),
        settings=settings,
        webhook=webhook,
        now=NOW,
    ) == 0
    assert webhook.calls == ["Example Game"]

    db = Database(tmp_path / "radar.db")
    try:
        notification = db.get_notification(make_draft().dedupe_key)
        assert notification is not None
        assert notification["status"] == "sent"
    finally:
        db.close()


def test_dry_run_does_not_create_the_database(tmp_path) -> None:
    settings = settings_for(tmp_path, webhook=None)
    source = FakeSource("steam", [make_draft()])
    code = run(
        build_parser().parse_args(["--dry-run"]),
        settings=settings,
        sources=[source],
        now=NOW,
    )
    assert code == 0
    assert not settings.database_path.exists()


def test_dry_run_with_send_only_is_a_usage_error(tmp_path) -> None:
    settings = settings_for(tmp_path)
    code = run(
        build_parser().parse_args(["--dry-run", "--send-only"]),
        settings=settings,
        now=NOW,
    )
    assert code == 2


def test_permanent_webhook_failure_makes_the_run_fail(tmp_path) -> None:
    settings = settings_for(tmp_path)
    source = FakeSource("steam", [make_draft()])
    webhook = FakeWebhook([WebhookPermanentError("HTTP 401")])
    code = run(
        build_parser().parse_args(["--check"]),
        settings=settings,
        sources=[source],
        webhook=webhook,
        now=NOW,
    )
    assert code == 1


def test_all_stores_failing_makes_the_run_fail(tmp_path) -> None:
    settings = settings_for(tmp_path)
    sources = [
        FakeSource("steam", [], error=RuntimeError("down")),
        FakeSource("epic", [], error=RuntimeError("down")),
    ]
    code = run(
        build_parser().parse_args(["--check"]),
        settings=settings,
        sources=sources,
        webhook=FakeWebhook(),
        now=NOW,
    )
    assert code == 1


def test_invalid_webhook_url_is_a_configuration_error(tmp_path) -> None:
    settings = settings_for(tmp_path, webhook="https://example.com/nope")
    code = run(
        build_parser().parse_args(["--check"]),
        settings=settings,
        sources=[FakeSource("steam", [])],
        now=NOW,
    )
    assert code == 2
