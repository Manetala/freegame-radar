from __future__ import annotations

from datetime import timedelta

from app.database import Database
from app.models import OfferType, Store
from app.services.deduplicator import ensure_notification
from app.services.scanner import Scanner
from app.sources.base import OfferSource
from tests.helpers import NOW, make_draft


class FakeSource(OfferSource):
    def __init__(self, name: str, drafts: list, error: Exception | None = None) -> None:
        self.name = name
        self._drafts = drafts
        self._error = error

    def fetch_offers(self, now):
        if self._error is not None:
            raise self._error
        return list(self._drafts)


def test_one_promotion_produces_one_notification(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        draft = make_draft()
        offer_id, _ = db.upsert_offer(draft, NOW)
        assert ensure_notification(db, offer_id, draft, NOW) is True
        assert ensure_notification(db, offer_id, draft, NOW) is False
        assert db.count_retryable_notifications() == 1
    finally:
        db.close()


def test_a_new_promotion_on_the_same_game_notifies_again(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        first = make_draft(promo_key="winter-2026")
        offer_id, _ = db.upsert_offer(first, NOW)
        assert ensure_notification(db, offer_id, first, NOW) is True

        second = make_draft(
            promo_key="summer-2027",
            start_at=NOW + timedelta(days=180),
            end_at=NOW + timedelta(days=190),
        )
        second_id, created = db.upsert_offer(second, NOW)
        assert created is True
        assert second_id != offer_id
        assert ensure_notification(db, second_id, second, NOW) is True
        assert db.count_retryable_notifications() == 2
    finally:
        db.close()


def test_free_to_keep_and_free_weekend_are_distinct_promotions(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        keep = make_draft(promo_key="same-period")
        weekend = make_draft(
            offer_type=OfferType.FREE_WEEKEND,
            promo_key="same-period",
            discount_percent=0,
        )
        assert keep.dedupe_key != weekend.dedupe_key
        keep_id, _ = db.upsert_offer(keep, NOW)
        weekend_id, _ = db.upsert_offer(weekend, NOW)
        assert keep_id != weekend_id
        assert ensure_notification(db, keep_id, keep, NOW) is True
        assert ensure_notification(db, weekend_id, weekend, NOW) is True
        assert db.count_retryable_notifications() == 2
    finally:
        db.close()


def test_scanner_does_not_repeat_a_notification_on_rescan(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        draft = make_draft()
        source = FakeSource("steam", [draft, draft])
        scanner = Scanner(db, [source])
        first = scanner.scan(now=NOW)
        assert first.notifications_enqueued == 1
        assert first.new_offers == 1

        second = scanner.scan(now=NOW)
        assert second.notifications_enqueued == 0
        assert second.new_offers == 0
        assert db.count_retryable_notifications() == 1
        assert len(db.list_offers()) == 1
    finally:
        db.close()


def test_new_period_after_previous_notification_is_allowed(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        old = make_draft(promo_key="period-one")
        new = make_draft(
            promo_key="period-two",
            start_at=NOW - timedelta(hours=1),
            end_at=NOW + timedelta(days=9),
        )
        source = FakeSource("steam", [old])
        scanner = Scanner(db, [source])
        scanner.scan(now=NOW)

        source._drafts = [new]
        summary = scanner.scan(now=NOW)
        assert summary.notifications_enqueued == 1
        assert db.count_retryable_notifications() == 2
    finally:
        db.close()


def test_dedupe_key_is_store_specific() -> None:
    steam = make_draft()
    epic = make_draft(store=Store.EPIC)
    assert steam.dedupe_key != epic.dedupe_key
