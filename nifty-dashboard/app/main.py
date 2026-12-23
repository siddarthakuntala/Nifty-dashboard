from __future__ import annotations

import asyncio
import os
import threading
import traceback
from datetime import datetime, timedelta, date
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import market_hours as mh
from .adapters.base import DataAdapter
from .adapters.upstox_adapter import UpstoxAdapter
from .indicators import vwap_series, ema_series, volume_pass, compute_neutral_flags_1_4_6, range_break_confirmed
from .models import ManualOverrides, TradeLogEntry
from .rules_engine import evaluate, EngineInput, NeutralFlags, Side, Decision
from .setup_detector import find_pullback_breakout, closes_beyond_trigger, candles_without_new_extreme
from .csv_log import append_trade

app = FastAPI(title="NIFTY Quick Dashboard (CE/PE/Neutral) — live")

STATIC_DIR = os.path.join(os.path.dirname(__file__), "..", "static")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class AppState:
    """All mutable, shared, in-process state. Single-process / single-worker
    only (see README) — this is not safe to run with multiple uvicorn
    workers since state would diverge between them."""

    def __init__(self):
        self.adapter: Optional[DataAdapter] = None
        self.instrument: dict = {}
        self.overrides = ManualOverrides()
        self.lock = threading.Lock()
        self.last_state: dict = {}
        self.errors: list[str] = []
        self.range_break_manual: bool = False
        self.flags_manual: Optional[list[int]] = None
        # daily counters (reset at the first tick after midnight IST)
        self.trade_date: Optional[date] = None
        self.daily_trade_count: int = 0
        self.daily_loss_streak: int = 0


state = AppState()


def get_adapter() -> DataAdapter:
    if state.adapter is None:
        manual_key = os.environ.get("MANUAL_INSTRUMENT_KEY") or None
        manual_expiry = os.environ.get("MANUAL_EXPIRY") or None
        state.adapter = UpstoxAdapter(manual_instrument_key=manual_key, manual_expiry=manual_expiry)
    return state.adapter


def _reset_daily_counters_if_needed():
    today = mh.now_ist().date()
    if state.trade_date != today:
        state.trade_date = today
        state.daily_trade_count = 0
        state.daily_loss_streak = 0


def compute_tick():
    """One full compute pass: fetch candles, derive indicators + setup,
    apply manual overrides, run the rule engine, cache the result."""
    adapter = get_adapter()
    errors: list[str] = []

    token_status = adapter.token_status()
    if token_status != "ok":
        state.last_state = {
            "timestamp": mh.now_ist().isoformat(),
            "token_status": token_status,
            "market_open": mh.is_market_open(),
            "errors": [f"Upstox access token problem: {token_status}. "
                       f"Run scripts/get_access_token.py to refresh it (expires daily at 3:30 AM IST)."],
            "decision": "NOGO", "reasons": ["Access token not valid — cannot fetch live data."],
        }
        return

    try:
        instrument = adapter.resolve_front_month_future()
        state.instrument = instrument
    except Exception as e:
        errors.append(f"Instrument resolution failed: {e}")
        instrument = state.instrument

    ikey = instrument.get("instrument_key")
    today = mh.now_ist().date()
    from_date = today - timedelta(days=9)  # a bit more than 6 trading days for weekends/holidays

    try:
        c15 = adapter.get_candles(ikey, "minutes", 15, from_date, today)
        c5 = adapter.get_candles(ikey, "minutes", 5, from_date, today)

        now = mh.now_ist()

        c15 = [
            c for c in c15
            if c.timestamp + timedelta(minutes=15) <= now
        ]

        c5 = [
            c for c in c5
            if c.timestamp + timedelta(minutes=5) <= now
        ]
    except Exception as e:
        state.last_state = {
            "timestamp": mh.now_ist().isoformat(), "token_status": token_status,
            "market_open": mh.is_market_open(), "instrument_key": ikey,
            "errors": [f"Could not fetch candles: {e}"],
            "decision": "NOGO", "reasons": ["Data fetch failed — see errors."],
        }
        return
    print("\n========== CANDLE DEBUG ==========")
    print("Current time:", mh.now_ist())
    print("15m candles:", len(c15))
    print("5m candles:", len(c5))

    print("\nLast 8 completed 15m candles:")
    for c in c15[-8:]:
        print(
            c.timestamp,
            "Open:", c.open,
            "High:", c.high,
            "Low:", c.low,
            "Close:", c.close,
            "Volume:", c.volume
        )

    print("==================================\n")
    if len(c15) < 21:
        state.last_state = {
            "timestamp": mh.now_ist().isoformat(), "token_status": token_status,
            "market_open": mh.is_market_open(), "instrument_key": ikey,
            "errors": ["Not enough 15-min history yet to warm up EMA20 / volume average."],
            "decision": "WAIT", "reasons": ["Waiting for enough candle history."],
        }
        return

    vwap = vwap_series(c15)
    ema20 = ema_series(c15, 20)
    idx = len(c15) - 1

    last_closed = c15[idx]
    bias_auto = Side.NONE
    if ema20[idx] is not None:
        if last_closed.close > vwap[idx] and last_closed.close > ema20[idx]:
            bias_auto = Side.CE
        elif last_closed.close < vwap[idx] and last_closed.close < ema20[idx]:
            bias_auto = Side.PE

    ov = state.overrides
    bias = {"A": Side.CE, "B": Side.PE, "M": Side.NONE}.get(ov.bias, bias_auto) if ov.bias else bias_auto
    ce = bias == Side.CE

    nflags = compute_neutral_flags_1_4_6(c15, vwap, ema20, idx)
    rb = range_break_confirmed(c15, vwap, ema20, idx) or bool(ov.range_break)

    # flag 5 (reclaim / time-stop in last 2 hrs) needs the setup state below,
    # computed after we know the trigger; default False until then.
    setup = None
    flag5 = False

    if bias != Side.NONE:
        setup = find_pullback_breakout(c15, ce)

        print("SETUP DEBUG:", setup)

        if setup:
            valid_streak = []

            if setup.trigger is not None and setup.breakout_candle_close_ts is not None:

                # Only use 5-minute candles that CLOSE after the 15-minute breakout closes.
                after = [
                    c for c in c5
                    if c.timestamp + timedelta(minutes=5) > setup.breakout_candle_close_ts
                ]
                print("\n========== 5M DEBUG ==========")
                print("Trigger:", setup.trigger)
                print("Breakout close time:", setup.breakout_candle_close_ts)
                print("Eligible candles:", len(after))

                for c in after:
                    beyond = c.close > setup.trigger if ce else c.close < setup.trigger

                    print(
                        "Time:", c.timestamp,
                        "| Close:", c.close,
                        "| Trigger:", setup.trigger,
                        "| Beyond:", beyond
                    )

                for candle in after:
                    beyond = (
                        candle.close > setup.trigger
                        if ce
                        else candle.close < setup.trigger
                    )

                    if beyond:
                        valid_streak.append(candle)
                    else:
                        valid_streak = []

            # Confirmation count: 0, 1, or 2.
            cl = min(len(valid_streak), 2)

            entry1 = valid_streak[0].close if cl >= 1 else None
            entry2 = valid_streak[1].close if cl >= 2 else None

            # Time-stop calculation
            tstop = 0

            if valid_streak:
                entry_ts = valid_streak[0].timestamp
                tstop = candles_without_new_extreme(c5, entry_ts, ce)

            flag5 = tstop >= 3

        else:
            cl, entry1, entry2, tstop = 0, None, None, 0
            flag5 = False

    else:
        cl, entry1, entry2, tstop = 0, None, None, 0
        flag5 = False

    flags = NeutralFlags(
        vwap_cross_3_of_8=nflags.vwap_cross_3_of_8,
        vwap_ema_tight_flat=nflags.vwap_ema_tight_flat,
        last6_in_70pt_range=nflags.last6_in_70pt_range,
        no_volume_pass_last6=nflags.no_volume_pass_last6,
        reclaim_or_timestop_2h=flag5,
        inside_first_hour_range=nflags.inside_first_hour_range,
    )
    if ov.flags and len(ov.flags) == 6:
        names = ["vwap_cross_3_of_8", "vwap_ema_tight_flat", "last6_in_70pt_range",
                  "no_volume_pass_last6", "reclaim_or_timestop_2h", "inside_first_hour_range"]
        for name, val in zip(names, ov.flags):
            setattr(flags, name, bool(val))

    try:
        last_price = adapter.get_last_price(ikey)
    except Exception as e:
        last_price = c5[-1].close if c5 else None
        errors.append(f"Live price poll failed, using last 5-min close: {e}")

    trigger = ov.trigger if ov.trigger is not None else (setup.trigger if setup else None)
    pullback_extreme = ov.pullback_extreme if ov.pullback_extreme is not None else (setup.pullback_extreme if setup else None)
    last_close_5m = (
    ov.last_close_5m
    if ov.last_close_5m is not None
    else (c5[-1].close if c5 else None)
)
    breakout = ov.breakout if ov.breakout is not None else (setup.breakout if setup else "N")
    vol_pass_val = ov.volume_pass if ov.volume_pass is not None else (setup.volume_pass if setup else "P")
    closes_cnt = ov.closes_beyond_trigger if ov.closes_beyond_trigger is not None else cl

    _reset_daily_counters_if_needed()
    daily_limit_hit = state.daily_trade_count >= 3 or state.daily_loss_streak >= 2

    inp = EngineInput(
    side_bias=bias, flags=flags, range_break_confirmed=rb,
    trigger=trigger,
    pullback_extreme=pullback_extreme,
    last_close_5m=last_close_5m,
    current_price=last_price,  # NEW: live market price

    breakout=breakout,
    volume_pass=vol_pass_val,
    volume_advisory=bool(ov.volume_advisory),
    closes_beyond_trigger=closes_cnt,

    manual_entry=ov.manual_entry if ov.manual_entry is not None else entry1,
    manual_entry2=ov.manual_entry2 if ov.manual_entry2 is not None else entry2,

    candles_without_new_extreme=tstop,
    entry_premium=ov.entry_premium,
    current_premium=ov.current_premium,
    lots_first=ov.lots_first or 2,
    lots_addon=ov.lots_addon or 2,
)
    out = evaluate(inp)

    decision = out.decision
    reasons = [out.headline_reason]
    if daily_limit_hit and decision == Decision.GO:
        decision = Decision.NOGO
        reasons = ["Daily limit reached (3 trades or 2 losses in a row). No more trades today."]

    avg_vol_ratio = None
    vp20 = volume_pass(c15, idx)
    if setup and setup.volume_ratio is not None:
        avg_vol_ratio = setup.volume_ratio

    state.last_state = {
        "timestamp": mh.now_ist().isoformat(),
        "price": last_price,
        "vwap": vwap[idx],
        "ema20": ema20[idx],
        "volume_ratio": avg_vol_ratio,
        "neutral_flags": flags.__dict__,
        "neutral_flag_count": out.neutral_flag_count,
        "neutral_state": out.neutral_state,
        "side": bias.value,
        "trigger": trigger,
        "trigger_type": setup.trigger_type if setup else None,
        "stop": out.plan.stop if out.plan else None,
        "entry": out.plan.first_entry if out.plan else None,
        "r": out.plan.r if out.plan else None,
        "target1": out.plan.target1 if out.plan else None,
        "target2": out.plan.target2 if out.plan else None,
        "decision": decision.value,
        "reasons": reasons,
        "checkpoints": [c.__dict__ for c in out.checkpoints],
        "alerts": [{"text": a[0], "kind": a[1]} for a in out.alerts],
        "market_open": mh.is_market_open(),
        "token_status": token_status,
        "instrument_key": ikey,
        "expiry": instrument.get("expiry"),
        "daily_trade_count": state.daily_trade_count,
        "daily_loss_streak": state.daily_loss_streak,
        "daily_limit_hit": daily_limit_hit,
        "errors": errors,
    }


async def polling_loop():
    while True:
        try:
            if mh.is_market_open():
                compute_tick()
            else:
                state.last_state = {
                    **state.last_state,
                    "market_open": False,
                    "timestamp": mh.now_ist().isoformat(),
                }
        except Exception:
            state.errors.append(traceback.format_exc())
        await asyncio.sleep(5)  # 5-second polling, per spec


@app.on_event("startup")
async def startup():
    asyncio.create_task(polling_loop())


@app.get("/")
async def root():
    return FileResponse(os.path.join(STATIC_DIR, "dashboard.html"))


@app.get("/api/state")
async def api_state():
    return JSONResponse(state.last_state or {"decision": "WAIT", "reasons": ["Starting up..."]})


@app.post("/api/overrides")
async def set_overrides(ov: ManualOverrides):
    with state.lock:
        # merge: only set fields the caller actually sent (non-None) — full
        # reset is via DELETE /api/overrides
        current = state.overrides.dict()
        new = ov.dict(exclude_unset=True)
        current.update(new)
        state.overrides = ManualOverrides(**current)
    return {"ok": True, "overrides": state.overrides}


@app.delete("/api/overrides")
async def clear_overrides():
    state.overrides = ManualOverrides()
    return {"ok": True}


@app.post("/api/instrument/switch")
async def switch_instrument(instrument_key: str, expiry: Optional[str] = None):
    """Manual switch to the next-month contract near expiry. Never done
    automatically, per spec."""
    adapter = get_adapter()
    if hasattr(adapter, "manual_instrument_key"):
        adapter.manual_instrument_key = instrument_key
        adapter.manual_expiry = expiry
        return {"ok": True}
    raise HTTPException(400, "Current adapter does not support manual instrument override")


@app.post("/api/trade/save")
async def save_trade(entry: TradeLogEntry):
    path = append_trade(entry)
    state.daily_trade_count += 1
    if entry.exit_reason and "stop" in entry.exit_reason.lower():
        state.daily_loss_streak += 1
    elif entry.exit_reason and ("target" in entry.exit_reason.lower()):
        state.daily_loss_streak = 0
    return {"ok": True, "path": path, "daily_trade_count": state.daily_trade_count,
            "daily_loss_streak": state.daily_loss_streak}


@app.get("/api/health")
async def health():
    return {"ok": True, "ist_time": mh.now_ist().isoformat(), "market_open": mh.is_market_open()}
