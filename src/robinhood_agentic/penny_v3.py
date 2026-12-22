"""Weighted earnings breakout decisions, independent of any brokerage."""
import pandas as pd

THRESHOLDS = (60, 70, 80)
POINTS = ("catalyst_pts", "volume_pts", "breakout_pts", "float_pts",
          "regime_pts", "retest_pts")


def score(events):
    e = events.copy()
    e["catalyst_pts"] = 10 + 15 * e.quality.astype(int)
    e["volume_pts"] = 10 + 5 * (e.rvol >= 2).astype(int) + 5 * (e.rvol >= 3).astype(int)
    e["breakout_pts"] = 10 + 5 * e.cleared20.astype(int) + 5 * e.strong_close.astype(int)
    e["float_pts"] = (8 * e.float_usd.between(1, 750e6).astype(int)
                      + 7 * e.float_usd.between(1, 250e6).astype(int))
    e["regime_pts"] = 10 * e.up50.astype(int)
    e["retest_pts"] = 10 * (e.signal > e.breakout).astype(int)
    e["score"] = e[list(POINTS)].sum(axis=1)
    e["allowed"] = (
        e.coverage.eq(True) & e.registration.eq(False) & e.financing.eq(False)
        & e.share_growth.lt(.10) & e.release.lt(e.breakout)
        & e.signal.ge(e.breakout) & e.nominal.between(.5, 5, inclusive="left")
        & e.dollars.ge(1e6) & e.rvol.ge(1.5) & e.atr.gt(0)
    ).fillna(False)
    e["risk"] = e.atr * 1.5
    return e


def select(scored, threshold, dates):
    if threshold not in THRESHOLDS:
        raise ValueError("Unsupported threshold")
    good = scored.loc[scored.allowed & (scored.score >= threshold)
                      & scored.breakout.ge(dates[0]) & scored.signal.le(dates[-1])]
    # A later touch cannot replace or improve an already qualified signal.
    first = good.sort_values("signal").drop_duplicates(["symbol", "breakout"])
    return (first.sort_values(["signal", "score", "rvol", "symbol"],
                              ascending=[True, False, False, True])
            .drop_duplicates(["signal", "symbol"]).set_index("signal"))


def choose(training):
    """Maximum return minus drawdown magnitude, requiring ten training trades."""
    eligible = training.loc[training.trades >= 10]
    if eligible.empty:
        raise ValueError("No threshold had ten training trades")
    return int(eligible.sort_values(["net_less_dd", "trades", "threshold"],
                                   ascending=[False, False, True]).iloc[0].threshold)
