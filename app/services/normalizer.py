from __future__ import annotations

from datetime import datetime

from app.models import OfferDraft, OfferStatus, OfferType


SOFTWARE_GENRES = {
    "utilities",
    "design & illustration",
    "animation & modeling",
    "audio production",
    "video production",
    "web publishing",
    "software training",
    "photo editing",
    "game development",
}


def price_from_minor(value: object, decimals: int = 2) -> float | None:
    try:
        minor = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return minor / (10**decimals)


def normalize_decimals(currency_info: object) -> int:
    if isinstance(currency_info, dict):
        try:
            return int(currency_info.get("decimals", 2))
        except (TypeError, ValueError):
            return 2
    return 2


def offer_type_from_kind(kind: str) -> OfferType:
    return (
        OfferType.FREE_WEEKEND
        if kind.lower() in {"trial", "free-trial", "free_trial", "weekend"}
        else OfferType.FREE_TO_KEEP
    )


def status_for(draft: OfferDraft, now: datetime) -> OfferStatus:
    if draft.end_at is not None and draft.end_at <= now:
        return OfferStatus.EXPIRED
    if draft.start_at is not None and draft.start_at > now:
        return OfferStatus.UPCOMING
    return OfferStatus.ACTIVE
