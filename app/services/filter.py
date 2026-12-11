from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from app.models import OfferDraft, OfferType
from app.utils.text import is_http_url


# Conservative title blocklist. A false negative is acceptable; a false positive
# notification is not.
_BLOCKED_TITLE_RE = re.compile(
    r"\b("
    r"dlc|soundtrack|ost|artbook|art\s+book|season\s+pass|expansion|"
    r"add-?on|upgrade|demo|prologue|playtest|beta|benchmark|"
    r"dedicated\s+server|sdk"
    r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FilterDecision:
    valid: bool
    notify: bool
    reason: str


def _reject(reason: str) -> FilterDecision:
    return FilterDecision(valid=False, notify=False, reason=reason)


def evaluate_offer(
    draft: OfferDraft,
    now: datetime,
    *,
    region: str = "PL",
) -> FilterDecision:
    """Apply the project's notification rules to one normalized offer."""
    if (draft.region or "").upper() != region.upper():
        return _reject("region-not-confirmed")

    if not draft.is_game:
        return _reject("not-a-game")
    if draft.is_dlc:
        return _reject("dlc")
    if draft.is_software:
        return _reject("software")
    if draft.is_demo:
        return _reject("demo")
    if _BLOCKED_TITLE_RE.search(draft.title):
        return _reject("blocked-title")

    if draft.is_permanently_free:
        return _reject("permanently-free")
    if draft.original_price is None or draft.original_price <= 0:
        return _reject("no-original-price")
    if draft.currency and draft.currency.upper() != "PLN":
        return _reject("currency-not-pln")
    if not draft.has_free_access:
        return _reject("no-free-access")
    if not is_http_url(draft.claim_url):
        return _reject("invalid-claim-url")

    if draft.offer_type is OfferType.FREE_TO_KEEP:
        if draft.end_at is None:
            return _reject("free-to-keep-without-end-date")
        if draft.current_price is None or draft.current_price > 0.0001:
            return _reject("not-currently-free")
        # A 100%-off promotion is the only safe signal for "free to keep".
        if draft.discount_percent != 100:
            return _reject("not-100-percent")
    else:
        if draft.end_at is None:
            return _reject("free-weekend-without-end-date")

    if draft.end_at is not None and draft.end_at <= now:
        return _reject("expired")
    if draft.start_at is not None and draft.start_at > now:
        return FilterDecision(valid=True, notify=False, reason="upcoming")

    return FilterDecision(valid=True, notify=True, reason="accepted")
