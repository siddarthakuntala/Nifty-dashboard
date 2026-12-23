from __future__ import annotations

import csv
from datetime import date, datetime
from typing import List, Optional

from ..models import Candle
from .base import DataAdapter


class CsvAdapter(DataAdapter):
    """Reads 5-minute (or any single interval) candles from a CSV file with
    columns: timestamp,open,high,low,close,volume[,oi]
    timestamp must be ISO 8601, IST (e.g. 2025-01-02T09:15:00+05:30).

    Used by tests/replay.py to run the rule engine over historical data
    without touching the network, and as a template for swapping in any
    other feed per the adapter interface.
    """

    def __init__(self, csv_path: str):
        self.csv_path = csv_path
        self._candles = self._load()

    def _load(self) -> List[Candle]:
        out = []
        with open(self.csv_path, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                out.append(Candle(
                    timestamp=datetime.fromisoformat(row["timestamp"]),
                    open=float(row["open"]), high=float(row["high"]),
                    low=float(row["low"]), close=float(row["close"]),
                    volume=float(row["volume"]), oi=float(row.get("oi", 0) or 0),
                ))
        out.sort(key=lambda c: c.timestamp)
        return out

    def resolve_front_month_future(self, as_of: Optional[date] = None) -> dict:
        return {"instrument_key": "CSV|REPLAY", "trading_symbol": "REPLAY",
                "expiry": None, "lot_size": 75, "manual_override": True}

    def get_candles(self, instrument_key: str, unit: str, interval: int,
                     from_date: date, to_date: date) -> List[Candle]:
        return [c for c in self._candles
                if from_date <= c.timestamp.date() <= to_date]

    def get_last_price(self, instrument_key: str) -> Optional[float]:
        return self._candles[-1].close if self._candles else None

    def token_status(self) -> str:
        return "ok"

    def all_candles(self) -> List[Candle]:
        return self._candles
