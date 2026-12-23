from __future__ import annotations

import gzip
import json
import os

from dotenv import load_dotenv

ENV_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", ".env")
)

load_dotenv(ENV_PATH)
import time
from datetime import date, datetime, timedelta
from typing import List, Optional
from urllib.parse import quote

import requests

from ..models import Candle
from .base import DataAdapter

UPSTOX_BASE = "https://api.upstox.com"
INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
CACHE_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data")
INSTRUMENTS_CACHE = os.path.join(CACHE_DIR, "nse_instruments.json")
INSTRUMENTS_CACHE_META = os.path.join(CACHE_DIR, "nse_instruments.meta.json")


class UpstoxError(RuntimeError):
    def __init__(self, status_code: int, body: str):
        super().__init__(f"Upstox API error {status_code}: {body}")
        self.status_code = status_code
        self.body = body


class UpstoxAdapter(DataAdapter):
    """
    Credentials are read ONLY from environment variables, never hard-coded
    or logged:
      UPSTOX_API_KEY, UPSTOX_API_SECRET  - from your Upstox developer app
      UPSTOX_ACCESS_TOKEN                - generated daily (expires 3:30 AM
                                            IST next day); see
                                            scripts/get_access_token.py

    manual_instrument_key: if set (e.g. via the dashboard's "switch to next
    month" control near expiry), this overrides automatic nearest-expiry
    resolution. Never changed automatically, per spec.
    """

    def __init__(self, manual_instrument_key: Optional[str] = None,
                 manual_expiry: Optional[str] = None):
        self.manual_instrument_key = manual_instrument_key
        self.manual_expiry = manual_expiry
        self._session = requests.Session()
        self._last_quote_cache: dict[str, tuple[float, float]] = {}  # key -> (ts, ltp)

    # ---------- auth ----------

    def _token(self) -> Optional[str]:
        return os.environ.get("UPSTOX_ACCESS_TOKEN")

    def _headers(self) -> dict:
        token = self._token()
        if not token:
            raise UpstoxError(401, "UPSTOX_ACCESS_TOKEN is not set in the environment")
        return {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        }

    def token_status(self) -> str:
        token = self._token()


        if not token:
            return "missing"
        return "ok"

    def _get(self, url: str) -> dict:
        r = self._session.get(url, headers=self._headers(), timeout=12)
        if r.status_code >= 400:
            raise UpstoxError(r.status_code, r.text[:500])
        return r.json()

    # ---------- instruments ----------

    def _load_instrument_master(self) -> list[dict]:
        os.makedirs(CACHE_DIR, exist_ok=True)
        today = date.today().isoformat()
        if os.path.exists(INSTRUMENTS_CACHE_META):
            try:
                with open(INSTRUMENTS_CACHE_META) as f:
                    meta = json.load(f)
                if meta.get("date") == today and os.path.exists(INSTRUMENTS_CACHE):
                    with open(INSTRUMENTS_CACHE) as f:
                        return json.load(f)
            except (json.JSONDecodeError, OSError):
                pass
        # (re)download — this endpoint needs no auth header
        r = self._session.get(INSTRUMENTS_URL, timeout=60)
        r.raise_for_status()
        raw = gzip.decompress(r.content)
        data = json.loads(raw)
        with open(INSTRUMENTS_CACHE, "w") as f:
            json.dump(data, f)
        with open(INSTRUMENTS_CACHE_META, "w") as f:
            json.dump({"date": today}, f)
        return data

    def resolve_front_month_future(self, as_of: Optional[date] = None) -> dict:
        if self.manual_instrument_key:
            return {
                "instrument_key": self.manual_instrument_key,
                "trading_symbol": "MANUAL_OVERRIDE",
                "expiry": self.manual_expiry,
                "lot_size": int(os.environ.get("NIFTY_LOT_SIZE", "75")),
                "manual_override": True,
            }
        as_of = as_of or date.today()
        instruments = self._load_instrument_master()
        futs = [
            i for i in instruments
            if i.get("segment") == "NSE_FO" and i.get("name") == "NIFTY"
            and i.get("instrument_type") == "FUT"
        ]
        if not futs:
            raise RuntimeError("No NIFTY futures contracts found in instrument master")
        for i in futs:
            i["_expiry_date"] = datetime.utcfromtimestamp(i["expiry"] / 1000).date()
        futs = [i for i in futs if i["_expiry_date"] >= as_of]
        futs.sort(key=lambda i: i["_expiry_date"])
        front = futs[0]
        return {
            "instrument_key": front["instrument_key"],
            "trading_symbol": front.get("trading_symbol"),
            "expiry": front["_expiry_date"].isoformat(),
            "lot_size": front.get("lot_size", 75),
            "manual_override": False,
        }

    # ---------- candles ----------

    def get_candles(self, instrument_key: str, unit: str, interval: int,
                     from_date: date, to_date: date) -> List[Candle]:
        key_enc = quote(instrument_key, safe="")
        out: list[Candle] = []

        # Historical part (everything strictly before today)
        today = date.today()
        hist_to = min(to_date, today - timedelta(days=1))
        if from_date <= hist_to:
            url = (f"{UPSTOX_BASE}/v3/historical-candle/{key_enc}/{unit}/{interval}/"
                   f"{hist_to.isoformat()}/{from_date.isoformat()}")
            data = self._get(url)
            out.extend(self._parse_candles(data))

        # Intraday part (today), if requested range includes today
        if to_date >= today:
            url = f"{UPSTOX_BASE}/v3/historical-candle/intraday/{key_enc}/{unit}/{interval}"
            try:
                data = self._get(url)
                out.extend(self._parse_candles(data))
            except UpstoxError as e:
                if e.status_code not in (400, 404):  # no data yet before market open etc.
                    raise

        out.sort(key=lambda c: c.timestamp)
        # de-dupe on timestamp (historical/intraday can overlap at the boundary)
        seen = set()
        deduped = []
        for c in out:
            if c.timestamp in seen:
                continue
            seen.add(c.timestamp)
            deduped.append(c)
        return deduped

    @staticmethod
    def _parse_candles(data: dict) -> List[Candle]:
        rows = data.get("data", {}).get("candles", [])
        out = []
        for row in rows:
            ts = datetime.fromisoformat(row[0])
            out.append(Candle(timestamp=ts, open=row[1], high=row[2], low=row[3],
                               close=row[4], volume=row[5], oi=row[6] if len(row) > 6 else 0.0))
        return out

    # ---------- live price (polling; see README for the WebSocket note) ----------

    def get_last_price(self, instrument_key: str) -> Optional[float]:
        """Polls the Market Quote LTP endpoint. Cached for 1s to avoid
        hammering the API if called from multiple places in one tick."""
        now = time.time()
        cached = self._last_quote_cache.get(instrument_key)
        if cached and now - cached[0] < 1.0:
            return cached[1]
        key_enc = quote(instrument_key, safe="")
        url = f"{UPSTOX_BASE}/v2/market-quote/ltp?instrument_key={key_enc}"
        data = self._get(url)
        quotes = data.get("data", {})
        if not quotes:
            return None
        row = next(iter(quotes.values()))
        ltp = row.get("last_price")
        if ltp is not None:
            self._last_quote_cache[instrument_key] = (now, ltp)
        return ltp
