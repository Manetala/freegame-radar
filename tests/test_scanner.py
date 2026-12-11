from __future__ import annotations

from app.database import Database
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


def test_dry_run_writes_nothing(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        source = FakeSource("steam", [make_draft()])
        summary = Scanner(db, [source]).scan(now=NOW, dry_run=True)
        assert summary.notifications_enqueued == 1
        assert summary.new_offers == 0
        assert db.list_offers() == []
        assert db.list_scan_runs() == []
        assert db.count_retryable_notifications() == 0
    finally:
        db.close()


def test_one_failing_store_does_not_block_the_other(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        epic_draft = make_draft(
            store="epic",
            external_game_id="epic-1",
            promo_key="epic-promo",
            claim_url="https://store.epicgames.com/pl/p/example",
        )
        sources = [
            FakeSource("steam", [], error=RuntimeError("steam is down")),
            FakeSource("epic", [epic_draft]),
        ]
        summary = Scanner(db, sources).scan(now=NOW)

        assert summary.all_failed is False
        assert [store.status for store in summary.stores] == ["error", "success"]
        assert summary.errors == ["steam: steam is down"]
        assert summary.notifications_enqueued == 1
        assert len(db.list_offers()) == 1
    finally:
        db.close()


def test_all_stores_failing_is_reported(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        sources = [
            FakeSource("steam", [], error=RuntimeError("down")),
            FakeSource("epic", [], error=RuntimeError("down")),
        ]
        summary = Scanner(db, sources).scan(now=NOW)
        assert summary.all_failed is True
        assert len(summary.errors) == 2
        assert db.count_retryable_notifications() == 0
    finally:
        db.close()


def test_scan_runs_are_recorded_per_store(tmp_path) -> None:
    db = Database(tmp_path / "radar.db")
    try:
        sources = [FakeSource("steam", [make_draft()])]
        Scanner(db, sources).scan(now=NOW)
        runs = db.list_scan_runs()
        assert len(runs) == 1
        assert runs[0]["store"] == "steam"
        assert runs[0]["status"] == "success"
        assert runs[0]["offers_found"] == 1
        assert runs[0]["new_offers"] == 1
    finally:
        db.close()
