from __future__ import annotations

import re
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.utils.dates import ensure_utc


class Store(str, Enum):
    STEAM = "steam"
    EPIC = "epic"

    @property
    def display_name(self) -> str:
        return {
            Store.STEAM: "Steam",
            Store.EPIC: "Epic Games Store",
        }[self]


class OfferType(str, Enum):
    FREE_TO_KEEP = "free_to_keep"
    FREE_WEEKEND = "free_weekend"

    @property
    def display_name(self) -> str:
        return {
            OfferType.FREE_TO_KEEP: "Навсегда бесплатно (Free to Keep)",
            OfferType.FREE_WEEKEND: "Бесплатные выходные / Free Trial",
        }[self]


class OfferStatus(str, Enum):
    ACTIVE = "active"
    UPCOMING = "upcoming"
    EXPIRED = "expired"


class NotificationStatus(str, Enum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


_SAFE_KEY_PART = re.compile(r"[^A-Za-z0-9._:-]+")


def _safe_part(value: str, limit: int = 96) -> str:
    cleaned = _SAFE_KEY_PART.sub("-", value).strip("-")
    return (cleaned or "na")[:limit]


class OfferDraft(BaseModel):
    """A normalized offer produced by a store adapter, before filtering."""

    model_config = ConfigDict(extra="ignore")

    store: Store
    external_game_id: str
    title: str
    offer_type: OfferType
    original_price: float | None = None
    current_price: float | None = None
    currency: str = "PLN"
    start_at: datetime | None = None
    end_at: datetime | None = None
    claim_url: str
    image_url: str | None = None
    region: str = "PL"
    promo_key: str
    source_offer_id: str | None = None

    is_game: bool = True
    is_dlc: bool = False
    is_software: bool = False
    is_demo: bool = False
    is_permanently_free: bool = False
    has_free_access: bool = True
    discount_percent: int = 100

    @field_validator("start_at", "end_at")
    @classmethod
    def _utc_datetimes(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None

    @property
    def dedupe_key(self) -> str:
        return ":".join(
            (
                self.store.value,
                _safe_part(self.external_game_id),
                self.offer_type.value,
                _safe_part(self.promo_key),
            )
        )


class OfferRecord(BaseModel):
    """An offer as stored in SQLite."""

    model_config = ConfigDict(extra="ignore")

    id: int
    store: Store
    external_game_id: str
    title: str
    offer_type: OfferType
    original_price: float | None
    current_price: float | None
    currency: str
    start_at: datetime | None
    end_at: datetime | None
    claim_url: str
    image_url: str | None
    region: str
    first_seen_at: datetime
    last_seen_at: datetime
    status: OfferStatus
    dedupe_key: str
    source_offer_id: str | None = None
    promo_key: str | None = None
