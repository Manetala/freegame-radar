from __future__ import annotations

import json

import httpx
import pytest

from app.notifications.discord_webhook import (
    DiscordWebhook,
    WebhookConfigError,
    WebhookPermanentError,
    WebhookTransientError,
    build_offer_payload,
)
from tests.helpers import NOW, make_record

WEBHOOK_URL = "https://discord.com/api/webhooks/123456789012345678/test-token"


def test_embed_has_russian_text_prices_and_link() -> None:
    record = make_record()
    payload = build_offer_payload(record, NOW)

    embed = payload["embeds"][0]
    assert "БЕСПЛАТНАЯ ИГРА" in embed["title"]
    text = json.dumps(payload, ensure_ascii=False)
    assert "Название" in text
    assert "Магазин" in text
    assert "Steam" in text
    assert "Free to Keep" in text
    assert "48,74" not in text  # never invent a sale price
    assert "49,99" in text
    assert "15 декабря, 19:00" not in text
    assert "13 декабря, 13:00" in text
    assert "https://store.steampowered.com/app/204450/" in text
    assert embed["image"]["url"] == "https://cdn.example.com/header.jpg"
    assert payload["allowed_mentions"] == {"parse": []}
    assert WEBHOOK_URL not in text


def test_free_weekend_embed_uses_its_own_title_and_no_free_price_claim() -> None:
    record = make_record(
        offer_type="free_weekend",
        title="Example Weekend",
        dedupe_key="steam:204450:free_weekend:promo",
    )
    embed = build_offer_payload(record, NOW)["embeds"][0]
    assert "БЕСПЛАТНЫЙ ДОСТУП" in embed["title"]
    values = " ".join(field["value"] for field in embed["fields"])
    assert "49,99 PLN" in values
    assert "БЕСПЛАТНО" in values
    assert "Free Trial" in " ".join(field["value"] for field in embed["fields"])


def test_successful_delivery_returns_message_id() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        assert request.url.params["wait"] == "true"
        return httpx.Response(200, json={"id": "987654321"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    webhook = DiscordWebhook(WEBHOOK_URL, client=client, sleep=lambda _: None)
    try:
        message_id = webhook.send_offer(make_record(), NOW)
    finally:
        webhook.close()

    assert message_id == "987654321"
    assert len(seen) == 1
    assert seen[0]["username"] == "FreeGame Radar"


def test_rate_limit_is_retried() -> None:
    responses = [
        httpx.Response(429, json={"retry_after": 0.1}),
        httpx.Response(200, json={"id": "111"}),
    ]
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    webhook = DiscordWebhook(WEBHOOK_URL, client=client, sleep=sleeps.append)
    try:
        assert webhook.send_offer(make_record(), NOW) == "111"
    finally:
        webhook.close()
    assert sleeps == [0.1]


def test_unauthorized_webhook_is_permanent_and_does_not_leak_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Unauthorized")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    webhook = DiscordWebhook(WEBHOOK_URL, client=client, sleep=lambda _: None)
    try:
        with pytest.raises(WebhookPermanentError) as error:
            webhook.send_offer(make_record(), NOW)
    finally:
        webhook.close()
    assert "401" in str(error.value)
    assert WEBHOOK_URL not in str(error.value)


def test_server_errors_are_transient_after_retries() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(502, text="bad gateway")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    webhook = DiscordWebhook(
        WEBHOOK_URL, client=client, sleep=lambda _: None, max_attempts=3
    )
    try:
        with pytest.raises(WebhookTransientError) as error:
            webhook.send_offer(make_record(), NOW)
    finally:
        webhook.close()
    assert attempts == 3
    assert WEBHOOK_URL not in str(error.value)


def test_network_errors_are_transient() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection reset")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    webhook = DiscordWebhook(
        WEBHOOK_URL, client=client, sleep=lambda _: None, max_attempts=2
    )
    try:
        with pytest.raises(WebhookTransientError):
            webhook.send_offer(make_record(), NOW)
    finally:
        webhook.close()


def test_invalid_or_missing_webhook_url_is_a_config_error() -> None:
    with pytest.raises(WebhookConfigError):
        DiscordWebhook(None)
    with pytest.raises(WebhookConfigError):
        DiscordWebhook("https://example.com/not-a-webhook")
