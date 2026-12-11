from __future__ import annotations

from datetime import timedelta

from app.models import OfferType
from app.services.filter import evaluate_offer
from tests.helpers import NOW, make_draft, make_free_weekend_draft


def test_permanently_free_game_is_rejected() -> None:
    draft = make_draft(
        is_permanently_free=True,
        original_price=0.0,
        promo_key="f2p",
    )
    decision = evaluate_offer(draft, NOW)
    assert decision.valid is False
    assert decision.notify is False


def test_paid_game_at_100_percent_is_accepted() -> None:
    decision = evaluate_offer(make_draft(), NOW)
    assert decision.valid is True
    assert decision.notify is True
    assert decision.reason == "accepted"


def test_free_weekend_is_accepted_with_its_own_type() -> None:
    draft = make_free_weekend_draft()
    decision = evaluate_offer(draft, NOW)
    assert decision.valid is True
    assert decision.notify is True
    assert draft.offer_type is OfferType.FREE_WEEKEND


def test_dlc_is_rejected() -> None:
    decision = evaluate_offer(make_draft(is_dlc=True), NOW)
    assert decision.valid is False
    assert decision.reason == "dlc"


def test_regular_90_percent_discount_is_rejected() -> None:
    draft = make_draft(current_price=4.99, discount_percent=90)
    decision = evaluate_offer(draft, NOW)
    assert decision.valid is False
    assert decision.reason == "not-currently-free"


def test_zero_price_without_100_percent_discount_is_rejected() -> None:
    draft = make_draft(current_price=0.0, discount_percent=90)
    decision = evaluate_offer(draft, NOW)
    assert decision.valid is False
    assert decision.reason == "not-100-percent"


def test_unconfirmed_region_is_rejected() -> None:
    decision = evaluate_offer(make_draft(region="US"), NOW)
    assert decision.valid is False
    assert decision.reason == "region-not-confirmed"


def test_non_pln_currency_is_rejected() -> None:
    decision = evaluate_offer(make_draft(currency="USD"), NOW)
    assert decision.valid is False
    assert decision.reason == "currency-not-pln"


def test_upcoming_offer_is_valid_but_not_notified() -> None:
    draft = make_draft(
        start_at=NOW + timedelta(days=1),
        end_at=NOW + timedelta(days=3),
        promo_key="upcoming",
    )
    decision = evaluate_offer(draft, NOW)
    assert decision.valid is True
    assert decision.notify is False
    assert decision.reason == "upcoming"


def test_expired_offer_is_rejected() -> None:
    draft = make_draft(end_at=NOW - timedelta(minutes=1), promo_key="expired")
    decision = evaluate_offer(draft, NOW)
    assert decision.valid is False
    assert decision.reason == "expired"


def test_free_weekend_without_end_date_is_rejected() -> None:
    decision = evaluate_offer(make_free_weekend_draft(end_at=None), NOW)
    assert decision.valid is False
    assert decision.reason == "free-weekend-without-end-date"


def test_free_to_keep_without_end_date_is_rejected() -> None:
    decision = evaluate_offer(make_draft(end_at=None), NOW)
    assert decision.valid is False
    assert decision.reason == "free-to-keep-without-end-date"


def test_demo_and_prologue_titles_are_rejected() -> None:
    assert evaluate_offer(make_draft(title="Example Demo"), NOW).valid is False
    assert evaluate_offer(make_draft(title="Example Prologue"), NOW).valid is False


def test_software_is_rejected() -> None:
    decision = evaluate_offer(make_draft(is_software=True), NOW)
    assert decision.valid is False
    assert decision.reason == "software"


def test_missing_original_price_is_rejected() -> None:
    decision = evaluate_offer(make_draft(original_price=None), NOW)
    assert decision.valid is False
    assert decision.reason == "no-original-price"


def test_invalid_claim_url_is_rejected() -> None:
    decision = evaluate_offer(make_draft(claim_url="javascript:alert(1)"), NOW)
    assert decision.valid is False
    assert decision.reason == "invalid-claim-url"


def test_free_weekend_can_have_a_retail_price_above_zero() -> None:
    draft = make_free_weekend_draft(current_price=34.99)
    # The access itself is free; current_price is not used for the weekend rule.
    assert evaluate_offer(draft, NOW).valid is True
