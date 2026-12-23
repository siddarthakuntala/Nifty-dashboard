"""
Turns raw 15-min / 5-min candles into the inputs the rule engine needs
(trigger, pullback extreme, breakout state, volume pass, 5-min closes
beyond trigger, time-stop counter) -- i.e. automates what the manual
dashboard had the trader tap by hand.

ASSUMPTIONS MADE HERE (flagged in the README too — please confirm these
match how you actually read your own charts, since this is the one part
of the spec that was necessarily left to interpretation):

1. A "pullback" is the run of candles of the opposite colour that sits
   immediately before the breakout run, with no candle of the trend
   colour in between. If the most recent opposite-coloured candle isn't
   immediately adjacent to the current breakout run, there's no valid
   setup yet.
2. A doji (close == open) is treated as neutral and does NOT break a
   pullback run or count as a breakout candle; it's skipped when looking
   for "the last opposite candle" and excluded from the breakout run.
3. The breakout "run" is capped at the most recent 3 trend-coloured
   candles, per the spec's "up to 3". Whether the run is "basic" or
   "strong" is judged on the close of the LAST candle in the run against
   the last-opposite-candle's open / high / low.
4. Volume pass is the run's mean volume vs. the 20-candle average
   computed up to (not including) the first candle of the run.
5. On the 5-minute series, "closes beyond trigger" counts consecutive
   5-min closes strictly after the 15-min breakout candle's close time.
6. The time-stop counter counts 5-min candles, after the entry candle,
   that fail to print a new high (CE) / new low (PE) versus the running
   extreme since entry.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from .models import Candle
from .indicators import avg_volume_prev_n


def _color(c: Candle) -> str:
    if c.close > c.open:
        return "green"
    if c.close < c.open:
        return "red"
    return "doji"


@dataclass
class SetupResult:
    breakout: str                 # "N" / "B" / "S"
    trigger: Optional[float]
    trigger_type: Optional[str]   # "open" (basic) / "high" or "low" (strong)
    pullback_extreme: Optional[float]
    volume_pass: str              # "P" / "Y" / "N"
    volume_ratio: Optional[float]
    breakout_candle_close_ts: Optional[datetime]
    run_len: int



def find_pullback_breakout(candles_15m: List[Candle], ce: bool) -> SetupResult:
    """
    Detect the most recent valid pullback-breakout pattern.

    Follows the original manual HTML dashboard:
    - CE: red pullback followed by green breakout.
    - PE: green pullback followed by red breakdown.
    - Basic trigger: last opposite candle open.
    - Strong trigger: last opposite candle high/low.
    - Pullback extreme: lowest low / highest high of pullback candles.

    A later opposite-colour candle does not automatically invalidate
    the setup. The 5-minute reclaim rule handles invalidation.
    """

    n = len(candles_15m)

    if n < 2:
        return SetupResult("N", None, None, None, "P", None, None, 0)

    trend = "green" if ce else "red"
    opp = "red" if ce else "green"

    # Restrict detection to the latest trading session.
    session_date = candles_15m[-1].timestamp.date()

    # Search backwards for the most recent valid breakout candle.
    for i in range(n - 1, 0, -1):

        breakout_candle = candles_15m[i]

        if breakout_candle.timestamp.date() != session_date:
            continue

        # Candidate breakout candle must be in the trend direction.
        if _color(breakout_candle) != trend:
            continue

        # Find the opposite-colour pullback immediately before it.
        j = i - 1
        pullback_idx = []

        while j >= 0:
            candle = candles_15m[j]

            if candle.timestamp.date() != session_date:
                break

            col = _color(candle)

            if col == opp:
                pullback_idx.append(j)
                j -= 1

            elif col == "doji":
                j -= 1

            else:
                break

        if not pullback_idx:
            continue

        pullback_idx.reverse()

        # Last opposite-colour candle before breakout.
        last_opp = candles_15m[pullback_idx[-1]]

        # Calculate pullback extreme.
        if ce:
            pullback_extreme = min(
                candles_15m[k].low for k in pullback_idx
            )
        else:
            pullback_extreme = max(
                candles_15m[k].high for k in pullback_idx
            )

        # Original HTML trigger rules.
        basic_level = last_opp.open
        strong_level = last_opp.high if ce else last_opp.low

        run_close = breakout_candle.close

        crossed_basic = (
            run_close > basic_level if ce
            else run_close < basic_level
        )

        crossed_strong = (
            run_close > strong_level if ce
            else run_close < strong_level
        )

        # Candidate must close beyond the opposite candle's open.
        if not crossed_basic:
            continue

        breakout = "S" if crossed_strong else "B"

        trigger = (
            strong_level if breakout == "S"
            else basic_level
        )

        trigger_type = (
            ("high" if ce else "low")
            if breakout == "S"
            else "open"
        )

        # Volume: breakout candle compared with the preceding
        # 20 completed candles.
        avg20 = avg_volume_prev_n(candles_15m, i, 20)

        if avg20 is None or avg20 == 0:
            volume_pass = "P"
            volume_ratio = None
        else:
            volume_ratio = breakout_candle.volume / avg20
            volume_pass = "Y" if volume_ratio > 1.5 else "N"

        return SetupResult(
            breakout=breakout,
            trigger=trigger,
            trigger_type=trigger_type,
            pullback_extreme=pullback_extreme,
            volume_pass=volume_pass,
            volume_ratio=volume_ratio,
            breakout_candle_close_ts=(
                breakout_candle.timestamp + timedelta(minutes=15)),
            run_len=1,
        )

    return SetupResult("N", None, None, None, "P", None, None, 0)



def closes_beyond_trigger(candles_5m: List[Candle], after_ts: Optional[datetime],
                           trigger: Optional[float], ce: bool) -> tuple[int, Optional[float], Optional[float]]:
    """Counts consecutive 5-min closes beyond `trigger` after `after_ts`.
    Returns (count capped at 2, first_entry_price, addon_entry_price)."""
    if after_ts is None or trigger is None:
        return 0, None, None
    relevant = [c for c in candles_5m if c.timestamp > after_ts]
    count = 0
    first_entry = None
    addon_entry = None
    for c in relevant:
        beyond = (c.close > trigger) if ce else (c.close < trigger)
        if beyond:
            count += 1
            if count == 1:
                first_entry = c.close
            elif count == 2:
                addon_entry = c.close
                break
        else:
            count = 0
            first_entry = None
            addon_entry = None
    return min(count, 2), first_entry, addon_entry


def candles_without_new_extreme(candles_5m, entry_ts, ce):
    entry_candle = next(
        (c for c in candles_5m if c.timestamp == entry_ts),
        None
    )

    if entry_candle is None:
        return 0

    extreme = entry_candle.high if ce else entry_candle.low
    streak = 0

    for candle in candles_5m:
        if candle.timestamp <= entry_ts:
            continue

        if ce:
            if candle.high > extreme:
                extreme = candle.high
                streak = 0
            else:
                streak += 1
        else:
            if candle.low < extreme:
                extreme = candle.low
                streak = 0
            else:
                streak += 1

    return streak
