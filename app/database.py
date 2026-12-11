from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from app.models import OfferDraft, OfferRecord, OfferStatus
from app.utils.dates import to_iso_utc


SCHEMA = """
CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store TEXT NOT NULL,
    external_game_id TEXT NOT NULL,
    title TEXT NOT NULL,
    offer_type TEXT NOT NULL,
    original_price REAL,
    current_price REAL,
    currency TEXT,
    start_at TEXT,
    end_at TEXT,
    claim_url TEXT NOT NULL,
    image_url TEXT,
    region TEXT NOT NULL DEFAULT 'PL',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    dedupe_key TEXT NOT NULL UNIQUE,
    source_offer_id TEXT,
    promo_key TEXT
);

CREATE TABLE IF NOT EXISTS notification_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
    dedupe_key TEXT NOT NULL UNIQUE,
    sent_at TEXT,
    discord_message_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_attempt_at TEXT
);

CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    offers_found INTEGER NOT NULL DEFAULT 0,
    new_offers INTEGER NOT NULL DEFAULT 0,
    error TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_offers_game
    ON offers (store, external_game_id);
CREATE INDEX IF NOT EXISTS idx_offers_store_type
    ON offers (store, offer_type);
CREATE INDEX IF NOT EXISTS idx_offers_status_end
    ON offers (status, end_at);
CREATE INDEX IF NOT EXISTS idx_notification_status
    ON notification_log (status);
CREATE INDEX IF NOT EXISTS idx_scan_runs_store_started
    ON scan_runs (store, started_at);
"""


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._memory = str(path) == ":memory:"
        if not self._memory:
            self.path.parent.mkdir(parents=True, exist_ok=True)

        self.conn = sqlite3.connect(
            ":memory:" if self._memory else str(self.path),
            timeout=10.0,
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA journal_mode=DELETE")
        self.initialize()

    # ------------------------------------------------------------------
    # Schema / state
    # ------------------------------------------------------------------
    def initialize(self) -> None:
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('state_revision', '0')"
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('schema_version', '1')"
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        self.conn.commit()

    def get_state_revision(self) -> int:
        raw = self.get_setting("state_revision", "0") or "0"
        try:
            return int(raw)
        except ValueError:
            return 0

    def _bump_state_revision(self) -> int:
        self.conn.execute(
            """
            INSERT INTO settings (key, value) VALUES ('state_revision', '1')
            ON CONFLICT(key) DO UPDATE
                SET value = CAST(CAST(settings.value AS INTEGER) + 1 AS TEXT)
            """
        )
        return self.get_state_revision()

    # ------------------------------------------------------------------
    # Offers
    # ------------------------------------------------------------------
    @staticmethod
    def _status_for(draft: OfferDraft, now: datetime) -> OfferStatus:
        if draft.end_at is not None and draft.end_at <= now:
            return OfferStatus.EXPIRED
        if draft.start_at is not None and draft.start_at > now:
            return OfferStatus.UPCOMING
        return OfferStatus.ACTIVE

    def upsert_offer(self, draft: OfferDraft, now: datetime) -> tuple[int, bool]:
        """Insert or refresh an offer. Returns ``(offer_id, created)``.

        ``last_seen_at`` is always refreshed, but the persisted state revision is
        bumped only when something meaningful changed. This prevents a Git
        commit every 15 minutes just because an offer was observed again.
        """
        now_iso = to_iso_utc(now)
        status = self._status_for(draft, now)
        dedupe_key = draft.dedupe_key

        row = self.conn.execute(
            "SELECT * FROM offers WHERE dedupe_key = ?", (dedupe_key,)
        ).fetchone()

        if row is None:
            cursor = self.conn.execute(
                """
                INSERT INTO offers (
                    store, external_game_id, title, offer_type,
                    original_price, current_price, currency,
                    start_at, end_at, claim_url, image_url, region,
                    first_seen_at, last_seen_at, status, dedupe_key,
                    source_offer_id, promo_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    draft.store.value,
                    draft.external_game_id,
                    draft.title,
                    draft.offer_type.value,
                    draft.original_price,
                    draft.current_price,
                    draft.currency,
                    to_iso_utc(draft.start_at) if draft.start_at else None,
                    to_iso_utc(draft.end_at) if draft.end_at else None,
                    draft.claim_url,
                    draft.image_url,
                    draft.region,
                    now_iso,
                    now_iso,
                    status.value,
                    dedupe_key,
                    draft.source_offer_id,
                    draft.promo_key,
                ),
            )
            self._bump_state_revision()
            self.conn.commit()
            return int(cursor.lastrowid), True

        meaningful = (
            row["title"] != draft.title
            or row["offer_type"] != draft.offer_type.value
            or row["original_price"] != draft.original_price
            or row["current_price"] != draft.current_price
            or row["currency"] != draft.currency
            or row["start_at"]
            != (to_iso_utc(draft.start_at) if draft.start_at else None)
            or row["end_at"] != (to_iso_utc(draft.end_at) if draft.end_at else None)
            or row["claim_url"] != draft.claim_url
            or row["image_url"] != draft.image_url
            or row["region"] != draft.region
            or row["status"] != status.value
            or row["source_offer_id"] != draft.source_offer_id
            or row["promo_key"] != draft.promo_key
        )

        self.conn.execute(
            """
            UPDATE offers SET
                title = ?, offer_type = ?, original_price = ?, current_price = ?,
                currency = ?, start_at = ?, end_at = ?, claim_url = ?,
                image_url = ?, region = ?, last_seen_at = ?, status = ?,
                source_offer_id = ?, promo_key = ?
            WHERE id = ?
            """,
            (
                draft.title,
                draft.offer_type.value,
                draft.original_price,
                draft.current_price,
                draft.currency,
                to_iso_utc(draft.start_at) if draft.start_at else None,
                to_iso_utc(draft.end_at) if draft.end_at else None,
                draft.claim_url,
                draft.image_url,
                draft.region,
                now_iso,
                status.value,
                draft.source_offer_id,
                draft.promo_key,
                row["id"],
            ),
        )
        if meaningful:
            self._bump_state_revision()
        self.conn.commit()
        return int(row["id"]), False

    def get_offer(self, offer_id: int) -> OfferRecord | None:
        row = self.conn.execute(
            "SELECT * FROM offers WHERE id = ?", (offer_id,)
        ).fetchone()
        return OfferRecord.model_validate(dict(row)) if row else None

    def get_offer_by_dedupe_key(self, dedupe_key: str) -> OfferRecord | None:
        row = self.conn.execute(
            "SELECT * FROM offers WHERE dedupe_key = ?", (dedupe_key,)
        ).fetchone()
        return OfferRecord.model_validate(dict(row)) if row else None

    def list_offers(self) -> list[OfferRecord]:
        rows = self.conn.execute("SELECT * FROM offers ORDER BY id").fetchall()
        return [OfferRecord.model_validate(dict(row)) for row in rows]

    def expire_offers(self, now: datetime) -> int:
        cursor = self.conn.execute(
            """
            UPDATE offers SET status = 'expired'
            WHERE end_at IS NOT NULL AND end_at <= ? AND status != 'expired'
            """,
            (to_iso_utc(now),),
        )
        changed = cursor.rowcount or 0
        if changed:
            self._bump_state_revision()
        self.conn.commit()
        return changed

    # ------------------------------------------------------------------
    # Notifications
    # ------------------------------------------------------------------
    def has_notification(self, dedupe_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM notification_log WHERE dedupe_key = ?", (dedupe_key,)
        ).fetchone()
        return row is not None

    def enqueue_notification(
        self, offer_id: int, dedupe_key: str, now: datetime
    ) -> int | None:
        if self.has_notification(dedupe_key):
            return None
        cursor = self.conn.execute(
            """
            INSERT INTO notification_log (
                offer_id, dedupe_key, status, attempts, created_at
            ) VALUES (?, ?, 'pending', 0, ?)
            """,
            (offer_id, dedupe_key, to_iso_utc(now)),
        )
        self._bump_state_revision()
        self.conn.commit()
        return int(cursor.lastrowid)

    def get_queue(
        self, limit: int = 20, max_attempts: int = 10
    ) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT
                n.id AS notification_id,
                n.attempts AS notification_attempts,
                o.*
            FROM notification_log n
            JOIN offers o ON o.id = n.offer_id
            WHERE n.status IN ('pending', 'failed')
              AND COALESCE(n.error, '') NOT LIKE 'permanent:%'
              AND n.attempts < ?
            ORDER BY n.id ASC
            LIMIT ?
            """,
            (max_attempts, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def count_retryable_notifications(self, max_attempts: int = 10) -> int:
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS count FROM notification_log
            WHERE status IN ('pending', 'failed')
              AND COALESCE(error, '') NOT LIKE 'permanent:%'
              AND attempts < ?
            """,
            (max_attempts,),
        ).fetchone()
        return int(row["count"])

    def mark_notification_sent(
        self, notification_id: int, message_id: str | None, now: datetime
    ) -> None:
        self.conn.execute(
            """
            UPDATE notification_log SET
                status = 'sent', sent_at = ?, discord_message_id = ?,
                error = NULL, last_attempt_at = ?
            WHERE id = ?
            """,
            (to_iso_utc(now), message_id, to_iso_utc(now), notification_id),
        )
        self._bump_state_revision()
        self.conn.commit()

    def mark_notification_failed(
        self, notification_id: int, error: str, now: datetime
    ) -> None:
        self.conn.execute(
            """
            UPDATE notification_log SET
                status = 'failed', error = ?, attempts = attempts + 1,
                last_attempt_at = ?
            WHERE id = ?
            """,
            (error, to_iso_utc(now), notification_id),
        )
        self._bump_state_revision()
        self.conn.commit()

    def get_notification(self, dedupe_key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM notification_log WHERE dedupe_key = ?", (dedupe_key,)
        ).fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------------
    # Scan runs
    # ------------------------------------------------------------------
    def log_scan_start(self, store: str, now: datetime) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO scan_runs (store, started_at, status)
            VALUES (?, ?, 'running')
            """,
            (store, to_iso_utc(now)),
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def log_scan_finish(
        self,
        run_id: int,
        *,
        status: str,
        offers_found: int = 0,
        new_offers: int = 0,
        error: str | None = None,
        now: datetime | None = None,
    ) -> None:
        from app.utils.dates import utc_now

        self.conn.execute(
            """
            UPDATE scan_runs SET
                finished_at = ?, status = ?, offers_found = ?,
                new_offers = ?, error = ?
            WHERE id = ?
            """,
            (
                to_iso_utc(now or utc_now()),
                status,
                offers_found,
                new_offers,
                error,
                run_id,
            ),
        )
        self.conn.commit()

    def list_scan_runs(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM scan_runs ORDER BY id").fetchall()
        return [dict(row) for row in rows]
