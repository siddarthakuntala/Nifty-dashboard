import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from datetime import datetime, timedelta
from app.models import Candle
from app.setup_detector import find_pullback_breakout, closes_beyond_trigger, candles_without_new_extreme


def c(ts, o, h, l, cl, v=1000):
    return Candle(timestamp=ts, open=o, high=h, low=l, close=cl, volume=v)


def test_ce_basic_breakout_detected():
    t0 = datetime(2025, 1, 2, 9, 15)
    candles = [
        c(t0, 100, 102, 99, 101),                      # green (uptrend context)
        c(t0 + timedelta(minutes=15), 101, 101.5, 97, 98),   # red pullback (open=101, low=97)
        c(t0 + timedelta(minutes=30), 98, 101.2, 97.5, 101.1),   # closes beyond open(101) but NOT beyond high(101.5) -> basic
    ]
    res = find_pullback_breakout(candles, ce=True)
    assert res.breakout == "B"
    assert res.trigger == 101  # last red candle's open
    assert res.pullback_extreme == 97  # lowest low of the (single) pullback candle


def test_ce_strong_breakout_detected():
    t0 = datetime(2025, 1, 2, 9, 15)
    candles = [
        c(t0, 100, 102, 99, 101),
        c(t0 + timedelta(minutes=15), 101, 101.5, 97, 98),    # red: open 101, high 101.5
        c(t0 + timedelta(minutes=30), 98, 104, 97.5, 103),    # closes beyond red's HIGH (101.5) -> strong
    ]
    res = find_pullback_breakout(candles, ce=True)
    assert res.breakout == "S"
    assert res.trigger == 101.5


def test_no_pullback_means_no_setup():
    t0 = datetime(2025, 1, 2, 9, 15)
    candles = [c(t0 + timedelta(minutes=15 * i), 100 + i, 101 + i, 99 + i, 100.5 + i) for i in range(5)]
    res = find_pullback_breakout(candles, ce=True)  # all green, no red pullback
    assert res.breakout == "N"


def test_closes_beyond_trigger_counts_consecutive():
    t0 = datetime(2025, 1, 2, 10, 0)
    candles_5m = [
        c(t0, 100, 101, 99, 99.5),                       # before trigger window
        c(t0 + timedelta(minutes=5), 99.5, 102, 99, 101.5),  # 1st close beyond 101
        c(t0 + timedelta(minutes=10), 101.5, 103, 101, 102.5),  # 2nd close beyond 101
    ]
    cnt, e1, e2 = closes_beyond_trigger(candles_5m, after_ts=t0, trigger=101, ce=True)
    assert cnt == 2
    assert e1 == 101.5
    assert e2 == 102.5


def test_time_stop_counts_candles_without_new_high():
    t0 = datetime(2025, 1, 2, 10, 0)
    candles_5m = [
        c(t0, 100, 105, 99, 103),                 # entry candle, high=105
        c(t0 + timedelta(minutes=5), 103, 104, 102, 103.5),  # no new high -> 1
        c(t0 + timedelta(minutes=10), 103.5, 104.5, 103, 104),  # no new high -> 2
        c(t0 + timedelta(minutes=15), 104, 106, 103.5, 105.5),  # new high -> resets to 0
    ]
    streak = candles_without_new_extreme(candles_5m, entry_ts=t0, ce=True)
    assert streak == 0  # reset by the last candle's new high


if __name__ == "__main__":
    import traceback
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"FAIL {t.__name__}: {e}")
            failed += 1
        except Exception:
            print(f"ERROR {t.__name__}")
            traceback.print_exc()
            failed += 1
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
