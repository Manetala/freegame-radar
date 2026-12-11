from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from app.database import Database
from app.models import OfferDraft
from app.services.deduplicator import ensure_notification
from app.services.filter import evaluate_offer
from app.sources.base import OfferSource
from app.utils.dates import ensure_utc, utc_now
from app.utils.logging import redact

logger = logging.getLogger(__name__)


@dataclass
class StoreScanResult:
    store: str
    status: str = "running"
    offers_found: int = 0
    new_offers: int = 0
    filtered: int = 0
    notifications_enqueued: int = 0
    error: str | None = None


@dataclass
class ScanSummary:
    stores: list[StoreScanResult] = field(default_factory=list)

    @property
    def offers_found(self) -> int:
        return sum(store.offers_found for store in self.stores)

    @property
    def new_offers(self) -> int:
        return sum(store.new_offers for store in self.stores)

    @property
    def filtered(self) -> int:
        return sum(store.filtered for store in self.stores)

    @property
    def notifications_enqueued(self) -> int:
        return sum(store.notifications_enqueued for store in self.stores)

    @property
    def all_failed(self) -> bool:
        return bool(self.stores) and all(store.status == "error" for store in self.stores)

    @property
    def errors(self) -> list[str]:
        return [f"{store.store}: {store.error}" for store in self.stores if store.error]


class Scanner:
    def __init__(
        self,
        db: Database,
        sources: list[OfferSource],
        *,
        region: str = "PL",
    ) -> None:
        self.db = db
        self.sources = sources
        self.region = region

    def scan(self, now: datetime | None = None, *, dry_run: bool = False) -> ScanSummary:
        now = ensure_utc(now or utc_now())
        summary = ScanSummary()

        for source in self.sources:
            result = StoreScanResult(store=source.name)
            summary.stores.append(result)

            run_id: int | None = None
            if not dry_run:
                run_id = self.db.log_scan_start(source.name, now)

            try:
                drafts = source.fetch_offers(now)
                result.offers_found = len(drafts)
            except Exception as exc:  # noqa: BLE001 - sources are isolated
                result.status = "error"
                result.error = redact(str(exc))[:500]
                logger.error(
                    "%s scan failed: %s",
                    source.name,
                    result.error,
                )
                if run_id is not None:
                    self.db.log_scan_finish(
                        run_id,
                        status="error",
                        error=result.error,
                        now=now,
                    )
                continue

            if dry_run:
                self._evaluate_drafts(
                    drafts,
                    now,
                    result,
                    dry_run=True,
                )
                result.status = "success"
                continue

            try:
                self._process_drafts(drafts, now, result)
            except Exception as exc:
                result.status = "error"
                result.error = redact(str(exc))[:500]
                if run_id is not None:
                    self.db.log_scan_finish(
                        run_id,
                        status="error",
                        offers_found=result.offers_found,
                        new_offers=result.new_offers,
                        error=result.error,
                        now=now,
                    )
                raise

            result.status = "success"
            if run_id is not None:
                self.db.log_scan_finish(
                    run_id,
                    status="success",
                    offers_found=result.offers_found,
                    new_offers=result.new_offers,
                    now=now,
                )

        if not dry_run:
            self.db.expire_offers(now)

        logger.info(
            "Scan finished: found=%s new=%s filtered=%s notifications=%s",
            summary.offers_found,
            summary.new_offers,
            summary.filtered,
            summary.notifications_enqueued,
        )
        for error in summary.errors:
            logger.warning("Source error: %s", error)
        return summary

    def _evaluate_drafts(
        self,
        drafts: list[OfferDraft],
        now: datetime,
        result: StoreScanResult,
        *,
        dry_run: bool,
    ) -> None:
        for draft in drafts:
            decision = evaluate_offer(draft, now, region=self.region)
            if not decision.valid:
                result.filtered += 1
                logger.debug("Filtered %s: %s", draft.title, decision.reason)
                continue
            if decision.notify:
                result.notifications_enqueued += 1
                if dry_run:
                    logger.info(
                        "[dry-run] Would notify: %s (%s, %s)",
                        draft.title,
                        draft.store.display_name,
                        draft.offer_type.display_name,
                    )

    def _process_drafts(
        self,
        drafts: list[OfferDraft],
        now: datetime,
        result: StoreScanResult,
    ) -> None:
        for draft in drafts:
            decision = evaluate_offer(draft, now, region=self.region)
            if not decision.valid:
                result.filtered += 1
                logger.debug("Filtered %s: %s", draft.title, decision.reason)
                continue

            offer_id, created = self.db.upsert_offer(draft, now)
            if created:
                result.new_offers += 1

            if decision.notify and ensure_notification(
                self.db, offer_id, draft, now
            ):
                result.notifications_enqueued += 1
