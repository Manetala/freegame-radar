from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx

from app.models import OfferDraft, OfferType, Store
from app.services.normalizer import normalize_decimals, price_from_minor
from app.sources.base import OfferSource, SourceError
from app.utils.dates import parse_datetime, to_iso_utc
from app.utils.http import FetchError, HttpFetcher, build_client

logger = logging.getLogger(__name__)

EPIC_FREE_GAMES_URL = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
)

_IMAGE_PRIORITY = (
    "OfferImageWide",
    "DieselStoreFrontWide",
    "Thumbnail",
    "OfferImageTall",
)


def _iter_promotions(
    groups: object,
) -> list[tuple[datetime, datetime, int]]:
    promotions: list[tuple[datetime, datetime, int]] = []
    if not isinstance(groups, list):
        return promotions
    for group in groups:
        if not isinstance(group, dict):
            continue
        offers = group.get("promotionalOffers")
        if not isinstance(offers, list):
            continue
        for promo in offers:
            if not isinstance(promo, dict):
                continue
            start = parse_datetime(promo.get("startDate"))
            end = parse_datetime(promo.get("endDate"))
            if start is None or end is None:
                continue
            setting = promo.get("discountSetting")
            percentage = 0
            if isinstance(setting, dict):
                try:
                    percentage = int(setting.get("discountPercentage", 0) or 0)
                except (TypeError, ValueError):
                    percentage = 0
            promotions.append((start, end, percentage))
    return promotions


def _epic_image(element: dict[str, Any]) -> str | None:
    images = element.get("keyImages")
    if not isinstance(images, list):
        return None
    by_type: dict[str, str] = {}
    for image in images:
        if not isinstance(image, dict):
            continue
        kind = str(image.get("type") or "")
        url = str(image.get("url") or "")
        if kind and url.startswith("http"):
            by_type.setdefault(kind, url)
    for kind in _IMAGE_PRIORITY:
        if kind in by_type:
            return by_type[kind]
    return None


def _epic_claim_url(element: dict[str, Any]) -> str | None:
    candidates: list[str] = []

    mappings = element.get("offerMappings")
    if isinstance(mappings, list):
        for mapping in mappings:
            if isinstance(mapping, dict) and mapping.get("pageSlug"):
                candidates.append(str(mapping["pageSlug"]))

    catalog = element.get("catalogNs")
    if isinstance(catalog, dict):
        mappings = catalog.get("mappings")
        if isinstance(mappings, list):
            for mapping in mappings:
                if isinstance(mapping, dict) and mapping.get("pageSlug"):
                    candidates.append(str(mapping["pageSlug"]))

    product_slug = element.get("productSlug")
    if isinstance(product_slug, str) and product_slug and product_slug != "[]":
        candidates.append(product_slug)

    for slug in candidates:
        slug = slug.strip().strip("/")
        if not slug or slug == "[]":
            continue
        # "game/home" and "game" both point to the store page.
        slug = slug.split("/")[0]
        if slug:
            return f"https://store.epicgames.com/pl/p/{slug}"
    return None


class EpicSource(OfferSource):
    name = "epic"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        fetcher: HttpFetcher | None = None,
        country: str = "PL",
        locale: str = "pl-PL",
        endpoint: str = EPIC_FREE_GAMES_URL,
    ) -> None:
        self.country = country.upper()
        self.locale = locale
        self.endpoint = endpoint
        self._owns_client = client is None and fetcher is None
        self.client = client or (fetcher.client if fetcher else build_client())
        self.fetcher = fetcher or HttpFetcher(client=self.client)

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def fetch_offers(self, now: datetime) -> list[OfferDraft]:
        try:
            payload = self.fetcher.get_json(
                self.endpoint,
                params={
                    "locale": self.locale,
                    "country": self.country,
                    "allowCountries": self.country,
                },
            )
        except FetchError as exc:
            raise SourceError("Epic promotions endpoint is unavailable") from exc

        if not isinstance(payload, dict):
            raise SourceError("Epic promotions endpoint returned an invalid payload")

        try:
            elements = payload["data"]["Catalog"]["searchStore"]["elements"]
        except (KeyError, TypeError) as exc:
            raise SourceError("Epic promotions payload has an unexpected shape") from exc

        if not isinstance(elements, list):
            raise SourceError("Epic promotions payload has no elements list")

        offers: list[OfferDraft] = []
        for element in elements:
            try:
                draft = self._parse_element(element, now)
            except Exception as exc:  # noqa: BLE001 - one bad element must not stop the rest
                logger.warning("Skipping malformed Epic element (%s)", type(exc).__name__)
                continue
            if draft is not None:
                offers.append(draft)
        return offers

    def _parse_element(self, element: object, now: datetime) -> OfferDraft | None:
        if not isinstance(element, dict):
            return None
        if str(element.get("offerType") or "") != "BASE_GAME":
            return None
        if str(element.get("status") or "").upper() == "INACTIVE":
            return None

        categories = {
            str(item.get("path"))
            for item in (element.get("categories") or [])
            if isinstance(item, dict)
        }
        if "games" not in categories:
            return None
        if "addons" in categories or "bundles" in categories:
            return None

        title = str(element.get("title") or "").strip()
        if not title or "mystery" in title.lower():
            # Unrevealed mystery placeholders cannot be confirmed yet.
            return None

        price = element.get("price")
        total = price.get("totalPrice") if isinstance(price, dict) else None
        if not isinstance(total, dict):
            return None
        try:
            original_minor = int(total.get("originalPrice") or 0)
            discount_minor = int(total.get("discountPrice") or 0)
        except (TypeError, ValueError):
            return None
        currency = str(total.get("currencyCode") or "").upper()
        if original_minor <= 0 or currency != "PLN":
            return None
        decimals = normalize_decimals(total.get("currencyInfo"))

        promotions = element.get("promotions")
        if not isinstance(promotions, dict):
            return None
        current = _iter_promotions(promotions.get("promotionalOffers"))
        upcoming = _iter_promotions(promotions.get("upcomingPromotionalOffers"))

        selected: tuple[datetime, datetime, int, bool] | None = None
        for start, end, percentage in current:
            if not (start <= now < end):
                continue
            # The authoritative signal is the final price. Epic sometimes puts
            # 0% in discountSetting even for a 100%-off giveaway, so the
            # percentage alone must never mark a paid game as free.
            if discount_minor == 0:
                selected = (start, end, percentage, True)
                break

        if selected is None:
            for start, end, percentage in upcoming:
                if start <= now:
                    continue
                # Epic uses 0% in the promo metadata for a 100%-off giveaway.
                if percentage in (0, 100):
                    selected = (start, end, percentage, False)
                    break

        if selected is None:
            return None

        start, end, percentage, is_active = selected
        claim_url = _epic_claim_url(element)
        if not claim_url:
            return None

        external_id = str(element.get("id") or element.get("urlSlug") or "").strip()
        if not external_id:
            return None

        image_url = _epic_image(element)
        original_price = price_from_minor(original_minor, decimals)
        if original_price is None or original_price <= 0:
            return None

        promo_key = (
            start.strftime("%Y%m%dT%H%M")
            + "-"
            + end.strftime("%Y%m%dT%H%M")
        )

        return OfferDraft(
            store=Store.EPIC,
            external_game_id=external_id,
            title=title,
            offer_type=OfferType.FREE_TO_KEEP,
            original_price=original_price,
            current_price=0.0,
            currency="PLN",
            start_at=start,
            end_at=end,
            claim_url=claim_url,
            image_url=image_url,
            region="PL",
            promo_key=promo_key,
            source_offer_id=str(element.get("id") or ""),
            is_game=True,
            is_dlc=False,
            is_software=False,
            is_demo=False,
            is_permanently_free=False,
            has_free_access=True,
            discount_percent=100 if (is_active or percentage in (0, 100)) else percentage,
        )
