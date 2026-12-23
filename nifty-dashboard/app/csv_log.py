from __future__ import annotations

import csv
import os
from .models import TradeLogEntry

LOG_PATH = os.environ.get("TRADE_LOG_PATH", os.path.join(
    os.path.dirname(__file__), "..", "data", "trade_log.csv"))

COLUMNS = [
    "date", "time_in", "side", "strike", "expiry", "pattern",
    "basic_or_strong", "volume_x", "trigger", "entry", "stop", "t1", "t2",
    "exit_price", "exit_reason", "lots", "premium_in", "premium_out",
]


def append_trade(entry: TradeLogEntry) -> str:
    """Appends one row to the CSV trade log (never the source of truth for
    anything the dashboard decides — this is a record for your own
    bookkeeping / Excel import only). Returns the path written to."""
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    new_file = not os.path.exists(LOG_PATH)
    with open(LOG_PATH, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        if new_file:
            writer.writeheader()
        writer.writerow(entry.dict())
    return LOG_PATH
