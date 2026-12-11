from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.database import Database
from app.models import OfferRecord
from app.utils.dates import ensure_utc, utc_now
from app.utils.logging import redact

logger = logging.getLogger(__name__)


class OfferSender(Protocol):
    def send_offer(self, offer: OfferRecord, now: datetime) -> str | None: ...


@dataclass
class DeliverySummary:
    attempted: int = 0
    sent: int = 0
    failed: int = 0
    permanent_failed: int = 0
    skipped_expired: int = 0


class NotificationQueue:
    def __init__(
        self,
        db: Database,
        webhook: OfferSender,
        *,
        max_attempts: int = 10,
    ) -> None:
        self.db = db
        self.webhook = webhook
        self.max_attempts = max_attempts

    def process(
        self,
        now: datetime | None = None,
        *,
        limit: int = 20,
    ) -> DeliverySummary:
        from app.notifications.discord_webhook import (
            WebhookPermanentError,
            WebhookTransientError,
        )

        now = ensure_utc(now or utc_now())
        summary = DeliverySummary()

        for row in self.db.get_queue(limit, max_attempts=self.max_attempts):
            summary.attempted += 1
            notification_id = int(row["notification_id"])
            offer = OfferRecord.model_validate(row)

            if offer.end_at is not None and offer.end_at <= now:
                self.db.mark_notification_failed(
                    notification_id,
                    "permanent: offer expired before delivery",
                    now,
                )
                summary.permanent_failed += 1
                summary.skipped_expired += 1
                logger.warning(
                    "Notification for %s is no longer valid (offer expired)",
                    offer.title,
                )
                continue

            try:
                message_id = self.webhook.send_offer(offer, now)
            except WebhookPermanentError as exc:
                error = f"permanent: {redact(str(exc))}"[:500]
                self.db.mark_notification_failed(notification_id, error, now)
                summary.permanent_failed += 1
                logger.error(
                    "Discord rejected notification for %s: %s",
                    offer.title,
                    error,
                )
            except WebhookTransientError as exc:
                error = redact(str(exc))[:500]
                self.db.mark_notification_failed(notification_id, error, now)
                summary.failed += 1
                logger.warning(
                    "Discord delivery failed for %s, left in queue: %s",
                    offer.title,
                    error,
                )
            except Exception as exc:  # noqa: BLE001 - keep queue alive on unknown errors
                error = redact(str(exc))[:500]
                self.db.mark_notification_failed(notification_id, error, now)
                summary.failed += 1
                logger.error(
                    "Unexpected Discord error for %s, left in queue: %s",
                    offer.title,
                    error,
                )
            else:
                self.db.mark_notification_sent(notification_id, message_id, now)
                summary.sent += 1
                logger.info("Notification sent for %s", offer.title)

        logger.info(
            "Notification queue: attempted=%s sent=%s failed=%s permanent=%s",
            summary.attempted,
            summary.sent,
            summary.failed,
            summary.permanent_failed,
        )
        return summary
