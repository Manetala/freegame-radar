from __future__ import annotations

import copy
import json

import httpx
import pytest

from app.models import OfferType, Store
from app.sources.base import SourceError
from app.sources.epic import EPIC_FREE_GAMES_URL, EpicSource
from app.utils.http import HttpFetcher
from tests.helpers import NOW

CURRENT_START = "2026-12-10T16:00:00.000Z"
CURRENT_END = "2026-12-17T16:00:00.000Z"
UPCOMING_START = "2026-12-17T16:00:00.000Z"
UPCOMING_END = "2026-12-24T16:00:00.000Z"


def element(
    *,
    element_id: str = "abc123",
    title: str = "Example Epic Game",
    offer_type: str = "BASE_GAME",
    original: int = 11999,
    discount: int = 0,
    currency: str = "PLN",
    slug: str = "example-epic-game",
    current: bool = True,
    upcoming: bool = False,
    percentage: int = 0,
    categories: list[str] | None = None,
    status: str = "ACTIVE",
) -> dict:
    current_offers = []
    if current:
        current_offers.append(
            {
                "startDate": CURRENT_START,
                "endDate": CURRENT_END,
                "discountSetting": {"discountPercentage": percentage},
            }
        )
    upcoming_offers = []
    if upcoming:
        upcoming_offers.append(
            {
                "startDate": UPCOMING_START,
                "endDate": UPCOMING_END,
                "discountSetting": {"discountPercentage": percentage},
            }
        )
    return {
        "id": element_id,
        "title": title,
        "offerType": offer_type,
        "status": status,
        "categories": [{"path": item} for item in (categories or ["games"])],
        "price": {
            "totalPrice": {
                "originalPrice": original,
                "discountPrice": discount,
                "currencyCode": currency,
                "currencyInfo": {"decimals": 2},
            }
        },
        "promotions": {
            "promotionalOffers": [
                {
                    "promotionalOffers": current_offers,
                }
            ]
            if current_offers
            else [],
            "upcomingPromotionalOffers": [
                {
                    "promotionalOffers": upcoming_offers,
                }
            ]
            if upcoming_offers
            else [],
        },
        "keyImages": [
            {"type": "Thumbnail", "url": "https://cdn.example.com/small.jpg"},
            {
                "type": "OfferImageWide",
                "url": "https://cdn.example.com/wide.jpg",
            },
        ],
        "catalogNs": {"mappings": [{"pageSlug": slug}]},
        "productSlug": slug,
    }


def payload(elements: list[dict]) -> dict:
    return {
        "data": {
            "Catalog": {
                "searchStore": {
                    "elements": elements,
                }
            }
        }
    }


def make_source(elements: list[dict]) -> tuple[EpicSource, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200, content=json.dumps(payload(elements)).encode("utf-8")
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fetcher = HttpFetcher(client, retries=0, sleep=lambda _: None)
    return EpicSource(fetcher=fetcher), requests


def test_current_free_game_is_parsed() -> None:
    source, requests = make_source([element()])
    try:
        offers = source.fetch_offers(NOW)
    finally:
        source.close()

    assert len(offers) == 1
    offer = offers[0]
    assert offer.store is Store.EPIC
    assert offer.offer_type is OfferType.FREE_TO_KEEP
    assert offer.external_game_id == "abc123"
    assert offer.title == "Example Epic Game"
    assert offer.original_price == 119.99
    assert offer.current_price == 0.0
    assert offer.currency == "PLN"
    assert offer.claim_url == "https://store.epicgames.com/pl/p/example-epic-game"
    assert offer.image_url == "https://cdn.example.com/wide.jpg"
    assert offer.start_at is not None and offer.end_at is not None

    request = requests[0]
    assert str(request.url).startswith(EPIC_FREE_GAMES_URL)
    assert request.url.params["country"] == "PL"
    assert request.url.params["locale"] == "pl-PL"
    assert request.url.params["allowCountries"] == "PL"


def test_upcoming_free_game_is_kept_for_later() -> None:
    source, _ = make_source([element(current=False, upcoming=True)])
    try:
        offers = source.fetch_offers(NOW)
    finally:
        source.close()

    assert len(offers) == 1
    offer = offers[0]
    assert offer.start_at is not None
    assert offer.start_at.isoformat().startswith("2026-12-17T16:00:00")


def test_discounted_but_not_free_game_is_skipped() -> None:
    source, _ = make_source(
        [element(original=11999, discount=5999, percentage=50)]
    )
    try:
        assert source.fetch_offers(NOW) == []
    finally:
        source.close()


def test_percentage_100_without_zero_final_price_is_skipped() -> None:
    source, _ = make_source(
        [element(original=11999, discount=4999, percentage=100)]
    )
    try:
        assert source.fetch_offers(NOW) == []
    finally:
        source.close()


def test_mystery_placeholder_is_skipped() -> None:
    source, _ = make_source(
        [
            element(
                title="Mystery Game",
                offer_type="OTHERS",
                original=0,
                discount=0,
                current=False,
            )
        ]
    )
    try:
        assert source.fetch_offers(NOW) == []
    finally:
        source.close()


def test_addon_and_bundle_categories_are_skipped() -> None:
    source, _ = make_source(
        [
            element(element_id="a", categories=["games", "addons"]),
            element(element_id="b", categories=["games", "bundles"]),
            element(element_id="c", categories=["software"]),
        ]
    )
    try:
        assert source.fetch_offers(NOW) == []
    finally:
        source.close()


def test_permanently_free_epic_game_is_skipped() -> None:
    source, _ = make_source([element(original=0, discount=0)])
    try:
        assert source.fetch_offers(NOW) == []
    finally:
        source.close()


def test_unknown_shape_raises_source_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text='{"data": {}}')

    client = httpx.Client(transport=httpx.MockTransport(handler))
    source = EpicSource(fetcher=HttpFetcher(client, retries=0))
    try:
        with pytest.raises(SourceError):
            source.fetch_offers(NOW)
    finally:
        source.close()


def test_http_failure_raises_source_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    source = EpicSource(fetcher=HttpFetcher(client, retries=0))
    try:
        with pytest.raises(SourceError):
            source.fetch_offers(NOW)
    finally:
        source.close()


def test_one_broken_element_does_not_hide_the_good_one() -> None:
    good = element()
    broken = copy.deepcopy(good)
    broken["id"] = "broken"
    broken["price"] = "unexpected"
    source, _ = make_source([broken, good])
    try:
        offers = source.fetch_offers(NOW)
    finally:
        source.close()
    assert [offer.external_game_id for offer in offers] == ["abc123"]
