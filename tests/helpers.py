from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models import OfferDraft, OfferRecord, OfferStatus, OfferType, Store

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def make_draft(**overrides: object) -> OfferDraft:
    values: dict[str, object] = {
        "store": Store.STEAM,
        "external_game_id": "204450",
        "title": "Example Game",
        "offer_type": OfferType.FREE_TO_KEEP,
        "original_price": 49.99,
        "current_price": 0.0,
        "currency": "PLN",
        "start_at": NOW - timedelta(days=1),
        "end_at": NOW + timedelta(days=2),
        "claim_url": "https://store.steampowered.com/app/204450/",
        "image_url": "https://cdn.example.com/header.jpg",
        "region": "PL",
        "promo_key": "steam-204450-keep-2026-12-09",
        "source_offer_id": "offer-steam-204450-keep-2026-12-09",
        "is_game": True,
        "is_dlc": False,
        "is_software": False,
        "is_demo": False,
        "is_permanently_free": False,
        "has_free_access": True,
        "discount_percent": 100,
    }
    values.update(overrides)
    return OfferDraft.model_validate(values)


def make_record(**overrides: object) -> OfferRecord:
    values: dict[str, object] = {
        "id": 1,
        "store": Store.STEAM,
        "external_game_id": "204450",
        "title": "Example Game",
        "offer_type": OfferType.FREE_TO_KEEP,
        "original_price": 49.99,
        "current_price": 0.0,
        "currency": "PLN",
        "start_at": NOW - timedelta(days=1),
        "end_at": NOW + timedelta(days=2),
        "claim_url": "https://store.steampowered.com/app/204450/",
        "image_url": "https://cdn.example.com/header.jpg",
        "region": "PL",
        "first_seen_at": NOW - timedelta(days=1),
        "last_seen_at": NOW,
        "status": OfferStatus.ACTIVE,
        "dedupe_key": "steam:204450:free_to_keep:steam-204450-keep-2026-12-09",
        "source_offer_id": "offer-steam-204450-keep-2026-12-09",
        "promo_key": "steam-204450-keep-2026-12-09",
    }
    values.update(overrides)
    return OfferRecord.model_validate(values)


def make_free_weekend_draft(**overrides: object) -> OfferDraft:
    values: dict[str, object] = {
        "offer_type": OfferType.FREE_WEEKEND,
        "external_game_id": "1623730",
        "title": "Example Weekend",
        "promo_key": "steam-1623730-trial-2026-12-10",
        "source_offer_id": "offer-steam-1623730-trial-2026-12-10",
        "claim_url": "https://store.steampowered.com/app/1623730/",
        "discount_percent": 0,
    }
    values.update(overrides)
    return make_draft(**values)
