from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel


@dataclass
class Candle:
    timestamp: datetime   # IST, tz-aware
    open: float
    high: float
    low: float
    close: float
    volume: float
    oi: float = 0.0


class TradeLogEntry(BaseModel):
    date: str
    time_in: str
    side: str               # CE / PE
    strike: Optional[str] = None
    expiry: Optional[str] = None
    pattern: Optional[str] = None     # e.g. "pullback-breakout"
    basic_or_strong: Optional[str] = None
    volume_x: Optional[float] = None
    trigger: Optional[float] = None
    entry: Optional[float] = None
    stop: Optional[float] = None
    t1: Optional[float] = None
    t2: Optional[float] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    lots: Optional[int] = None
    premium_in: Optional[float] = None
    premium_out: Optional[float] = None


class ManualOverrides(BaseModel):
    """Everything the trader can type/tap by hand, overriding the live feed.
    Any field left as None means "use the live/auto value"."""
    bias: Optional[str] = None          # "A" above both (CE), "B" below both (PE), "M" mixed
    trigger: Optional[float] = None
    pullback_extreme: Optional[float] = None
    last_close_5m: Optional[float] = None
    breakout: Optional[str] = None      # "N" / "B" / "S"
    volume_pass: Optional[str] = None   # "P" / "Y" / "N"
    volume_advisory: Optional[bool] = None
    closes_beyond_trigger: Optional[int] = None
    manual_entry: Optional[float] = None
    manual_entry2: Optional[float] = None
    flags: Optional[List[int]] = None   # 6 ints 0/1, overrides auto flags where set
    range_break: Optional[bool] = None
    entry_premium: Optional[float] = None
    current_premium: Optional[float] = None
    lots_first: Optional[int] = None
    lots_addon: Optional[int] = None


class StateResponse(BaseModel):
    timestamp: str
    price: Optional[float]
    vwap: Optional[float]
    ema20: Optional[float]
    volume_ratio: Optional[float]
    neutral_flags: dict
    neutral_flag_count: int
    neutral_state: str
    side: str
    trigger: Optional[float]
    trigger_type: Optional[str]
    stop: Optional[float]
    entry: Optional[float]
    r: Optional[float]
    target1: Optional[float]
    target2: Optional[float]
    decision: str
    reasons: List[str]
    checkpoints: List[dict]
    alerts: List[dict]
    market_open: bool
    token_status: str
    instrument_key: Optional[str]
    expiry: Optional[str]
    daily_trade_count: int
    daily_loss_streak: int
    daily_limit_hit: bool
    errors: List[str]
