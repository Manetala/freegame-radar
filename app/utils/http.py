from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from app import __version__

USER_AGENT = f"FreeGameRadar/{__version__} (+https://github.com/)"


class FetchError(RuntimeError):
    """A store request failed after retries or returned unusable data."""


@dataclass
class HttpFetcher:
    client: httpx.Client
    retries: int = 3
    backoff_seconds: float = 1.5
    sleep: Callable[[float], None] = field(default=time.sleep)

    def __post_init__(self) -> None:
        if self.retries < 0:
            raise ValueError("retries must be >= 0")

    def _retry_delay(self, attempt: int, response: httpx.Response | None = None) -> float:
        if response is not None:
            raw = response.headers.get("Retry-After")
            if raw:
                try:
                    return min(max(float(raw), 0.0), 30.0)
                except ValueError:
                    pass
        return min(self.backoff_seconds * (2**attempt), 15.0)

    def get(self, url: str, **kwargs: object) -> httpx.Response:
        attempts = self.retries + 1
        last_error: Exception | None = None

        for attempt in range(attempts):
            try:
                response = self.client.get(url, **kwargs)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 >= attempts:
                    break
                self.sleep(self._retry_delay(attempt))
                continue

            if response.status_code == 429 or 500 <= response.status_code < 600:
                if attempt + 1 >= attempts:
                    raise FetchError(
                        f"request failed with HTTP {response.status_code} "
                        f"after {attempts} attempts"
                    )
                self.sleep(self._retry_delay(attempt, response))
                continue

            return response

        raise FetchError(
            f"request failed after {attempts} attempts "
            f"({type(last_error).__name__ if last_error else 'unknown error'})"
        )

    def get_json(self, url: str, **kwargs: object) -> object:
        response = self.get(url, **kwargs)
        if response.status_code != 200:
            raise FetchError(f"request returned HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise FetchError("response is not valid JSON") from exc

    def get_text(self, url: str, **kwargs: object) -> str:
        response = self.get(url, **kwargs)
        if response.status_code != 200:
            raise FetchError(f"request returned HTTP {response.status_code}")
        return response.text


def build_client(timeout_seconds: float = 15.0) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(timeout_seconds),
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    )
