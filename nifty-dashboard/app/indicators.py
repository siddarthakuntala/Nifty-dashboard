"""
Indicator math for the NIFTY futures 15-minute / 5-minute engine.

All functions take plain lists of Candle (see models.py) ordered oldest -> newest.
VWAP resets every trading day. EMA20 is continuous across days (needs
warm-up history, hence "last 6 trading days" in the spec). Volume uses
FUTURES volume only (never the index, which has none).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import List, Optional

from .models import Candle


def vwap_series(candles: List[Candle]) -> List[float]:
    """Cumulative (typical price * volume) / cumulative volume, reset each day."""
    out = []
    cum_pv = 0.0
    cum_v = 0.0
    cur_day: Optional[date] = None
    for c in candles:
        d = c.timestamp.date()
        if d != cur_day:
            cur_day = d
            cum_pv = 0.0
            cum_v = 0.0
        tp = (c.high + c.low + c.close) / 3.0
        cum_pv += tp * c.volume
        cum_v += c.volume
        out.append(cum_pv / cum_v if cum_v > 0 else c.close)
    return out


def ema_series(candles: List[Candle], period: int = 20) -> List[Optional[float]]:
    """EMA on closes, continuous across day boundaries. First `period-1`
    values are None (not enough warm-up); the EMA itself is seeded with
    a simple average of the first `period` closes, standard convention."""
    closes = [c.close for c in candles]
    out: List[Optional[float]] = [None] * len(closes)
    if len(closes) < period:
        return out
    k = 2.0 / (period + 1)
    seed = sum(closes[:period]) / period
    out[period - 1] = seed
    prev = seed
    for i in range(period, len(closes)):
        prev = closes[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def avg_volume_prev_n(candles: List[Candle], idx: int, n: int = 20) -> Optional[float]:
    """Mean volume of the n candles strictly before idx."""
    if idx < n:
        return None
    window = candles[idx - n:idx]
    if not window:
        return None
    return sum(c.volume for c in window) / len(window)


def volume_pass(candles: List[Candle], idx: int, n: int = 20, factor: float = 1.5) -> Optional[bool]:
    avg = avg_volume_prev_n(candles, idx, n)
    if avg is None or avg == 0:
        return None
    return candles[idx].volume > factor * avg


@dataclass
class NeutralCheckResult:
    vwap_cross_3_of_8: bool
    vwap_ema_tight_flat: bool
    last6_in_70pt_range: bool
    no_volume_pass_last6: bool
    first_hour_high: Optional[float]
    first_hour_low: Optional[float]
    inside_first_hour_range: bool


def compute_neutral_flags_1_4_6(
    candles: List[Candle], vwap: List[float], ema20: List[Optional[float]],
    idx: int,
) -> NeutralCheckResult:
    """Computes flags 1,2,3,4,6 purely from candles (15-min timeframe).
    Flag 5 (reclaim / time stop in last 2 hours) depends on trade state and
    is supplied by the engine/state layer, not here.
    idx = index of the "current" (most recently closed) candle.
    """
    # Flag 1: price closed on opposite sides of VWAP 3+ times in last 8 candles
    lookback = candles[max(0, idx - 7):idx + 1]
    lb_vwap = vwap[max(0, idx - 7):idx + 1]
    sides = [1 if c.close > v else -1 for c, v in zip(lookback, lb_vwap)]
    crosses = sum(1 for a, b in zip(sides, sides[1:]) if a != b)
    flag1 = crosses >= 3

    # Flag 2: VWAP and EMA20 within 15 pts, each moved <=10 pts over last 4 candles
    e_now, v_now = ema20[idx], vwap[idx]
    flag2 = False
    if e_now is not None and idx >= 4 and ema20[idx - 4] is not None:
        tight = abs(v_now - e_now) <= 15
        vwap_move = abs(vwap[idx] - vwap[idx - 4])
        ema_move = abs(e_now - ema20[idx - 4])
        flag2 = tight and vwap_move <= 10 and ema_move <= 10

    # Flag 3: last 6 candles fit in a 70-point range
    last6 = candles[max(0, idx - 5):idx + 1]
    flag3 = False
    if len(last6) == 6:
        hi = max(c.high for c in last6)
        lo = min(c.low for c in last6)
        flag3 = (hi - lo) <= 70

    # Flag 4: no candle in last 6 has volume above 1.5x average
    flag4 = True
    if len(last6) == 6:
        checked_any = False
        for j in range(max(0, idx - 5), idx + 1):
            vp = volume_pass(candles, j)
            if vp is None:
                continue
            checked_any = True
            if vp:
                flag4 = False
                break
        if not checked_any:
            flag4 = False  # can't evaluate -> don't claim the flag

    # Flag 6: price inside first-hour (09:15-10:15) high/low
    day = candles[idx].timestamp.date()
    fh_candles = [c for c in candles if c.timestamp.date() == day
                  and c.timestamp.time() >= _t(9, 15) and c.timestamp.time() < _t(10, 15)]
    fh_hi = max((c.high for c in fh_candles), default=None)
    fh_lo = min((c.low for c in fh_candles), default=None)
    flag6 = False
    if fh_hi is not None and fh_lo is not None:
        flag6 = fh_lo <= candles[idx].close <= fh_hi

    return NeutralCheckResult(
        vwap_cross_3_of_8=flag1, vwap_ema_tight_flat=flag2,
        last6_in_70pt_range=flag3, no_volume_pass_last6=flag4,
        first_hour_high=fh_hi, first_hour_low=fh_lo, inside_first_hour_range=flag6,
    )


def range_break_confirmed(
    candles: List[Candle], vwap: List[float], ema20: List[Optional[float]], idx: int,
) -> bool:
    """15-min close outside the first-hour range, volume > 1.5x avg,
    and beyond both VWAP and EMA20 (either direction)."""
    c = candles[idx]
    day = c.timestamp.date()
    fh_candles = [x for x in candles if x.timestamp.date() == day
                  and x.timestamp.time() >= _t(9, 15) and x.timestamp.time() < _t(10, 15)]
    if not fh_candles or ema20[idx] is None:
        return False
    fh_hi = max(x.high for x in fh_candles)
    fh_lo = min(x.low for x in fh_candles)
    vp = volume_pass(candles, idx)
    outside = c.close > fh_hi or c.close < fh_lo
    beyond = (c.close > vwap[idx] and c.close > ema20[idx]) or (c.close < vwap[idx] and c.close < ema20[idx])
    return bool(outside and vp and beyond)


def _t(h: int, m: int):
    from datetime import time
    return time(h, m)
