from __future__ import annotations

from app.utils.dates import format_price, format_warsaw, parse_datetime, to_iso_utc
from tests.helpers import NOW


def test_parse_iso_and_rfc_dates() -> None:
    assert to_iso_utc(parse_datetime("2026-12-15T18:00:00Z")) == "2026-12-15T18:00:00Z"
    assert (
        to_iso_utc(parse_datetime("Fri, 11 Dec 2026 18:00:00 GMT"))
        == "2026-12-11T18:00:00Z"
    )
    assert to_iso_utc(parse_datetime("2026-12-20")) == "2026-12-20T00:00:00Z"
    assert parse_datetime("not a date") is None


def test_warsaw_winter_time() -> None:
    value = parse_datetime("2026-12-15T18:00:00Z")
    assert format_warsaw(value, now=NOW) == "15 декабря, 19:00"


def test_warsaw_summer_time() -> None:
    value = parse_datetime("2026-07-15T18:00:00Z")
    summer_now = parse_datetime("2026-07-01T12:00:00Z")
    assert format_warsaw(value, now=summer_now) == "15 июля, 20:00"


def test_dst_spring_forward() -> None:
    before = parse_datetime("2026-03-29T00:59:00Z")
    after = parse_datetime("2026-03-29T01:00:00Z")
    reference = parse_datetime("2026-03-28T12:00:00Z")
    assert format_warsaw(before, now=reference) == "29 марта, 01:59"
    assert format_warsaw(after, now=reference) == "29 марта, 03:00"


def test_year_is_shown_when_needed() -> None:
    value = parse_datetime("2027-01-02T18:00:00Z")
    assert format_warsaw(value, now=NOW) == "2 января 2027, 19:00"


def test_price_formatting() -> None:
    assert format_price(49.99, "PLN") == "49,99 PLN"
    assert format_price(1269.9, "PLN") == "1\u00a0269,90 PLN"
    assert format_price(None, "PLN") == "—"
