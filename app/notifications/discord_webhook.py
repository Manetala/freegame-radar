from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx

from app.models import OfferDraft, OfferRecord, OfferType
from app.utils.dates import format_price, format_warsaw, to_iso_utc
from app.utils.text import is_http_url, truncate

logger = logging.getLogger(__name__)

_WEBHOOK_URL_RE = re.compile(
    r"^https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api(?:/v\d+)?/webhooks/\d+/[A-Za-z0-9._-]+$",
    re.IGNORECASE,
)


class DiscordError(RuntimeError):
    """Base class for webhook delivery errors. Never contains the URL."""


class WebhookConfigError(DiscordError):
    pass


class WebhookPermanentError(DiscordError):
    pass


class WebhookTransientError(DiscordError):
    pass


def _embed_field(name: str, value: str, *, inline: bool = False) -> dict[str, Any]:
    return {
        "name": truncate(name, 256),
        "value": truncate(value, 1024),
        "inline": inline,
    }


def build_offer_payload(
    offer: OfferRecord | OfferDraft,
    now: datetime,
) -> dict[str, Any]:
    is_keep = offer.offer_type is OfferType.FREE_TO_KEEP
    store_name = offer.store.display_name

    if is_keep:
        embed_title = "🎁 НОВАЯ БЕСПЛАТНАЯ ИГРА!"
        description = (
            "Добавьте игру в библиотеку — она останется у вас навсегда."
        )
        color = 0x57F287
    else:
        embed_title = "⏳ БЕСПЛАТНЫЙ ДОСТУП К ИГРЕ"
        description = (
            "Бесплатный доступ к полной игре. "
            "После окончания акции доступ прекратится."
        )
        color = 0xFAA61A

    price_field = _embed_field(
        "Цена",
        f"~~{format_price(offer.original_price, offer.currency)}~~ → **БЕСПЛАТНО**",
    )

    end_value = (
        f"{format_warsaw(offer.end_at, now=now)} (Europe/Warsaw)"
        if offer.end_at is not None
        else "не указано"
    )

    fields = [
        _embed_field("Название", offer.title),
        _embed_field("Магазин", store_name, inline=True),
        _embed_field("Тип акции", offer.offer_type.display_name, inline=True),
        price_field,
        _embed_field("Доступно до", end_value),
        _embed_field(
            "Ссылка",
            f"[Открыть в {store_name}]({offer.claim_url})",
        ),
    ]

    embed: dict[str, Any] = {
        "title": embed_title,
        "description": truncate(description, 4096),
        "color": color,
        "fields": fields,
        "footer": {"text": f"FreeGame Radar • {store_name}"},
        "timestamp": to_iso_utc(now),
    }
    if is_http_url(offer.claim_url):
        embed["url"] = offer.claim_url
    if is_http_url(offer.image_url):
        embed["image"] = {"url": offer.image_url}

    return {
        "username": "FreeGame Radar",
        "embeds": [embed],
        "allowed_mentions": {"parse": []},
    }


class DiscordWebhook:
    """Minimal Discord webhook client (no bot token, no Discord library)."""

    def __init__(
        self,
        url: str | None,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = 3,
        timeout_seconds: float = 10.0,
    ) -> None:
        if not url:
            raise WebhookConfigError("DISCORD_WEBHOOK_URL is not configured")

        base = url.strip().split("?", 1)[0].rstrip("/")
        if not _WEBHOOK_URL_RE.match(base):
            raise WebhookConfigError("DISCORD_WEBHOOK_URL is invalid")

        self._url = base
        self._sleep = sleep
        self.max_attempts = max(1, max_attempts)
        self._owns_client = client is None
        self.client = client or httpx.Client(timeout=httpx.Timeout(timeout_seconds))

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def send_offer(self, offer: OfferRecord | OfferDraft, now: datetime) -> str | None:
        return self._post(build_offer_payload(offer, now))

    def _post(self, payload: dict[str, Any]) -> str | None:
        url = f"{self._url}?wait=true"
        last_error = "unknown error"

        for attempt in range(self.max_attempts):
            try:
                response = self.client.post(url, json=payload)
            except httpx.HTTPError as exc:
                last_error = type(exc).__name__
                if attempt + 1 >= self.max_attempts:
                    break
                self._sleep(min(1.5 * (2**attempt), 15.0))
                continue

            status = response.status_code
            if 200 <= status < 300:
                try:
                    data = response.json()
                except ValueError:
                    return None
                if isinstance(data, dict) and data.get("id"):
                    return str(data["id"])
                return None

            if status == 429:
                retry_after = 0.0
                try:
                    data = response.json()
                    if isinstance(data, dict):
                        retry_after = float(data.get("retry_after", 0) or 0)
                except (ValueError, TypeError):
                    pass
                if retry_after <= 0:
                    try:
                        retry_after = float(response.headers.get("Retry-After", "0"))
                    except ValueError:
                        retry_after = 0.0
                if attempt + 1 >= self.max_attempts:
                    raise WebhookTransientError("Discord rate limit was not lifted")
                self._sleep(min(max(retry_after, 0.0), 30.0))
                continue

            if status in {401, 403, 404}:
                raise WebhookPermanentError(
                    f"Discord webhook was rejected (HTTP {status}). "
                    "Recreate the webhook and update DISCORD_WEBHOOK_URL."
                )
            if 400 <= status < 500:
                raise WebhookPermanentError(
                    f"Discord rejected the notification (HTTP {status})"
                )
            if 500 <= status < 600:
                last_error = f"HTTP {status}"
                if attempt + 1 >= self.max_attempts:
                    break
                self._sleep(min(1.5 * (2**attempt), 15.0))
                continue

            raise WebhookPermanentError(
                f"Discord returned an unexpected response (HTTP {status})"
            )

        raise WebhookTransientError(
            f"Discord webhook is temporarily unavailable ({last_error})"
        )
