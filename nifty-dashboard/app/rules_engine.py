"""
Rule engine for the NIFTY CE/PE/Neutral dashboard.

This is a faithful port of the manual dashboard's JS logic
(NIFTY_Quick_Dashboard__CE___PE___Neutral_.html) to Python, extended to
consume live candles instead of hand-tapped buttons. The arithmetic
(stop/R/T1/T2/tick rounding/round-number rule) is unchanged from the
original and is covered by tests/test_rules_engine.py using the exact
numbers you supplied.

READ-ONLY: this module never places, modifies or cancels any order.
It only produces a decision + reasons for a human to act on, or not.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List, Tuple


STEP = 100          # round-number step (points)
TOL = 20             # round-number bonus tolerance (points)
BUF = 4              # stop buffer beyond pullback extreme (points)
TICK = 0.05          # NIFTY futures tick size


def tick_round(x: float, ce: bool) -> float:
    """Round to the 0.05 tick on the 'safer' side.

    CE (side=+1): floor -> targets/stops round DOWN (toward entry / more
    conservative profit-taking).
    PE (side=-1): ceil  -> targets/stops round UP (toward entry / more
    conservative profit-taking).
    This matches the original JS: tk=(x,d)=>d>0?floor(x/.05+eps)*.05
                                           :ceil(x/.05-eps)*.05
    """
    if ce:
        return _floor_tick(x)
    return _ceil_tick(x)


def _floor_tick(x: float) -> float:
    import math
    return round(math.floor(x / TICK + 1e-9) * TICK, 2)


def _ceil_tick(x: float) -> float:
    import math
    return round(math.ceil(x / TICK - 1e-9) * TICK, 2)


class Side(str, Enum):
    CE = "CE"
    PE = "PE"
    NONE = "NONE"


class Decision(str, Enum):
    GO = "GO"
    WAIT = "WAIT"
    NOGO = "NOGO"
    NEUTRAL = "NEUTRAL"
    EXIT = "EXIT"


@dataclass
class Checkpoint:
    name: str
    ok: bool
    info: str
    required: bool
    pending: bool = False


@dataclass
class NeutralFlags:
    """The 6 flags from section 4 of the spec. True = flag raised."""
    vwap_cross_3_of_8: bool = False
    vwap_ema_tight_flat: bool = False
    last6_in_70pt_range: bool = False
    no_volume_pass_last6: bool = False
    reclaim_or_timestop_2h: bool = False
    inside_first_hour_range: bool = False

    def count(self) -> int:
        return sum([
            self.vwap_cross_3_of_8, self.vwap_ema_tight_flat,
            self.last6_in_70pt_range, self.no_volume_pass_last6,
            self.reclaim_or_timestop_2h, self.inside_first_hour_range,
        ])

    def state(self, range_break_confirmed: bool) -> str:
        if range_break_confirmed:
            return "TRENDING"  # range break lifts the block regardless of count
        n = self.count()
        if n >= 4:
            return "NEUTRAL"
        if n >= 2:
            return "CAUTION"
        return "TRENDING"


@dataclass
class EngineInput:
    side_bias: Side                 # CE if close>VWAP & >EMA20, PE if close<both, NONE if mixed
    flags: NeutralFlags
    range_break_confirmed: bool

    trigger: Optional[float]        # breakout trigger level (open, or high/low if strong)
    pullback_extreme: Optional[float]  # lowest low (CE) / highest high (PE) of ALL pullback candles
    last_close_5m: Optional[float]  # last 5-min close

    breakout: str                   # "N" none, "B" basic, "S" strong
    volume_pass: str                # "P" pending, "Y" pass, "N" fail
    volume_advisory: bool           # if True, a volume fail is informational only
    closes_beyond_trigger: int      # 0, 1, or 2 (2 = second consecutive close, add-on)

    manual_entry: Optional[float] = None   # locked 1st entry (None => preview at current px/trigger)
    manual_entry2: Optional[float] = None  # locked add-on entry

    candles_without_new_extreme: int = 0   # time-stop counter (3 => exit)
    entry_premium: Optional[float] = None  # optional premium stop
    current_premium: Optional[float] = None
    current_price: Optional[float] = None

    lots_first: int = 2
    lots_addon: int = 2


@dataclass
class PlanLevels:
    side: Side
    first_entry: float
    stop: float
    r: float
    target1: float
    target2: float
    target1_note: str
    target2_note: str
    stop_note: str
    locked: bool
    avg_entry: Optional[float] = None
    addon_entry: Optional[float] = None


@dataclass
class EngineOutput:
    decision: Decision
    side: Side
    headline_reason: str
    checkpoints: List[Checkpoint]
    alerts: List[Tuple[str, str]]   # (text, kind) kind in {"", "info", "warn"}
    plan: Optional[PlanLevels]
    neutral_flag_count: int
    neutral_state: str


def evaluate(inp: EngineInput) -> EngineOutput:
    ce = inp.side_bias == Side.CE
    pe = inp.side_bias == Side.PE
    s = 1 if ce else (-1 if pe else 0)

    neutral_state = inp.flags.state(inp.range_break_confirmed)
    neutral = neutral_state == "NEUTRAL"
    caution = neutral_state == "CAUTION"
    nf = inp.flags.count()

    checkpoints: List[Checkpoint] = []
    checkpoints.append(Checkpoint(
        "Not a neutral market", not neutral,
        f"{nf}/6 flags" + (" · range break confirmed" if inp.range_break_confirmed else ""),
        True,
    ))
    checkpoints.append(Checkpoint(
        "Bias: price beyond VWAP and 20 EMA", inp.side_bias != Side.NONE,
        "mixed" if inp.side_bias == Side.NONE else f"{inp.side_bias.value} side",
        True, pending=inp.side_bias == Side.NONE,
    ))

    decision = Decision.WAIT
    reason = ""
    alerts: List[Tuple[str, str]] = []
    plan: Optional[PlanLevels] = None

    missing = [k for k, v in {
        "trigger": inp.trigger, "pullback_extreme": inp.pullback_extreme,
        "last_close_5m": inp.last_close_5m,
    }.items() if v is None]

    if inp.side_bias == Side.NONE and not neutral:
        decision, reason = Decision.NOGO, "Mixed bias: price is on the wrong side of VWAP or EMA. No CE, no PE."
    elif neutral:
        decision = Decision.NEUTRAL
        reason = f"Neutral market ({nf}/6 flags). NO-GO for CE and PE. Wait for a confirmed range break."
    elif inp.side_bias == Side.NONE:
        reason = "Waiting for bias: price needs to close above or below both VWAP and 20 EMA."
    elif missing:
        reason = f"Waiting for data: {', '.join(missing)} not yet available ({inp.side_bias.value} setup)."

        waiting_checks = [
        "Breakout candle closed above last opposite open" if ce
        else "Breakout candle closed below last opposite open",
        f"Strong: broke its {'high' if ce else 'low'}",
        "Volume above 1.5x" + (" (advisory)" if inp.volume_advisory else ""),
        ]

        for name in waiting_checks:
            required = name != f"Strong: broke its {'high' if ce else 'low'}"
            if "Volume above" in name:
                required = not inp.volume_advisory

            checkpoints.append(Checkpoint(
                name=name,
                ok=False,
                info="waiting for setup",
                required=required,
                pending=True,
            ))

        if caution:
            checkpoints.append(Checkpoint(
                "Caution (2–3 flags): strong trigger only",
                False,
                f"{nf}/6 flags",
                True,
                pending=True,
            ))

        checkpoints.extend([
            Checkpoint(
                "1st 5-min close beyond trigger",
                False, "waiting for trigger", True, pending=True
            ),
            Checkpoint(
                "2nd consecutive close (add-on)",
                False, "waiting for trigger", False, pending=True
            ),
            Checkpoint(
                f"5-min close still {'above' if ce else 'below'} trigger",
                False, "waiting for trigger", True, pending=True
            ),
            Checkpoint(
                "Round number within 20 pts (bonus)",
                False, "waiting for trigger", False, pending=True
            ),
            Checkpoint(
                "Not extended: within 0.5R of trigger",
                False, "waiting for entry and stop", False, pending=True
            ),
            Checkpoint(
                "Stop on the correct side of entry",
                False, "waiting for pullback extreme", True, pending=True
            ),
        ])
    else:
        trig, ext, px = inp.trigger, inp.pullback_extreme, inp.last_close_5m
        
        hold = (px > trig) if ce else (px < trig)
        
        live_hold = (
            (inp.current_price > trig) if ce
            else (inp.current_price < trig)
        ) if inp.current_price is not None else False
        crossed = inp.breakout != "N"
        strong = inp.breakout == "S"

        base = inp.manual_entry if inp.manual_entry is not None else (px if hold else trig)
        sl_raw = ext - s * BUF
        sl = tick_round(sl_raw, ce) if inp.side_bias != Side.NONE else sl_raw
        r = (base - sl) * s
        ok_r = r > 0

        rn = round(trig / STEP) * STEP
        near_round_number = abs(trig - rn) <= TOL
        not_extended = ok_r and abs(px - trig) <= 0.5 * r

        checkpoints.append(Checkpoint(
            f"Breakout candle closed {'above' if ce else 'below'} last opposite open",
            crossed,
            "not yet" if inp.breakout == "N" else ("basic \u2713" if inp.breakout == "S" else "basic"),
            True, pending=not crossed,
        ))
        checkpoints.append(Checkpoint(
            f"Strong: broke its {'high' if ce else 'low'}", strong, f"{trig:.1f}", False,
        ))
        checkpoints.append(Checkpoint(
            "Volume above 1.5x" + (" (advisory)" if inp.volume_advisory else ""),
            inp.volume_pass == "Y",
            {"P": "pending", "Y": "pass", "N": "fail"}[inp.volume_pass],
            not inp.volume_advisory, pending=inp.volume_pass == "P",
        ))
        if caution:
            checkpoints.append(Checkpoint(
                "Caution (2\u20133 flags): strong trigger only", strong, f"{nf}/6 flags", True,
            ))
        cl = inp.closes_beyond_trigger
        checkpoints.append(Checkpoint("1st 5-min close beyond trigger", cl >= 1, f"{cl} so far", True, pending=cl < 1))
        checkpoints.append(Checkpoint("2nd consecutive close (add-on)", cl >= 2, "", False))
        checkpoints.append(Checkpoint(
            f"5-min close still {'above' if ce else 'below'} trigger", hold, f"last close {px:.1f}", True,
        ))
        checkpoints.append(Checkpoint("Round number within 20 pts (bonus)", near_round_number, f"nearest {rn:g}", False))
        checkpoints.append(Checkpoint(
            "Not extended: within 0.5R of trigger", not_extended,
            f"{abs(px - trig):.1f} pts away" if ok_r else "check stop side", False,
        ))
        checkpoints.append(Checkpoint("Stop on the correct side of entry", ok_r, f"SL {sl:.2f}", True))

        required_ok = all(c.ok for c in checkpoints if c.required)
        volume_fail = inp.volume_pass == "N" and not inp.volume_advisory
        reclaim = cl >= 1 and not hold
        flipped = crossed and not hold and cl == 0

        decision = Decision.GO if required_ok else (Decision.NOGO if (volume_fail or reclaim) else Decision.WAIT)

        # T1 / T2 : next round-number level beyond entry, in the trade's direction
        import math
        nxt = (math.floor(base / STEP) + 1) * STEP if ce else (math.ceil(base / STEP) - 1) * STEP
        t1_raw = min(base + r, nxt) if ce else max(base - r, nxt)
        if ok_r and abs(t1_raw - base) < 0.3 * r:
            t1_raw = base + s * r
        t1 = tick_round(t1_raw, ce)
        t2 = tick_round(base + 2 * s * r, ce)

        t1_dist = abs(t1 - base)
        t1_basis = "1R" if ok_r and abs(t1_dist - r) < 0.5 else f"next round number {t1:g}"

        first_lots, addon_lots = inp.lots_first, inp.lots_addon
        e2 = inp.manual_entry2
        avg = ((first_lots * base + addon_lots * e2) / (first_lots + addon_lots)) if (cl >= 2 and e2 is not None) else base

        plan = PlanLevels(
            side=inp.side_bias, first_entry=base, stop=sl, r=r, target1=t1, target2=t2,
            target1_note=f"{'+' if ce else '-'}{t1_dist:.2f} pts \u00b7 {t1_basis}",
            target2_note=f"{'+' if ce else '-'}{2*r:.2f} pts \u00b7 2R",
            stop_note="lowest low \u2212 4" if ce else "highest high + 4",
            locked=inp.manual_entry is not None, avg_entry=avg, addon_entry=e2,
        )

        if decision == Decision.GO:
            reason = (f"{inp.side_bias.value} \u00b7 {'strong' if strong else 'basic'} trigger"
                      + (f" \u00b7 near round no. {rn:g}" if near_round_number else "")
                      + (" \u00b7 caution day" if caution else "")
                      + f" | SL {sl:.2f} \u00b7 T1 {t1:.2f} \u00b7 T2 {t2:.2f} (NIFTY fut) | "
                      + (f"Add {addon_lots} lots now" if cl >= 2 else f"Buy {first_lots} lots now \u00b7 add {addon_lots} on the 2nd close"))
        elif volume_fail:
            reason = "Volume failed on the closed candle. Skip this one (or switch volume to advisory)."
        elif reclaim:
            reason = f"Price is back through the trigger {trig:.1f}. Exit if in; do not add."
        elif flipped:
            reason = f"Price is back inside the trigger {trig:.1f}. Wait for it to reclaim, or re-pick the setup."
        elif not crossed:
            reason = f"Waiting for the {'green' if ce else 'red'} candle to close {'above' if ce else 'below'} the last {'red' if ce else 'green'} open"
        elif inp.volume_pass == "P":
            reason = "Waiting for volume confirmation."
        elif caution and not strong:
            reason = "Caution day (2\u20133 flags): wait for a strong trigger."
        elif cl < 1:
            reason = f"Waiting for the 1st 5-min close {'above ' if ce else 'below '}{trig:.1f}"
        else:
            reason = "Waiting for confirmation."

        if cl >= 1:
            if not hold:
                alerts.append(("TRIGGER RECLAIMED: exit immediately", ""))
            if (px <= sl) if ce else (px >= sl):
                alerts.append(("STOP-LOSS HIT: exit", ""))
            if inp.candles_without_new_extreme >= 3:
                alerts.append((f"TIME STOP: no new {'high' if ce else 'low'} in 3 candles, exit", ""))
            elif inp.candles_without_new_extreme == 2:
                alerts.append((f"Time stop next candle without a new {'high' if ce else 'low'}", "warn"))
            pe_, pc_ = inp.entry_premium, inp.current_premium
            if pe_ and pc_ is not None and pc_ <= pe_ * 0.75:
                alerts.append((f"PREMIUM STOP: premium down {(1 - pc_/pe_)*100:.0f}%, exit", ""))
            if (px >= t2) if ce else (px <= t2):
                alerts.append(("TARGET 2 reached: close the rest", "info"))
            elif (px >= t1) if ce else (px <= t1):
                alerts.append((f"TARGET 1 reached: book 1 lot, stop to average entry {plan.avg_entry:.2f}, trail 5-min swings", "info"))
            if any(a[1] == "" for a in alerts):
                decision = Decision.EXIT
                reason = next(a[0] for a in alerts if a[1] == "")

    return EngineOutput(
        decision=decision, side=inp.side_bias, headline_reason=reason,
        checkpoints=checkpoints, alerts=alerts, plan=plan,
        neutral_flag_count=nf, neutral_state=neutral_state,
    )
