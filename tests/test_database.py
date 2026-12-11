from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from app.database import Database
from app.models import OfferStatus
from tests.helpers import NOW, make_draft


def make_db(tmp_path: Path) -> Database:
    return Database(tmp_path / "data" / "freegame_radar.db")


def test_upsert_and_meaningful_state_revision(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    try:
        draft = make_draft()
        offer_id, created = db.upsert_offer(draft, NOW)
        assert created is True
        assert db.get_state_revision() == 1

        offer = db.get_offer(offer_id)
        assert offer is not None
        assert offer.status is OfferStatus.ACTIVE
        assert offer.title == "Example Game"
        assert offer.original_price == 49.99

        first_seen = offer.first_seen_at
        second_id, created_again = db.upsert_offer(draft, NOW + timedelta(minutes=5))
        assert created_again is False
        assert second_id == offer_id
        # last_seen changes, but the persisted revision must not: this avoids a
        # Git commit every 15 minutes for an unchanged offer.
        assert db.get_state_revision() == 1
        refreshed = db.get_offer(offer_id)
        assert refreshed is not None
        assert refreshed.first_seen_at == first_seen
        assert refreshed.last_seen_at > first_seen

        changed = make_draft(title="Example Game Renamed")
        db.upsert_offer(changed, NOW + timedelta(minutes=10))
        assert db.get_state_revision() == 2
    finally:
        db.close()


def test_offers_are_unique_by_dedupe_key(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    try:
        first_id, _ = db.upsert_offer(make_draft(), NOW)
        second_id, _ = db.upsert_offer(make_draft(), NOW)
        assert first_id == second_id
        assert len(db.list_offers()) == 1
    finally:
        db.close()


def test_notification_queue_lifecycle(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    try:
        offer_id, _ = db.upsert_offer(make_draft(), NOW)
        notification_id = db.enqueue_notification(
            offer_id, make_draft().dedupe_key, NOW
        )
        assert notification_id is not None
        assert db.has_notification(make_draft().dedupe_key)
        assert db.enqueue_notification(offer_id, make_draft().dedupe_key, NOW) is None
        assert db.count_retryable_notifications() == 1

        queue = db.get_queue()
        assert len(queue) == 1
        assert queue[0]["notification_id"] == notification_id
        assert queue[0]["title"] == "Example Game"

        db.mark_notification_sent(notification_id, "discord-123", NOW)
        assert db.get_queue() == []
        notification = db.get_notification(make_draft().dedupe_key)
        assert notification is not None
        assert notification["status"] == "sent"
        assert notification["discord_message_id"] == "discord-123"
        assert notification["sent_at"] is not None
    finally:
        db.close()


def test_failed_notification_is_retryable_until_permanent(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    try:
        draft = make_draft()
        offer_id, _ = db.upsert_offer(draft, NOW)
        notification_id = db.enqueue_notification(offer_id, draft.dedupe_key, NOW)
        assert notification_id is not None

        db.mark_notification_failed(notification_id, "temporary network error", NOW)
        notification = db.get_notification(draft.dedupe_key)
        assert notification is not None
        assert notification["status"] == "failed"
        assert notification["attempts"] == 1
        assert db.count_retryable_notifications() == 1
        assert len(db.get_queue()) == 1

        db.mark_notification_failed(
            notification_id, "permanent: HTTP 401", NOW + timedelta(minutes=1)
        )
        assert db.count_retryable_notifications() == 0
        assert db.get_queue() == []
    finally:
        db.close()


def test_database_state_survives_a_new_process(tmp_path: Path) -> None:
    path = tmp_path / "data" / "freegame_radar.db"
    first = Database(path)
    draft = make_draft()
    offer_id, _ = first.upsert_offer(draft, NOW)
    first.enqueue_notification(offer_id, draft.dedupe_key, NOW)
    revision = first.get_state_revision()
    first.close()

    second = Database(path)
    try:
        assert second.get_state_revision() == revision
        offer = second.get_offer_by_dedupe_key(draft.dedupe_key)
        assert offer is not None
        assert offer.id == offer_id
        assert second.has_notification(draft.dedupe_key)
    finally:
        second.close()


def test_expire_offers_only_marks_finished_promotions(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    try:
        short = make_draft(end_at=NOW + timedelta(minutes=1), promo_key="short")
        ongoing = make_draft(
            external_game_id="999",
            promo_key="ongoing",
            end_at=NOW + timedelta(days=2),
        )
        short_id, _ = db.upsert_offer(short, NOW)
        ongoing_id, _ = db.upsert_offer(ongoing, NOW)

        changed = db.expire_offers(NOW + timedelta(minutes=2))
        assert changed == 1
        assert db.get_offer(short_id).status is OfferStatus.EXPIRED  # type: ignore[union-attr]
        assert db.get_offer(ongoing_id).status is OfferStatus.ACTIVE  # type: ignore[union-attr]
        assert db.expire_offers(NOW + timedelta(minutes=2)) == 0
    finally:
        db.close()


def test_scan_runs_do_not_bump_state_revision(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    try:
        run_id = db.log_scan_start("steam", NOW)
        db.log_scan_finish(
            run_id,
            status="success",
            offers_found=3,
            new_offers=1,
            now=NOW + timedelta(seconds=2),
        )
        runs = db.list_scan_runs()
        assert len(runs) == 1
        assert runs[0]["status"] == "success"
        assert runs[0]["offers_found"] == 3
        assert db.get_state_revision() == 0
    finally:
        db.close()


def test_upcoming_offer_status(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    try:
        draft = make_draft(
            start_at=NOW + timedelta(days=1),
            end_at=NOW + timedelta(days=3),
            promo_key="upcoming",
        )
        offer_id, _ = db.upsert_offer(draft, NOW)
        offer = db.get_offer(offer_id)
        assert offer is not None
        assert offer.status is OfferStatus.UPCOMING
    finally:
        db.close()
