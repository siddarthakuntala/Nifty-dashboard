import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.rules_engine import evaluate, EngineInput, NeutralFlags, Side


def base_input(**kw) -> EngineInput:
    defaults = dict(
        side_bias=Side.CE,
        flags=NeutralFlags(),
        range_break_confirmed=False,
        trigger=None, pullback_extreme=None, last_close_5m=None,
        breakout="S", volume_pass="Y", volume_advisory=False,
        closes_beyond_trigger=1,
    )
    defaults.update(kw)
    return EngineInput(**defaults)


def test_case_1_ce_basic_math():
    """CE: trigger 24,492; lowest low 24,466; entry 24,503
    => stop 24,462, R 41, T1 24,544, T2 24,585."""
    inp = base_input(
        side_bias=Side.CE, trigger=24492, pullback_extreme=24466,
        last_close_5m=24503, manual_entry=24503, breakout="S", volume_pass="Y",
        closes_beyond_trigger=1,
    )
    out = evaluate(inp)
    p = out.plan
    assert p.stop == 24462, p.stop
    assert round(p.r, 2) == 41, p.r
    assert p.target1 == 24544, p.target1
    assert p.target2 == 24585, p.target2


def test_case_2_pe_basic_math():
    """PE: trigger 24,712; highest high 24,734; entry 24,694
    => stop 24,738, R 44, T1 24,650, T2 24,606."""
    inp = base_input(
        side_bias=Side.PE, trigger=24712, pullback_extreme=24734,
        last_close_5m=24694, manual_entry=24694, breakout="S", volume_pass="Y",
        closes_beyond_trigger=1,
    )
    out = evaluate(inp)
    p = out.plan
    assert p.stop == 24738, p.stop
    assert round(p.r, 2) == 44, p.r
    assert p.target1 == 24650, p.target1
    assert p.target2 == 24606, p.target2


def test_case_3_ce_after_range_break():
    """CE after a neutral range break: trigger 24,530; pullback low 24,516;
    entry 24,538 => stop 24,512, R 26, T1 24,564, T2 24,590."""
    flags = NeutralFlags(vwap_cross_3_of_8=True, vwap_ema_tight_flat=True,
                          last6_in_70pt_range=True, no_volume_pass_last6=True)
    inp = base_input(
        side_bias=Side.CE, flags=flags, range_break_confirmed=True,
        trigger=24530, pullback_extreme=24516, last_close_5m=24538,
        manual_entry=24538, breakout="S", volume_pass="Y", closes_beyond_trigger=1,
    )
    out = evaluate(inp)
    p = out.plan
    assert p.stop == 24512, p.stop
    assert round(p.r, 2) == 26, p.r
    assert p.target1 == 24564, p.target1
    assert p.target2 == 24590, p.target2
    assert out.neutral_state != "NEUTRAL"  # range break lifts the block


def test_case_4_basic_trigger_round_number():
    """Basic-trigger example: last red open 24,486, entry 24,488
    => stop 24,462, R 26, T1 24,500 (round number closer), T2 24,540."""
    inp = base_input(
        side_bias=Side.CE, trigger=24486, pullback_extreme=24466,
        last_close_5m=24488, manual_entry=24488, breakout="B", volume_pass="Y",
        closes_beyond_trigger=1,
    )
    out = evaluate(inp)
    p = out.plan
    assert p.stop == 24462, p.stop
    assert round(p.r, 2) == 26, p.r
    assert p.target1 == 24500, p.target1
    assert "round number" in p.target1_note
    assert p.target2 == 24540, p.target2


def test_neutral_blocks_both_sides():
    flags = NeutralFlags(vwap_cross_3_of_8=True, vwap_ema_tight_flat=True,
                          last6_in_70pt_range=True, no_volume_pass_last6=True)
    inp = base_input(side_bias=Side.CE, flags=flags, range_break_confirmed=False,
                      trigger=24492, pullback_extreme=24466, last_close_5m=24503)
    out = evaluate(inp)
    assert out.decision.value == "NEUTRAL"


def test_mixed_bias_is_nogo():
    inp = base_input(side_bias=Side.NONE)
    out = evaluate(inp)
    assert out.decision.value == "NOGO"


def test_volume_fail_blocks_go():
    inp = base_input(side_bias=Side.CE, trigger=24492, pullback_extreme=24466,
                      last_close_5m=24503, manual_entry=24503, breakout="S",
                      volume_pass="N", volume_advisory=False, closes_beyond_trigger=1)
    out = evaluate(inp)
    assert out.decision.value != "GO"


def test_reclaim_triggers_exit():
    # price closed back below the CE trigger after at least one close beyond it
    inp = base_input(side_bias=Side.CE, trigger=24492, pullback_extreme=24466,
                      last_close_5m=24480, manual_entry=24503, breakout="S",
                      volume_pass="Y", closes_beyond_trigger=1)
    out = evaluate(inp)
    assert out.decision.value == "EXIT"
    assert any("RECLAIMED" in a[0] for a in out.alerts)


def test_never_mutates_input_on_repeat_calls():
    inp = base_input(side_bias=Side.CE, trigger=24492, pullback_extreme=24466,
                      last_close_5m=24503, manual_entry=24503, breakout="S",
                      volume_pass="Y", closes_beyond_trigger=1)
    out1 = evaluate(inp)
    out2 = evaluate(inp)
    assert out1.plan.target1 == out2.plan.target1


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
