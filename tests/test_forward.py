"""All forward tests use deterministic candles and isolated files."""

import sqlite3
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from robinhood_agentic import paper as p


def history(end):
    cal, _ = p.session_due(pd.Timestamp("2026-12-20", tz="UTC"))
    days = cal.sessions_in_range("2025-01-01", end)
    c = np.linspace(80, 120, len(days)) + np.sin(np.arange(len(days)) * 0.7) * 0.05
    return {
        s: pd.DataFrame(
            {"Open": c, "Close": c, "High": c * 1.01, "Low": c * 0.99}, index=days
        )
        for s in p.TICKERS
    }


def sig(sym=""):
    return {
        "entry": sym,
        "TQQQ_exit": False,
        "SQQQ_exit": False,
        "TQQQ_vol": 0.02,
        "SQQQ_vol": 0.02,
    }


def bar(o=100, h=101, low=99, close=100, prev=100):
    return {
        s: {"Open": o, "High": h, "Low": low, "Close": close, "prev": prev}
        for s in p.TICKERS
    }


def test_independent_books_and_lag():
    books = p.initialize(sig("SQQQ"))
    out = {
        k: p.advance(k, v, bar(), sig("TQQQ"), "2026-12-21") for k, v in books.items()
    }
    assert [v["symbol"] for v in out.values()] == ["SQQQ", "", "QQQ"]
    assert out["B"]["next_action"] == "BUY TQQQ"
    assert out["A"]["cash"] == 94000 and out["C"]["cash"] == 90000
    assert all(not v["fills"] for v in books.values())
    assert out["A"]["equity"] < p.INITIAL


def test_benchmark_adjustment_and_no_rebalancing():
    first = p.advance("C", p.initialize(sig())["C"], bar(), sig(), "d1")
    next_day = p.advance("C", first, bar(50, 56, 49, 55, 50), sig(), "d2")
    assert next_day["units"] == 2 * first["units"]
    assert next_day["equity"] == pytest.approx(90000 + 10000 * 1.1 / 1.0005)
    assert next_day["fills"] == [] and next_day["fees"] == first["fees"]


def test_same_session_stop_and_drawdown():
    out = p.advance(
        "A", p.initialize(sig("TQQQ"))["A"], bar(100, 120, 91, 101), sig(), "d1"
    )
    assert [x["reason"] for x in out["fills"]] == ["prior_close", "stop"]
    assert out["closed"] == 1 and out["symbol"] == ""
    assert out["realized"] == pytest.approx(out["pnl"])
    assert out["max_dd_pct"] == out["drawdown_pct"] < 0


def test_gap_takes_priority_over_signal():
    first = p.advance(
        "A", p.initialize(sig("TQQQ"))["A"], bar(), dict(sig(), TQQQ_exit=True), "d1"
    )
    out = p.advance("A", first, bar(80, 90, 75, 82), sig(), "d2")
    assert out["fills"][0]["price"] == 80 and out["fills"][0]["reason"] == "gap_stop"
    assert out["units"] == 0


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        ("2026-12-20 20:00", "2026-12-18"),
        ("2026-12-21 21:59", "2026-12-18"),
        ("2026-12-21 22:00", "2026-12-21"),
        ("2026-12-25 22:00", "2026-12-24"),
    ],
)
def test_calendar(now, expected):
    assert p.session_due(pd.Timestamp(now, tz="UTC"))[1] == pd.Timestamp(expected)


def test_late_launch_skips_elapsed_open(tmp_path, monkeypatch):
    path = tmp_path / "late.sqlite3"
    writer = Mock()
    monkeypatch.setattr(p, "utc_now_iso", lambda: "2026-12-21T16:00:00Z")
    p.poll(path, writer, pd.Timestamp("2026-12-21T16:00:00Z"), history)
    p.poll(path, writer, pd.Timestamp("2026-12-23T00:00:00Z"), history)
    _, monday, tuesday = [call.args[1] for call in writer.append.call_args_list]
    assert monday["skipped_late_start"]
    assert all(not b["fills"] and b["cash"] == p.INITIAL for b in monday["portfolios"].values())
    assert len(tuesday["portfolios"]["C"]["fills"]) == 1


def test_commit_then_lost_ack_and_catchup(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "utc_now_iso", lambda: "2026-12-20T00:00:00Z")
    path = tmp_path / "paper.sqlite3"
    saved = {}
    writer = Mock()

    def lost(category, event):
        saved[event["run_id"]] = event
        raise TimeoutError()

    writer.append.side_effect = lost
    now = pd.Timestamp("2026-12-20", tz="UTC")
    with pytest.raises(TimeoutError):
        p.poll(path, writer, now, history)
    writer.append.side_effect = lambda _, e: saved.setdefault(e["run_id"], e)
    bad_fetch = Mock(side_effect=AssertionError)
    p.poll(path, writer, now, bad_fetch)
    assert writer.append.call_args_list[0] == writer.append.call_args_list[1]
    p.poll(path, writer, pd.Timestamp("2026-12-23", tz="UTC"), history)
    p.poll(path, writer, pd.Timestamp("2026-12-23", tz="UTC"), bad_fetch)
    assert len(saved) == 3 and writer.append.call_count == 4
    events = list(saved.values())
    assert [e["session"] for e in events] == ["2026-12-18", "2026-12-21", "2026-12-22"]
    assert [len(e["portfolios"]["C"]["fills"]) for e in events] == [0, 1, 0]
    with sqlite3.connect(path) as db:
        assert db.execute("select sum(sent) from ledger").fetchone()[0] == 3


def test_missing_bar_never_advances(tmp_path):
    def missing(end):
        d = history(end)
        d["SQQQ"] = d["SQQQ"].iloc[:-1]
        return d

    writer = Mock()
    with pytest.raises(ValueError):
        p.poll(
            tmp_path / "paper.db", writer, pd.Timestamp("2026-12-20", tz="UTC"), missing
        )
    writer.append.assert_not_called()


def test_live_settings_block(monkeypatch):
    monkeypatch.setenv("TRADING_ENV", "live")
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("DRY_AUDIT_DSN", "fake")
    with pytest.raises(RuntimeError, match="dry-run"):
        p.main()
