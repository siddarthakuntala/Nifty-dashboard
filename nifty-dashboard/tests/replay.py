#!/usr/bin/env python3
"""
Replay mode (spec section 7): runs the rule engine over a CSV of past
5-minute candles and prints each decision with its reason, candle by
candle. Useful for sanity-checking the engine against a day you already
know the outcome of, with no network calls at all.

The 5-minute file is also resampled into 15-minute candles internally
(since the live engine consumes both timeframes). This is a simplification
versus feeding genuinely separate 15m data: if you have real 15m candles,
pass them with --candles-15m instead of letting this script resample.

Usage:
    python tests/replay.py path/to/5min_candles.csv
    python tests/replay.py path/to/5min_candles.csv --candles-15m path/to/15min_candles.csv
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.adapters.csv_adapter import CsvAdapter
from app.indicators import vwap_series, ema_series, compute_neutral_flags_1_4_6, range_break_confirmed, volume_pass
from app.models import Candle
from app.rules_engine import evaluate, EngineInput, NeutralFlags, Side
from app.setup_detector import find_pullback_breakout, closes_beyond_trigger, candles_without_new_extreme


def resample_to_15m(c5: list[Candle]) -> list[Candle]:
    out = []
    bucket: list[Candle] = []
    bucket_start = None
    for c in c5:
        # bucket start = floor to 15-min boundary within the day
        minute = (c.timestamp.minute // 15) * 15
        bstart = c.timestamp.replace(minute=minute, second=0, microsecond=0)
        if bucket_start is None:
            bucket_start = bstart
        if bstart != bucket_start:
            out.append(_merge(bucket, bucket_start))
            bucket = []
            bucket_start = bstart
        bucket.append(c)
    if bucket:
        out.append(_merge(bucket, bucket_start))
    return out


def _merge(bucket: list[Candle], ts) -> Candle:
    return Candle(
        timestamp=ts, open=bucket[0].open, high=max(c.high for c in bucket),
        low=min(c.low for c in bucket), close=bucket[-1].close,
        volume=sum(c.volume for c in bucket),
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("candles_5m_csv")
    ap.add_argument("--candles-15m", default=None, help="optional genuine 15m candle CSV")
    args = ap.parse_args()

    c5 = CsvAdapter(args.candles_5m_csv).all_candles()
    c15 = CsvAdapter(args.candles_15m).all_candles() if args.candles_15m else resample_to_15m(c5)

    if len(c15) < 21:
        print("Not enough 15-min candles for EMA20 warm-up (need >= 21). Add more history.")
        return

    vwap = vwap_series(c15)
    ema20 = ema_series(c15, 20)

    for idx in range(20, len(c15)):
        window_5m = [c for c in c5 if c.timestamp <= c15[idx].timestamp + timedelta(minutes=15)]
        last_closed = c15[idx]
        bias = Side.NONE
        if ema20[idx] is not None:
            if last_closed.close > vwap[idx] and last_closed.close > ema20[idx]:
                bias = Side.CE
            elif last_closed.close < vwap[idx] and last_closed.close < ema20[idx]:
                bias = Side.PE

        nflags = compute_neutral_flags_1_4_6(c15, vwap, ema20, idx)
        rb = range_break_confirmed(c15, vwap, ema20, idx)

        setup = None
        tstop = 0
        cl, e1, e2 = 0, None, None
        flag5 = False
        if bias != Side.NONE:
            setup = find_pullback_breakout(c15[:idx + 1], bias == Side.CE)
            cl, e1, e2 = closes_beyond_trigger(window_5m, setup.breakout_candle_close_ts, setup.trigger, bias == Side.CE)
            if cl >= 1:
                after = [c for c in window_5m if setup.breakout_candle_close_ts and c.timestamp > setup.breakout_candle_close_ts]
                entry_ts = next((c.timestamp for c in after
                                  if ((c.close > setup.trigger) if bias == Side.CE else (c.close < setup.trigger))), None)
                tstop = candles_without_new_extreme(window_5m, entry_ts, bias == Side.CE)
                flag5 = tstop >= 3

        flags = NeutralFlags(
            vwap_cross_3_of_8=nflags.vwap_cross_3_of_8, vwap_ema_tight_flat=nflags.vwap_ema_tight_flat,
            last6_in_70pt_range=nflags.last6_in_70pt_range, no_volume_pass_last6=nflags.no_volume_pass_last6,
            reclaim_or_timestop_2h=flag5, inside_first_hour_range=nflags.inside_first_hour_range,
        )

        trigger = setup.trigger if setup else None
        pullback_extreme = setup.pullback_extreme if setup else None
        breakout = setup.breakout if setup else "N"
        vol_pass_val = setup.volume_pass if setup else "P"
        last_close_5m = window_5m[-1].close if window_5m else last_closed.close

        inp = EngineInput(
            side_bias=bias, flags=flags, range_break_confirmed=rb,
            trigger=trigger, pullback_extreme=pullback_extreme, last_close_5m=last_close_5m,
            breakout=breakout, volume_pass=vol_pass_val, volume_advisory=False,
            closes_beyond_trigger=cl, manual_entry=e1, manual_entry2=e2,
            candles_without_new_extreme=tstop,
        )
        out = evaluate(inp)
        print(f"{last_closed.timestamp.isoformat()}  side={bias.value:4s} "
              f"decision={out.decision.value:8s} {out.headline_reason}")


if __name__ == "__main__":
    main()
