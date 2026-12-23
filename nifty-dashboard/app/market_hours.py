from __future__ import annotations

import json
import os
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 30)
FIRST_HOUR_END = time(10, 15)

_HOLIDAYS_PATH = os.path.join(os.path.dirname(__file__), "..", "holidays.json")


def _load_holidays() -> set:
    try:
        with open(_HOLIDAYS_PATH) as f:
            data = json.load(f)
        return {date.fromisoformat(d) for d in data.get("holidays", [])}
    except FileNotFoundError:
        return set()


_HOLIDAYS = _load_holidays()


def now_ist() -> datetime:
    return datetime.now(IST)


def is_trading_day(d: date) -> bool:
    if d.weekday() >= 5:  # Sat/Sun
        return False
    if d in _HOLIDAYS:
        return False
    return True


def is_market_open(dt: datetime | None = None) -> bool:
    dt = dt or now_ist()
    if not is_trading_day(dt.date()):
        return False
    return MARKET_OPEN <= dt.time() <= MARKET_CLOSE


def is_near_expiry(expiry: date, as_of: date | None = None, days: int = 2) -> bool:
    """True when `expiry` is within `days` calendar days of `as_of` (or today).
    Used to nudge the trader to switch to the next-month contract manually,
    per the spec (never auto-switched)."""
    as_of = as_of or now_ist().date()
    return (expiry - as_of).days <= days


def last_n_trading_days(n: int, as_of: date | None = None) -> list[date]:
    as_of = as_of or now_ist().date()
    out = []
    d = as_of
    while len(out) < n:
        d = d - timedelta(days=1)
        if is_trading_day(d):
            out.append(d)
    return list(reversed(out))
