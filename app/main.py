from __future__ import annotations

import argparse
import logging
from datetime import datetime

from pydantic import ValidationError

from app.config import ConfigError, Settings
from app.database import Database
from app.notifications.discord_webhook import DiscordWebhook, WebhookConfigError
from app.services.notification_queue import NotificationQueue
from app.services.scanner import Scanner
from app.sources.base import OfferSource
from app.sources.epic import EpicSource
from app.sources.steam import SteamSource
from app.utils.http import HttpFetcher, build_client
from app.utils.locking import LockError, ProcessLock
from app.utils.logging import redact, setup_logging

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.main",
        description="FreeGame Radar — monitor Steam and Epic free game promotions.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="run one scan (default when no mode is given)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--scan-only",
        action="store_true",
        help="scan stores and enqueue notifications, do not send them",
    )
    mode.add_argument(
        "--send-only",
        action="store_true",
        help="send queued notifications, do not scan stores",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="scan and print what would be sent; no database writes or HTTP posts",
    )
    parser.add_argument(
        "--init-db",
        action="store_true",
        help="create/upgrade the SQLite database and exit",
    )
    parser.add_argument("--verbose", action="store_true", help="enable debug logging")
    return parser


def _build_sources(settings: Settings) -> tuple[list[OfferSource], object]:
    client = build_client(settings.http_timeout_seconds)
    fetcher = HttpFetcher(
        client=client,
        retries=settings.http_retries,
        backoff_seconds=settings.http_backoff_seconds,
    )
    sources: list[OfferSource] = [
        SteamSource(
            fetcher=fetcher,
            country=settings.store_country,
            locale="english",
            pause_seconds=settings.request_pause_seconds,
        ),
        EpicSource(
            fetcher=fetcher,
            country=settings.store_country,
            locale=settings.store_locale,
        ),
    ]
    return sources, client


def run(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
    sources: list[OfferSource] | None = None,
    webhook: object | None = None,
    now: datetime | None = None,
) -> int:
    try:
        settings = settings or Settings.from_env()
    except (ValidationError, ValueError) as exc:
        logger.error("Invalid configuration: %s", type(exc).__name__)
        return 2

    setup_logging(
        "DEBUG" if args.verbose else settings.log_level,
        secrets=[settings.discord_webhook_url] if settings.discord_webhook_url else None,
    )

    if args.init_db:
        db = Database(settings.database_path)
        db.close()
        logger.info("Database initialized at %s", settings.database_path)
        return 0

    if args.dry_run and args.send_only:
        logger.error("--dry-run cannot be combined with --send-only")
        return 2

    webhook_url: str | None = None
    if not args.dry_run and not args.scan_only:
        try:
            webhook_url = settings.require_webhook()
        except ConfigError as exc:
            logger.error("%s", exc)
            return 2

    lock = ProcessLock(settings.database_path.with_suffix(".lock"))
    try:
        lock.acquire()
    except LockError as exc:
        logger.error("%s", exc)
        return 1

    db: Database | None = None
    owned_client: object | None = None
    owned_webhook: DiscordWebhook | None = None
    exit_code = 0

    try:
        db = Database(":memory:" if args.dry_run else settings.database_path)

        sender = webhook
        if not args.dry_run and not args.scan_only and sender is None:
            # Validate and create the client before spending time on the scan.
            owned_webhook = DiscordWebhook(webhook_url)
            sender = owned_webhook

        scan_summary = None
        if not args.send_only:
            source_list = sources
            if source_list is None:
                source_list, owned_client = _build_sources(settings)
            scanner = Scanner(db, source_list, region=settings.store_country)
            scan_summary = scanner.scan(now=now, dry_run=args.dry_run)
            if scan_summary.all_failed:
                exit_code = 1

        if args.dry_run:
            logger.info(
                "Dry run finished: found=%s filtered=%s would_notify=%s",
                scan_summary.offers_found if scan_summary else 0,
                scan_summary.filtered if scan_summary else 0,
                scan_summary.notifications_enqueued if scan_summary else 0,
            )
            return exit_code

        if not args.scan_only:
            queue = NotificationQueue(db, sender)  # type: ignore[arg-type]
            delivery = queue.process(
                now=now,
                limit=settings.max_notifications_per_run,
            )
            if delivery.permanent_failed:
                exit_code = 1

        return exit_code
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2
    except WebhookConfigError as exc:
        logger.error("%s", exc)
        return 2
    except Exception as exc:  # noqa: BLE001 - top-level safety net
        logger.error("Run failed: %s", redact(str(exc))[:500])
        return 1
    finally:
        if db is not None:
            db.close()
        if owned_webhook is not None:
            owned_webhook.close()
        if owned_client is not None and hasattr(owned_client, "close"):
            owned_client.close()  # type: ignore[attr-defined]
        lock.release()


def main(argv: list[str] | None = None) -> int:
    setup_logging("INFO")
    parser = build_parser()
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
