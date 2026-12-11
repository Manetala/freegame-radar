from __future__ import annotations

import json

import httpx
import pytest

from app.models import OfferType
from app.sources.base import SourceError
from app.sources.steam import (
    FREE_TO_KEEP_FEED,
    SteamSource,
    parse_end_date,
    parse_steam_rss,
)
from app.utils.http import HttpFetcher
from tests.helpers import NOW


EMPTY_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Empty</title></channel></rss>
"""

KEEP_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>Free to keep on Steam</title>
<item>
  <title>Call of Juarez: Gunslinger</title>
  <link>https://www.freesteamgames.now/game/call-of-juarez-gunslinger/</link>
  <guid isPermaLink="false">https://www.freesteamgames.now/#offer-steam-204450-keep-2026-12-09</guid>
  <category>Steam</category>
  <pubDate>Wed, 09 Dec 2026 18:07:37 GMT</pubDate>
  <description>Free to keep on Steam in the US. Claim by Fri, 11 Dec 2026 18:00:00 GMT.</description>
</item>
<item>
  <title>Edge of Memories - Legacy Costume Pack (DLC)</title>
  <link>https://www.freesteamgames.now/game/edge-of-memories-legacy-costume-pack/</link>
  <guid isPermaLink="false">https://www.freesteamgames.now/#offer-steam-3896600-keep-2026-12-06</guid>
  <category>Steam</category>
  <category>DLC</category>
  <pubDate>Sun, 06 Dec 2026 07:52:37 GMT</pubDate>
  <description>Free to keep on Steam in the US. DLC for Edge of Memories. Claim by Thu, 17 Dec 2026 09:00:00 GMT.</description>
</item>
<item>
  <title>I Missed the Apocalypse</title>
  <link>https://www.freesteamgames.now/game/i-missed-the-apocalypse/</link>
  <guid isPermaLink="false">https://www.freesteamgames.now/#offer-steam-4901850-free-before-paid-2026-12-04</guid>
  <category>Steam</category>
  <category>Free before paid</category>
  <pubDate>Fri, 04 Dec 2026 05:48:41 GMT</pubDate>
  <description>Free before paid on Steam in the US. Goes paid Jan 12, 2027 (exact time unannounced).</description>
</item>
<item>
  <title>Permanently Free Game</title>
  <link>https://www.freesteamgames.now/game/permanently-free/</link>
  <guid isPermaLink="false">https://www.freesteamgames.now/#offer-steam-999-keep-2026-12-10</guid>
  <category>Steam</category>
  <pubDate>Thu, 10 Dec 2026 10:00:00 GMT</pubDate>
  <description>Free to keep on Steam in the US. Claim by Tue, 15 Dec 2026 18:00:00 GMT.</description>
</item>
<item>
  <title>Some Utility</title>
  <link>https://www.freesteamgames.now/game/some-utility/</link>
  <guid isPermaLink="false">https://www.freesteamgames.now/#offer-steam-888-keep-2026-12-10</guid>
  <category>Steam</category>
  <pubDate>Thu, 10 Dec 2026 10:00:00 GMT</pubDate>
  <description>Free to keep on Steam in the US. Claim by Tue, 15 Dec 2026 18:00:00 GMT.</description>
</item>
</channel></rss>
"""

TRIAL_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>Free Weekends &amp; trials</title>
<item>
  <title>Palworld</title>
  <link>https://www.freesteamgames.now/game/palworld/</link>
  <guid isPermaLink="false">https://www.freesteamgames.now/#offer-steam-1623730-trial-2026-12-10</guid>
  <category>Steam</category>
  <category>Free trial</category>
  <pubDate>Thu, 10 Dec 2026 18:00:00 GMT</pubDate>
  <description>Free trial on Steam in the US. Play until Mon, 14 Dec 2026 18:00:00 GMT.</description>
</item>
<item>
  <title>Arkheron</title>
  <link>https://www.freesteamgames.now/game/arkheron/</link>
  <guid isPermaLink="false">https://www.freesteamgames.now/#offer-arkheron-2026-12</guid>
  <category>Steam</category>
  <category>Free trial</category>
  <description>Free trial on Steam in the US. Play until Dec 20, 2026 (exact time unannounced).</description>
</item>
<item>
  <title>Unknown End Trial</title>
  <link>https://www.freesteamgames.now/game/unknown/</link>
  <guid isPermaLink="false">https://www.freesteamgames.now/#offer-steam-777-trial-2026-12-10</guid>
  <category>Steam</category>
  <category>Free trial</category>
  <pubDate>Thu, 10 Dec 2026 18:00:00 GMT</pubDate>
  <description>Free trial on Steam in the US. Play until Dec 20, 2026 (exact time unannounced).</description>
</item>
</channel></rss>
"""


def appdetails(appid: str) -> dict:
    data = {
        "204450": {
            "type": "game",
            "name": "Call of Juarez: Gunslinger",
            "is_free": True,
            "release_date": {"coming_soon": False, "date": "22 May, 2013"},
            "genres": [{"description": "Action"}],
            "header_image": "https://cdn.example.com/call-of-juarez.jpg",
            "price_overview": {
                "currency": "PLN",
                "initial": 4999,
                "final": 499,
                "discount_percent": 100,
                "initial_formatted": "49,99 zł",
                "final_formatted": "Free",
            },
        },
        "3896600": {
            "type": "dlc",
            "name": "Edge of Memories - Legacy Costume Pack",
            "is_free": True,
            "release_date": {"coming_soon": False},
            "genres": [],
            "price_overview": {
                "currency": "PLN",
                "initial": 1249,
                "final": 1249,
                "discount_percent": 100,
                "final_formatted": "Free",
            },
        },
        "999": {
            "type": "game",
            "name": "Permanently Free Game",
            "is_free": True,
            "release_date": {"coming_soon": False},
            "genres": [{"description": "Indie"}],
        },
        "888": {
            "type": "game",
            "name": "Some Utility",
            "is_free": True,
            "release_date": {"coming_soon": False},
            "genres": [{"description": "Utilities"}],
            "price_overview": {
                "currency": "PLN",
                "initial": 9900,
                "final": 0,
                "discount_percent": 100,
                "final_formatted": "Free",
            },
        },
        "1623730": {
            "type": "game",
            "name": "Palworld",
            "is_free": False,
            "release_date": {"coming_soon": False},
            "genres": [{"description": "Action"}],
            "header_image": "https://cdn.example.com/palworld.jpg",
            "price_overview": {
                "currency": "PLN",
                "initial": 9999,
                "final": 6999,
                "discount_percent": 30,
                "final_formatted": "69,99 zł",
            },
        },
        "777": {
            "type": "game",
            "name": "Unknown End Trial",
            "is_free": False,
            "release_date": {"coming_soon": False},
            "genres": [{"description": "Action"}],
            "price_overview": {
                "currency": "PLN",
                "initial": 4999,
                "final": 4999,
                "discount_percent": 0,
                "final_formatted": "49,99 zł",
            },
        },
    }
    return {"success": True, "data": data[appid]}


def make_client(fail_feeds: bool = False, bad_appdetails: bool = False) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/giveaways.xml":
            if fail_feeds:
                return httpx.Response(500, text="unavailable")
            if request.url.params.get("type") == "trial":
                return httpx.Response(200, text=TRIAL_FEED)
            if request.url.params.get("store") == "steam":
                return httpx.Response(200, text=KEEP_FEED)
            return httpx.Response(200, text=EMPTY_FEED)
        if path == "/api/appdetails":
            if bad_appdetails:
                return httpx.Response(200, text="not json")
            appid = request.url.params.get("appids", "")
            if appid in {"204450", "3896600", "999", "888", "1623730", "777"}:
                payload = {appid: appdetails(appid)}
                return httpx.Response(
                    200, content=json.dumps(payload).encode("utf-8")
                )
            return httpx.Response(200, text=json.dumps({appid: {"success": False}}))
        if path.startswith("/app/1623730"):
            return httpx.Response(
                200,
                text='<html>... "free_weekend": true, "free_weekend_status": "Play for free until 14 Dec" ...</html>',
            )
        if path.startswith("/app/"):
            return httpx.Response(200, text="<html>No trial here</html>")
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def fetcher_for(client: httpx.Client) -> HttpFetcher:
    return HttpFetcher(client, retries=0, sleep=lambda _: None)


def test_parse_steam_rss_extracts_appid_type_and_end_date() -> None:
    candidates = parse_steam_rss(KEEP_FEED, OfferType.FREE_TO_KEEP)
    by_appid = {candidate.appid: candidate for candidate in candidates}
    assert set(by_appid) == {"204450", "3896600", "4901850", "999", "888"}

    juarez = by_appid["204450"]
    assert juarez.offer_type is OfferType.FREE_TO_KEEP
    assert juarez.end_at is not None
    assert juarez.end_at.isoformat() == "2026-12-11T18:00:00+00:00"
    assert juarez.is_dlc is False
    assert juarez.is_free_before_paid is False

    assert by_appid["3896600"].is_dlc is True
    assert by_appid["4901850"].is_free_before_paid is True


def test_parse_trial_feed_and_skip_entries_without_appid() -> None:
    candidates = parse_steam_rss(TRIAL_FEED, OfferType.FREE_WEEKEND)
    by_appid = {candidate.appid: candidate for candidate in candidates}
    assert "1623730" in by_appid
    assert "777" in by_appid
    assert all(candidate.offer_type is OfferType.FREE_WEEKEND for candidate in candidates)


def test_unannounced_end_date_is_not_guessed() -> None:
    assert (
        parse_end_date(
            "Free trial on Steam in the US. Play until Dec 20, 2026 "
            "(exact time unannounced)."
        )
        is None
    )


def test_invalid_rss_is_treated_as_a_feed_failure() -> None:
    with pytest.raises(SourceError):
        parse_steam_rss("this is not xml", OfferType.FREE_TO_KEEP)


def test_source_confirms_free_to_keep_and_free_weekend() -> None:
    client = make_client()
    try:
        source = SteamSource(
            fetcher=fetcher_for(client), pause_seconds=0, sleep=lambda _: None
        )
        offers = source.fetch_offers(NOW)
    finally:
        client.close()

    by_appid = {offer.external_game_id: offer for offer in offers}
    assert set(by_appid) == {"204450", "888", "1623730"}

    juarez = by_appid["204450"]
    assert juarez.title == "Call of Juarez: Gunslinger"
    assert juarez.offer_type is OfferType.FREE_TO_KEEP
    assert juarez.original_price == 49.99
    assert juarez.current_price == 0.0
    assert juarez.currency == "PLN"
    assert juarez.image_url == "https://cdn.example.com/call-of-juarez.jpg"

    palworld = by_appid["1623730"]
    assert palworld.offer_type is OfferType.FREE_WEEKEND
    assert palworld.original_price == 99.99
    assert palworld.end_at is not None
    assert palworld.end_at.isoformat() == "2026-12-14T18:00:00+00:00"

    # Software is flagged so the central filter can reject it.
    assert by_appid["888"].is_software is True


def test_source_skips_free_to_play_and_dlc() -> None:
    client = make_client()
    try:
        source = SteamSource(
            fetcher=fetcher_for(client), pause_seconds=0, sleep=lambda _: None
        )
        offers = source.fetch_offers(NOW)
    finally:
        client.close()
    ids = {offer.external_game_id for offer in offers}
    assert "999" not in ids  # permanently free
    assert "3896600" not in ids  # DLC
    assert "4901850" not in ids  # free-before-paid


def test_trial_requires_store_page_confirmation() -> None:
    client = make_client()
    try:
        source = SteamSource(
            fetcher=fetcher_for(client), pause_seconds=0, sleep=lambda _: None
        )
        offers = source.fetch_offers(NOW)
    finally:
        client.close()
    assert "777" not in {offer.external_game_id for offer in offers}


def test_invalid_appdetails_does_not_break_the_source() -> None:
    client = make_client(bad_appdetails=True)
    try:
        source = SteamSource(
            fetcher=fetcher_for(client), pause_seconds=0, sleep=lambda _: None
        )
        assert source.fetch_offers(NOW) == []
    finally:
        client.close()


def test_both_feeds_unavailable_raises_source_error() -> None:
    client = make_client(fail_feeds=True)
    try:
        source = SteamSource(
            fetcher=fetcher_for(client), pause_seconds=0, sleep=lambda _: None
        )
        with pytest.raises(SourceError):
            source.fetch_offers(NOW)
    finally:
        client.close()
