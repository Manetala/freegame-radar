from __future__ import annotations

from datetime import timedelta

from app.database import Database
from app.notifications.discord_webhook import (
    WebhookPermanentError,
    WebhookTransientError,
)
from app.services.notification_queue import NotificationQueue
from tests.helpers import NOW, make_draft


class FakeWebhook:
    def __init__(self, errors: list[Exception] | None = None) -> None:
        self.calls: list[str] = []
        self._errors = list(errors or [])

    def send_offer(self, offer, now) -> str:
        self.calls.append(offer.title)
        if self._errors:
            raise self._errors.pop(0)
        return f"message-{len(self.calls)}"


def enqueue(db: Database, **overrides):
    draft = make_draft(**overrides)
    offer_id, _ = db.upsert_offer(draft, NOW)
    notification_id = db.enqueue_notification(offer_id, draft.dedupe_key, NOW)
    assert notification_id is not None
    return offer_id, notification_id, draft


def test_successful_delivery_marks_notification_sent(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        _, _, draft = enqueue(db)
        webhook = FakeWebhook()
        summary = NotificationQueue(db, webhook).process(now=NOW)

        assert summary.attempted == 1
        assert summary.sent == 1
        notification = db.get_notification(draft.dedupe_key)
        assert notification is not None
        assert notification["status"] == "sent"
        assert notification["discord_message_id"] == "message-1"
        assert db.get_queue() == []
    finally:
        db.close()


def test_transient_failure_is_retried_on_the_next_run(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        _, _, draft = enqueue(db)
        webhook = FakeWebhook([WebhookTransientError("network down")])
        queue = NotificationQueue(db, webhook)

        first = queue.process(now=NOW)
        assert first.failed == 1
        assert first.sent == 0
        notification = db.get_notification(draft.dedupe_key)
        assert notification is not None
        assert notification["status"] == "failed"
        assert notification["attempts"] == 1
        assert db.count_retryable_notifications() == 1

        second = queue.process(now=NOW + timedelta(minutes=15))
        assert second.sent == 1
        final = db.get_notification(draft.dedupe_key)
        assert final is not None
        assert final["status"] == "sent"
        assert webhook.calls == ["Example Game", "Example Game"]
    finally:
        db.close()


def test_permanent_failure_is_not_retried(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        _, _, draft = enqueue(db)
        webhook = FakeWebhook([WebhookPermanentError("HTTP 401")])
        summary = NotificationQueue(db, webhook).process(now=NOW)

        assert summary.permanent_failed == 1
        assert db.count_retryable_notifications() == 0
        assert db.get_queue() == []
        notification = db.get_notification(draft.dedupe_key)
        assert notification is not None
        assert notification["status"] == "failed"
        assert notification["error"].startswith("permanent:")
    finally:
        db.close()


def test_expired_offer_is_not_sent(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        draft = make_draft(end_at=NOW - timedelta(minutes=5), promo_key="expired")
        offer_id, _ = db.upsert_offer(draft, NOW - timedelta(hours=1))
        db.enqueue_notification(
            offer_id, draft.dedupe_key, NOW - timedelta(hours=1)
        )
        webhook = FakeWebhook()
        summary = NotificationQueue(db, webhook).process(now=NOW)

        assert summary.skipped_expired == 1
        assert webhook.calls == []
        assert db.count_retryable_notifications() == 0
    finally:
        db.close()


def test_queue_limit_is_respected(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        for index in range(3):
            enqueue(
                db,
                external_game_id=str(1000 + index),
                promo_key=f"promo-{index}",
                title=f"Game {index}",
            )
        webhook = FakeWebhook()
        summary = NotificationQueue(db, webhook).process(now=NOW, limit=2)
        assert summary.attempted == 2
        assert len(webhook.calls) == 2
        assert db.count_retryable_notifications() == 1
    finally:
        db.close()
