"""Synthetic checks for the isolated daily research strategy."""

import importlib.util
from pathlib import Path

import pandas as pd
import pytest

path = Path(__file__).resolve().parents[1] / "research/phase3b/study.py"
spec = importlib.util.spec_from_file_location("redesign", path)
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)


@pytest.mark.parametrize(
    "o,h,l,expected",
    [
        (80, 125, 70, (80, "gap_stop")),
        (121, 130, 79, (121, "gap_target")),
        (100, 121, 80, (93, "stop")),
        (100, 120, 94, (115, "target")),
        (100, 114, 94, (None, "")),
    ],
)
def test_barrier_precedence(o, h, l, expected):
    assert s.barrier(o, h, l, 93, 115) == expected


def fixture_frame(n):
    dates = pd.bdate_range("2020-01-02", periods=n + 1)
    data = pd.DataFrame({"asof": dates[:-1], "entry": "TQQQ"}, index=dates[1:])
    for sym in s.SYMS:
        for field, value in {
            "Open": 100,
            "High": 103,
            "Low": 99,
            "Close": 101,
            "exit": False,
            "vol": 0.02,
        }.items():
            data[sym + "_" + field] = value
    return data


def replay(d, **kwargs):
    return s.simulate(d, (d.index[0], d.index[-1]), 1, **kwargs)


def test_next_session_trail_and_gap():
    d = fixture_frame(2)
    d.iloc[0, d.columns.get_loc("TQQQ_High")] = 110
    _, _, t = replay(d)
    assert len(t) == 1 and t.iloc[0].reason == "gap_stop"
    assert t.iloc[0].exit == d.index[1].date()
    assert t.iloc[0].exit_px == 100


def test_trail_never_loosens():
    assert s.next_stop(100, 108, 105, s.P["TQQQ"], 1) == 105
    assert s.next_stop(100, 106, 93, s.P["TQQQ"], 1) == 101


def test_separate_rules_and_costs():
    d = fixture_frame(1)
    d["SQQQ_Low"] = d["TQQQ_Low"] = 94
    _, _, long = replay(d)
    d["entry"] = "SQQQ"
    _, _, inverse = replay(d)
    assert long.iloc[0].reason == "end_mark"
    assert inverse.iloc[0].reason == "stop"
    assert inverse.iloc[0].return_pct == pytest.approx(
        100 * (0.95 * 0.9995 / 1.0005 - 1)
    )
    assert inverse.iloc[0].weight_pct == 6


def test_no_same_day_signal():
    d = fixture_frame(2)
    d["asof"] = d.index
    with pytest.raises(ValueError):
        replay(d)


def test_exposure_caps():
    assert s.weight(s.P["TQQQ"], 0.01) == 0.10
    assert s.weight(s.P["TQQQ"], 0.06) == 0.05
    assert s.weight(s.P["SQQQ"], 0.1) == 0.02
    assert s.weight(s.P["TQQQ"], float("nan")) == 0


def test_future_prices_do_not_change_open_decisions():
    d = pd.DataFrame(
        {"Close": range(1, 251)}, index=pd.bdate_range("2017-01-02", periods=250)
    )
    before = s.features(dict.fromkeys(["QQQ", *s.SYMS], d), 200, 0.25)
    d.iloc[-1] = 1
    after = s.features(dict.fromkeys(["QQQ", *s.SYMS], d), 200, 0.25)
    pd.testing.assert_frame_equal(before, after)
    assert after.iloc[-1].entry == "TQQQ"


def test_range_filter_blocks_chop():
    d = pd.DataFrame(
        {"Close": [100 + i % 2 for i in range(250)]},
        index=pd.bdate_range("2018-01-01", periods=250),
    )
    f = s.features(dict.fromkeys(["QQQ", *s.SYMS], d), 200, 0.25)
    assert (f.entry.iloc[210:] == "").all()


def test_hold_and_drawdown():
    d = fixture_frame(8)
    d["entry"] = "SQQQ"
    d["SQQQ_Close"] = 99
    m, _c, t = replay(d, bps=0)
    assert t.iloc[0].days == 6
    assert t.iloc[0].reason == "time"
    assert t.iloc[1].entry > t.iloc[0].exit
    assert m["maxdd_pct"] == pytest.approx(-0.06)
    assert t.pnl.sum() == pytest.approx(m["ending"] - s.BASE)
