"""Frozen Phase 3B daily signal and ETF execution rules."""

import numpy as np
import pandas as pd

SYMS = ("TQQQ", "SQQQ")


def close_features(daily, trend=200, eff=0.25):
    """All decisions for an open use only the preceding session or earlier."""
    c = daily["QQQ"].Close
    ema = lambda k: c.ewm(span=k, adjust=False, min_periods=k).mean()
    fast, mid, slow = ema(10), ema(50), ema(trend)
    er = c.diff(20).abs() / c.diff().abs().rolling(20).sum()
    up = (c > slow) & (mid > slow) & (fast > mid) & (c > fast) & (mid > mid.shift(5))
    down = (
        (c < slow)
        & (mid < slow)
        & (fast < mid)
        & (c < c.shift(1).rolling(10).min())
        & (mid < mid.shift(5))
    )
    f = pd.DataFrame(
        {
            "entry": np.select(
                [up & (er >= eff), down & (er >= eff)], SYMS, default=""
            ),
            "TQQQ_exit": (c < ema(20)) | (fast < mid),
            "SQQQ_exit": (c > fast) | (fast > mid),
            "asof": c.index,
            "efficiency": er,
        },
        index=c.index,
    )
    for s in SYMS:
        f[s + "_vol"] = daily[s].Close.pct_change().rolling(20).std()
    return f


def weight(rule, vol, scaled=True):
    if not np.isfinite(vol) or vol <= 0:
        return 0.0
    return min(rule["cap"], rule["vol_target"] / vol) if scaled else rule["cap"]


def barrier(o, h, l, stop, target):
    if o <= stop:
        return o, "gap_stop"
    if o >= target:
        return o, "gap_target"
    if l <= stop:
        return stop, "stop"
    if h >= target:
        return target, "target"
    return None, ""


def next_stop(entry, high, stop, rule, mult):
    if high >= entry * (1 + rule["lock_trigger"]):
        return max(stop, entry * 1.01, high * (1 - rule["trail"] * mult))
    return stop
