from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
from typing import List, Optional

from ..models import Candle


class DataAdapter(ABC):
    """Everything the engine needs from a market-data source. READ-ONLY:
    no adapter implementation may expose order placement."""

    @abstractmethod
    def resolve_front_month_future(self, as_of: Optional[date] = None) -> dict:
        """Returns {instrument_key, trading_symbol, expiry (date), lot_size}
        for the nearest-expiry NIFTY futures contract."""

    @abstractmethod
    def get_candles(self, instrument_key: str, unit: str, interval: int,
                     from_date: date, to_date: date) -> List[Candle]:
        """Historical + intraday candles, oldest -> newest, IST timestamps.
        unit: 'minutes' | 'hours' | 'days'. Implementations should merge
        the historical and current-day intraday endpoints as needed."""

    @abstractmethod
    def get_last_price(self, instrument_key: str) -> Optional[float]:
        """Latest traded price (LTP) for the instrument."""

    @abstractmethod
    def token_status(self) -> str:
        """'ok' | 'missing' | 'expired' | 'error:<detail>' — used to show a
        clear message in the UI when the daily access token needs renewal."""
