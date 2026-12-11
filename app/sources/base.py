from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from app.models import OfferDraft


class SourceError(RuntimeError):
    """A store source is unavailable or returned unusable data."""


class OfferSource(ABC):
    name: str

    @abstractmethod
    def fetch_offers(self, now: datetime) -> list[OfferDraft]:
        """Return normalized offers from this store, without applying filters."""
        raise NotImplementedError
