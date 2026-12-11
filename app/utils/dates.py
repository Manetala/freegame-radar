from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo


UTC = timezone.utc
WARSAW_TZ = "Europe/Warsaw"

_RU_MONTHS = {
    1: "января",
    2: "февраля",
    3: "марта",
    4: "апреля",
    5: "мая",
    6: "июня",
    7: "июля",
    8: "августа",
    9: "сентября",
    10: "октября",
    11: "ноября",
    12: "декабря",
}


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_datetime(value: object) -> datetime | None:
    """Parse ISO-8601, RFC 2822 and date-only values into an aware UTC datetime."""
    if isinstance(value, datetime):
        return ensure_utc(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None

    parsed: datetime | None = None
    iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(iso_text)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None

    if parsed is None:
        return None
    return ensure_utc(parsed)


def to_iso_utc(value: datetime) -> str:
    """Store timestamps as second-precision UTC ISO strings.

    Consistent precision makes lexical comparison in SQLite safe.
    """
    return ensure_utc(value).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def warsaw_local(value: datetime) -> datetime:
    return ensure_utc(value).astimezone(ZoneInfo(WARSAW_TZ))


def format_warsaw(
    value: datetime | None,
    *,
    now: datetime | None = None,
    force_year: bool | None = None,
) -> str:
    """Format an instant in Europe/Warsaw, e.g. ``15 декабря, 19:00``.

    The year is shown when the offer is not in the current Warsaw year, so the
    output stays unambiguous around New Year.
    """
    if value is None:
        return "не указано"

    local = warsaw_local(value)
    reference = warsaw_local(now or utc_now())
    show_year = force_year if force_year is not None else local.year != reference.year

    date_part = f"{local.day} {_RU_MONTHS[local.month]}"
    if show_year:
        date_part = f"{date_part} {local.year}"
    return f"{date_part}, {local:%H:%M}"


def format_price(amount: float | None, currency: str | None) -> str:
    if amount is None:
        return "—"
    code = (currency or "PLN").upper()
    quantized = Decimal(str(amount)).quantize(Decimal("0.01"))
    formatted = f"{quantized:,.2f}".replace(",", "\u00a0").replace(".", ",")
    return f"{formatted} {code}"
