from __future__ import annotations

from datetime import datetime

from app.database import Database
from app.models import OfferDraft


def dedupe_key_for(draft: OfferDraft) -> str:
    """Stable identity of one promotion, not just of one game."""
    return draft.dedupe_key


def ensure_notification(
    db: Database,
    offer_id: int,
    draft: OfferDraft,
    now: datetime,
) -> bool:
    """Create a pending notification unless this promotion was already logged.

    A failed temporary delivery keeps its existing row and is retried by the
    notification queue, so it must not create a second row either.
    """
    if db.has_notification(draft.dedupe_key):
        return False
    return db.enqueue_notification(offer_id, draft.dedupe_key, now) is not None
