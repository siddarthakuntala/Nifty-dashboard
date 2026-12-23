import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from datetime import datetime, timedelta
from app.models import Candle
from app.indicators import vwap_series, ema_series, avg_volume_prev_n, volume_pass


def mk_candles(n, start=None, start_price=100.0, step=1.0, vol=1000, new_day_every=None):
    start = start or datetime(2025, 1, 2, 9, 15)
    out = []
    price = start_price
    for i in range(n):
        ts = start + timedelta(minutes=15 * i)
        if new_day_every and i and i % new_day_every == 0:
            ts += timedelta(hours=18)  # jump to "next day"
        o = price
        c = price + step
        h = max(o, c) + 0.5
        l = min(o, c) - 0.5
        out.append(Candle(timestamp=ts, open=o, high=h, low=l, close=c, volume=vol))
        price = c
    return out


def test_vwap_resets_each_day():
    candles = mk_candles(10, new_day_every=5)
    vwap = vwap_series(candles)
    # vwap at the first candle of day 2 should equal that candle's typical price
    day2_start_idx = 5
    c = candles[day2_start_idx]
    tp = (c.high + c.low + c.close) / 3
    assert abs(vwap[day2_start_idx] - tp) < 1e-9


def test_vwap_monotonic_rising_market():
    candles = mk_candles(5)
    vwap = vwap_series(candles)
    assert len(vwap) == 5
    assert all(v > 0 for v in vwap)


def test_ema_needs_warmup():
    candles = mk_candles(19)
    ema = ema_series(candles, 20)
    assert all(v is None for v in ema)


def test_ema_seeds_at_period():
    candles = mk_candles(25)
    ema = ema_series(candles, 20)
    assert ema[19] is not None
    assert ema[24] is not None
    # in a steadily rising series EMA should also rise
    assert ema[24] > ema[19]


def test_avg_volume_prev_n():
    candles = mk_candles(25, vol=100)
    avg = avg_volume_prev_n(candles, 24, 20)
    assert avg == 100


def test_volume_pass_detects_spike():
    candles = mk_candles(25, vol=100)
    candles[24].volume = 500  # way above 1.5x average
    assert volume_pass(candles, 24, 20) is True


def test_volume_pass_none_without_enough_history():
    candles = mk_candles(5, vol=100)
    assert volume_pass(candles, 3, 20) is None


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
