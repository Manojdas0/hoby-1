from __future__ import annotations
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
import re
from config import settings


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def money(value) -> str:
    return f"₹{Decimal(str(value)):.2f}".rstrip("0").rstrip(".")


def duration_label(minutes: int) -> str:
    if minutes % 43200 == 0:
        n = minutes // 43200
        return f"{n} x 30-day month" if n > 1 else "30 days"
    if minutes % 1440 == 0:
        n = minutes // 1440
        return f"{n} day{'s' if n != 1 else ''}"
    if minutes % 60 == 0:
        n = minutes // 60
        return f"{n} hour{'s' if n != 1 else ''}"
    return f"{minutes} minutes"


def parse_plans(raw: str) -> dict[str, float]:
    plans: dict[str, float] = {}
    for item in raw.split(","):
        parts = item.strip().split(":")
        if len(parts) != 2:
            raise ValueError("Use MINUTES:PRICE, for example 1440:99,43200:199")
        mins = int(parts[0].strip())
        price = Decimal(parts[1].strip())
        if mins < 1 or mins > 525600 or not price.is_finite() or price <= 0 or price > Decimal("1000000"):
            raise ValueError("Duration or price is outside the allowed range")
        if price.as_tuple().exponent < -2:
            raise ValueError("Price can have at most two decimal places")
        if str(mins) in plans:
            raise ValueError(f"Duplicate plan duration: {mins}")
        plans[str(mins)] = float(price)
    if not plans:
        raise ValueError("At least one plan is required")
    return plans


def valid_utr(raw: str) -> str:
    value = re.sub(r"\s+", "", raw).upper()
    if not re.fullmatch(r"[A-Z0-9]{8,30}", value):
        raise ValueError("UTR/reference must contain 8–30 letters or digits")
    return value


def contact_url() -> str:
    return f"https://t.me/{settings.contact_username}" if settings.contact_username else "https://t.me/"


def upi_uri(upi_id: str, amount: float, payment_id: str) -> str:
    return f"upi://pay?pa={quote(upi_id)}&am={amount:.2f}&cu=INR&tn={quote('Subscription ' + payment_id[:12])}"
