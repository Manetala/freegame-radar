from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

import feedparser
import httpx

from app.models import OfferDraft, OfferType, Store
from app.services.normalizer import SOFTWARE_GENRES, price_from_minor
from app.sources.base import OfferSource, SourceError
from app.utils.dates import parse_datetime
from app.utils.http import HttpFetcher, build_client

logger = logging.getLogger(__name__)

FREE_TO_KEEP_FEED = "https://www.freesteamgames.now/giveaways.xml?store=steam"
FREE_WEEKEND_FEED = "https://www.freesteamgames.now/giveaways.xml?type=trial"
STEAM_APPDETAILS = "https://store.steampowered.com/api/appdetails"
STEAM_APP_URL = "https://store.steampowered.com/app/{appid}/"

_GUID_RE = re.compile(
    r"offer-steam-(\d+)-([a-z-]+?)-(\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)
_END_DATE_RE = re.compile(
    r"(?:Claim by|Play until)\s+(.+?)(?:\.\s|\.$|$)",
    re.IGNORECASE,
)
_FREE_WEEKEND_RE = re.compile(r'"free_weekend"\s*:\s*true', re.IGNORECASE)


@dataclass(frozen=True)
class SteamCandidate:
    appid: str
    title: str
    offer_type: OfferType
    detail_url: str
    start_at: datetime | None
    end_at: datetime | None
    is_dlc: bool
    is_free_before_paid: bool
    promo_key: str
    guid: str


def _entry_categories(entry: object) -> list[str]:
    categories: list[str] = []
    tags = getattr(entry, "tags", None) or []
    for tag in tags:
        term = tag.get("term") if hasattr(tag, "get") else str(tag)
        if term:
            categories.append(str(term))
    return categories


def _entry_value(entry: object, *names: str) -> str:
    for name in names:
        value = entry.get(name) if hasattr(entry, "get") else None
        if value:
            return str(value)
    return ""


def parse_end_date(summary: str) -> datetime | None:
    match = _END_DATE_RE.search(summary)
    if not match:
        return None
    return parse_datetime(match.group(1).strip())


def parse_steam_rss(xml_text: str, offer_type: OfferType) -> list[SteamCandidate]:
    """Parse a FreeSteamGames.now RSS feed into Steam candidates."""
    parsed = feedparser.parse(xml_text)
    if not parsed.entries and not getattr(parsed, "version", ""):
        # A Cloudflare/HTML error page often arrives with HTTP 200. Treat it as
        # a feed failure instead of silently reporting "no giveaways".
        raise SourceError("response is not a valid RSS/Atom feed")
    candidates: list[SteamCandidate] = []

    for entry in parsed.entries:
        try:
            guid = _entry_value(entry, "id", "guid")
            guid_match = _GUID_RE.search(guid)
            if not guid_match:
                # Trial entries without a Steam app id cannot be verified safely.
                continue

            appid, kind, _date = guid_match.groups()
            summary = _entry_value(entry, "summary", "description")
            categories = _entry_categories(entry)
            category_text = {category.strip().lower() for category in categories}
            title = _entry_value(entry, "title").strip()
            if not appid or not title:
                continue

            is_dlc = "dlc" in category_text or title.lower().endswith("(dlc)")
            is_free_before_paid = (
                "free before paid" in category_text
                or kind.lower() == "free-before-paid"
            )
            if kind.lower() == "trial" or "free trial" in category_text:
                candidate_type = OfferType.FREE_WEEKEND
            else:
                candidate_type = offer_type

            promo_key = guid.split("#")[-1] or f"steam-{appid}-{kind}"
            candidates.append(
                SteamCandidate(
                    appid=appid,
                    title=title,
                    offer_type=candidate_type,
                    detail_url=_entry_value(entry, "link"),
                    start_at=parse_datetime(
                        _entry_value(entry, "published", "updated")
                    ),
                    end_at=parse_end_date(summary),
                    is_dlc=is_dlc,
                    is_free_before_paid=is_free_before_paid,
                    promo_key=promo_key,
                    guid=guid,
                )
            )
        except Exception:  # noqa: BLE001 - one malformed feed item must not stop the feed
            logger.warning("Skipping malformed Steam feed item")
            continue

    return candidates


class SteamSource(OfferSource):
    name = "steam"

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        fetcher: HttpFetcher | None = None,
        country: str = "PL",
        locale: str = "english",
        pause_seconds: float = 0.4,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.country = country.upper()
        self.locale = locale
        self.pause_seconds = pause_seconds
        self._sleep = sleep
        self._owns_client = client is None and fetcher is None
        self.client = client or (fetcher.client if fetcher else build_client())
        self.fetcher = fetcher or HttpFetcher(client=self.client, sleep=sleep)

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def fetch_offers(self, now: datetime) -> list[OfferDraft]:
        feeds = (
            (FREE_TO_KEEP_FEED, OfferType.FREE_TO_KEEP),
            (FREE_WEEKEND_FEED, OfferType.FREE_WEEKEND),
        )
        candidates: list[SteamCandidate] = []
        feed_errors: list[str] = []

        for url, offer_type in feeds:
            try:
                xml_text = self.fetcher.get_text(url)
                candidates.extend(parse_steam_rss(xml_text, offer_type))
            except Exception as exc:  # noqa: BLE001 - one feed can fail independently
                feed_errors.append(type(exc).__name__)
                logger.warning("Steam feed failed (%s)", type(exc).__name__)
                continue

        if feed_errors and len(feed_errors) == len(feeds):
            raise SourceError("both Steam feeds are unavailable")

        offers: list[OfferDraft] = []
        for candidate in candidates:
            try:
                offer = self._confirm(candidate)
            except Exception as exc:  # noqa: BLE001 - skip one unconfirmed item
                logger.warning(
                    "Steam confirmation failed for app %s (%s)",
                    candidate.appid,
                    type(exc).__name__,
                )
                offer = None
            if offer is not None:
                offers.append(offer)
            if self.pause_seconds:
                self._sleep(self.pause_seconds)

        return offers

    def _confirm(self, candidate: SteamCandidate) -> OfferDraft | None:
        if candidate.is_free_before_paid:
            return None

        payload = self.fetcher.get_json(
            STEAM_APPDETAILS,
            params={
                "appids": candidate.appid,
                "cc": self.country,
                "l": self.locale,
            },
        )
        if not isinstance(payload, dict):
            return None
        app_payload = payload.get(candidate.appid)
        if not isinstance(app_payload, dict) or not app_payload.get("success"):
            return None
        app = app_payload.get("data")
        if not isinstance(app, dict):
            return None

        app_type = str(app.get("type") or "").lower()
        if app_type != "game":
            return None

        release = app.get("release_date") or {}
        if isinstance(release, dict) and release.get("coming_soon"):
            return None

        genres = {
            str(genre.get("description", "")).strip().lower()
            for genre in (app.get("genres") or [])
            if isinstance(genre, dict)
        }
        is_software = bool(genres & SOFTWARE_GENRES)

        price = app.get("price_overview")
        if not isinstance(price, dict):
            # Permanently free games have no price overview. They are not paid
            # games becoming free, so they must not be reported.
            return None
        if str(price.get("currency", "")).upper() != "PLN":
            return None

        initial_price = price_from_minor(price.get("initial"))
        if initial_price is None or initial_price <= 0:
            return None

        if candidate.offer_type is OfferType.FREE_TO_KEEP:
            discount = int(price.get("discount_percent") or 0)
            final_formatted = str(price.get("final_formatted") or "").strip().lower()
            final_minor = price.get("final")
            if discount != 100:
                return None
            if final_formatted != "free" and final_minor != 0:
                return None
            current_price = 0.0
            discount_percent = 100
        else:
            if candidate.end_at is None:
                return None
            if not self._steam_page_confirms_free_weekend(candidate.appid):
                return None
            current_price = 0.0
            discount_percent = 0

        title = str(app.get("name") or candidate.title).strip()
        if not title:
            return None

        image_url = app.get("header_image") or app.get("capsule_image")
        claim_url = STEAM_APP_URL.format(appid=candidate.appid)

        return OfferDraft(
            store=Store.STEAM,
            external_game_id=candidate.appid,
            title=title,
            offer_type=candidate.offer_type,
            original_price=initial_price,
            current_price=current_price,
            currency="PLN",
            start_at=candidate.start_at,
            end_at=candidate.end_at,
            claim_url=claim_url,
            image_url=str(image_url) if image_url else None,
            region="PL",
            promo_key=candidate.promo_key,
            source_offer_id=candidate.guid,
            is_game=True,
            is_dlc=candidate.is_dlc,
            is_software=is_software,
            is_demo=False,
            is_permanently_free=False,
            has_free_access=True,
            discount_percent=discount_percent,
        )

    def _steam_page_confirms_free_weekend(self, appid: str) -> bool:
        url = STEAM_APP_URL.format(appid=appid)
        html = self.fetcher.get_text(
            url,
            params={"cc": self.country.lower(), "l": "english"},
        )
        return bool(_FREE_WEEKEND_RE.search(html))
