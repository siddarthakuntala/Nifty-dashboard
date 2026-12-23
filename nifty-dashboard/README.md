# NIFTY Quick Dashboard — CE / PE / Neutral (live, Upstox)

A **read-only** decision-support dashboard for your CE/PE/Neutral playbook,
built against the live Upstox API. It never places, modifies or cancels any
order — it only tells you GO / WAIT / NO-GO / NEUTRAL / EXIT with the levels
and reasons, exactly like your manual HTML dashboard did, but auto-filled
from live data instead of hand-tapped.

**This is not a demo.** The rule engine's arithmetic (stop, R, T1, T2,
round-number rule, tick rounding) is a direct port of your original
dashboard's JS and is unit-tested against your exact 4 test cases — see
"Tests" below.

## 1. Setup

```bash
cd nifty-dashboard
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`:
- `UPSTOX_API_KEY`, `UPSTOX_API_SECRET`, `UPSTOX_REDIRECT_URI` — from your
  Upstox developer app at https://account.upstox.com/developer/apps. The
  redirect URI must match exactly (e.g. `http://127.0.0.1:3000/callback`).

## 2. Get today's access token

Upstox access tokens **expire daily at 3:30 AM IST**. Run this once each
trading morning before starting the server:

```bash
python3 scripts/get_access_token.py
```

This opens your browser to Upstox login, catches the redirect locally, and
writes `UPSTOX_ACCESS_TOKEN` into `.env` for you. The dashboard shows a
clear banner if the token is missing or has expired — it never fails
silently.

## 3. Run

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000` on your phone or desktop (mobile-first, works
in both light and dark mode). The page polls `GET /api/state` every 5
seconds.

**Run with a single uvicorn worker only.** State (daily trade counter, loss
streak, manual overrides) lives in one process's memory; multiple workers
would each have their own copy and disagree with each other.

## 4. Tests (all pass; run before you trade with this)

```bash
python3 tests/test_rules_engine.py     # your 4 exact numeric test cases + more
python3 tests/test_indicators.py       # VWAP / EMA / volume math
python3 tests/test_setup_detector.py   # pullback/breakout pattern detection
python3 tests/replay.py path/to/5min_candles.csv   # replay mode, section 7
```
Or with pytest: `pytest tests/`.

## 5. Architecture

```
app/
  rules_engine.py     # GO/WAIT/NO-GO/NEUTRAL/EXIT decision + stop/R/T1/T2 math
                       # (ported 1:1 from your dashboard's JS; unit-tested)
  indicators.py        # VWAP (daily reset), EMA20 (continuous), volume avg,
                       # neutral-flags 1/2/3/4/6
  setup_detector.py    # automates section 3 (pullback/breakout pattern)
                       # from raw candles — see "Assumptions" below
  market_hours.py      # IST, 09:15–15:30 Mon–Fri, NSE holidays.json
  models.py            # shared dataclasses / pydantic models
  csv_log.py            # trade-log CSV writer (Excel-compatible columns)
  adapters/
    base.py             # DataAdapter interface — swap Upstox for anything
    upstox_adapter.py    # Upstox Connect: instruments, candles, LTP, auth check
    csv_adapter.py        # for replay mode / offline testing
  main.py               # FastAPI app: 5s polling loop, /api/state, overrides,
                         # trade log, instrument switch
static/dashboard.html   # mobile-first UI, polls /api/state, manual overrides
scripts/get_access_token.py  # daily OAuth helper
tests/                  # unit tests + replay.py
holidays.json           # NSE holidays (source: NSE circular NSE/FAOP/71777)
```

## 6. What the dashboard does automatically vs. what you still do

**Automatic:** bias (VWAP/EMA20), all 6 neutral flags (flag 5 from your own
trade state), pullback/breakout detection, trigger level, stop/R/T1/T2,
volume pass, 5-min close counting, time-stop counter, GO/WAIT/NO-GO/NEUTRAL/
EXIT decision, daily 3-trade / 2-loss limits.

**You still do:** place every order (this is read-only, on purpose),
confirm the token daily, manually switch to the next-month contract near
expiry (`MANUAL_INSTRUMENT_KEY` in `.env`, or `POST /api/instrument/switch`
— **never automatic**, per your spec), type in option premiums if you want
the premium-stop alert, and override any field by hand from the dashboard's
"Manual overrides" panel if you disagree with what it auto-detected.

## 7. Assumptions I made — please confirm these before relying on it live

Your spec said "before coding, list any assumption you're unsure about and
ask me." Here's what needed a judgment call to turn your manual-tap rules
into fully automatic ones. Everything below is also overridable by hand on
the dashboard if it ever gets one wrong:

1. **Live price feed: polling, not WebSocket, by default.** Your original
   spec (written for Kite) asked for a WebSocket with a 5-second polling
   fallback. Upstox's equivalent is the Market Data Feed V3 (protobuf over
   WebSocket). I implemented the REST polling path (Market Quote LTP,
   every 5 seconds) as the adapter's `get_last_price`, since that's fully
   verifiable against Upstox's documented REST contract. **I did not wire
   up the WebSocket feed itself** — decoding its protobuf schema reliably
   needs either the official `upstox-python-sdk` or a verified `.proto`
   file, and I didn't want to guess at wire-format details for something
   you'll trade on. The adapter interface (`get_last_price`) is the single
   place to plug a WebSocket-backed version in later; polling every 5s is
   already within your stated fallback cadence and is what's running now.
2. **Pattern detection (section 3) is inherently a judgment call.** I
   defined "pullback" as the run of opposite-coloured candles immediately
   before the breakout run (no trend-coloured candle in between), capped
   the breakout run at 3 candles, and treated dojis as neutral (skipped,
   don't break a pullback or count toward a breakout). See the docstring
   at the top of `app/setup_detector.py` for the full list. If your eye
   reads a chart differently in an edge case, override the trigger /
   pullback extreme / breakout state by hand on the dashboard — the engine
   underneath is unaffected either way.
3. **Stop-loss tick-rounding.** Your JS only explicitly tick-rounds T1/T2
   (floor for CE, ceil for PE — "safer side" = toward entry). I applied
   the same rounding to the stop for consistency, though your 4 test cases
   never exercised a sub-tick stop value, so this specific line is
   untested against your numbers (T1/T2 are, and pass exactly).
4. **Instrument resolution** downloads Upstox's public NSE instrument
   master (`assets.upstox.com/.../NSE.json.gz`, no auth needed), filters
   `segment=NSE_FO, name=NIFTY, instrument_type=FUT`, and picks the
   nearest unexpired expiry. Cached once per calendar day. Manual override
   via `.env` or the API, never automatic — per your spec.
5. **Holidays**: pulled from the official NSE F&O circular
   (NSE/FAOP/71777, dated 2025-12-12) for 2026, plus 2025 for convenience.
   NSE sometimes issues addenda during the year — re-check in December.
6. **Market quote response shape**: I take the first (only) instrument's
   quote from the LTP endpoint's response map rather than matching a
   specific symbol key, since Upstox's documented key format for that
   endpoint varies by segment. Fine when querying one instrument at a
   time (which is all this app does); flag it if you see `None` prices
   in the UI and I'll tighten it against your actual response.
7. **Single-process, in-memory state.** No database. Daily counters,
   overrides, and instrument choice reset on restart. Fine for a
   personal single-user tool; say so if you want this persisted.
8. **Premium stop** requires you to type in entry/current premium by hand
   (no options LTP polling wired up) since your spec only mentioned this
   as something you'd "type in."

## 8. Safety

- Credentials only ever come from environment variables — never logged,
  never hard-coded.
- No order placement code exists anywhere in this project.
- The big disclaimer on the dashboard is permanent: decision support only,
  not financial advice, you place every order.
