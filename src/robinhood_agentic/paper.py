"""Forward-only paper books. Finalize each session after close, never place orders."""

import json
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .config import load_settings
from .log_backend import DryAuditWriter
from .paper_rules import SYMS, barrier, close_features, next_stop, weight
from .run_context import utc_now_iso

INITIAL = 100_000.0
FEE = 0.0005
RULES = {
    "TQQQ": {
        "stop": 0.07,
        "target": 0.15,
        "lock_trigger": 0.06,
        "trail": 0.05,
        "max_days": 15,
        "cap": 0.10,
        "vol_target": 0.003,
    },
    "SQQQ": {
        "stop": 0.05,
        "target": 0.09,
        "lock_trigger": 0.04,
        "trail": 0.035,
        "max_days": 6,
        "cap": 0.06,
        "vol_target": 0.002,
    },
}
BOOKS = {
    "A": "Phase 3B TQQQ / SQQQ",
    "B": "Phase 3B TQQQ only",
    "C": "Passive QQQ 10% initial",
}
TICKERS = ("QQQ", *SYMS)


def plan(p, key, signal):
    """Freeze the next open instruction. Never inspect that session's candle."""
    p.update(next_action="CASH", next_weight=0.0, reason="")
    sym = p["symbol"]
    if key == "C":
        p.update(
            next_action="HOLD" if sym else "BUY QQQ", next_weight=0.0 if sym else 0.10
        )
    elif sym:
        timed = p["age"] >= RULES[sym]["max_days"]
        if timed or signal[sym + "_exit"]:
            p.update(next_action="SELL", reason="time" if timed else "trend")
        else:
            p["next_action"] = "HOLD"
    else:
        candidate = signal["entry"]
        if candidate == "TQQQ" or (candidate == "SQQQ" and key == "A"):
            size = weight(RULES[candidate], signal[candidate + "_vol"])
            if size > 0:
                p.update(next_action="BUY " + candidate, next_weight=float(size))
    return p


def initialize(signal):
    return {
        key: plan(
            {
                "strategy": name,
                "cash": INITIAL,
                "equity": INITIAL,
                "peak": INITIAL,
                "pnl": 0.0,
                "return_pct": 0.0,
                "drawdown_pct": 0.0,
                "max_dd_pct": 0.0,
                "symbol": "",
                "units": 0.0,
                "age": 0,
                "realized": 0.0,
                "fees": 0.0,
                "closed": 0,
                "wins": 0,
                "fills": [],
                "daily_pnl": 0.0,
            },
            key,
            signal,
        )
        for key, name in BOOKS.items()
    }


def advance(key, old, bars, signal, session):
    """Roll one prior close through open, protective exits, close and next plan."""
    p = dict(old, fills=[])
    sym = p["symbol"]
    action = p["next_action"]
    if sym:
        # Rebase adjusted quantities and thresholds for dividends and splits.
        ratio = bars[sym]["prev"] / p["mark"]
        p["units"] /= ratio
        for field in ("entry", "stop", "target"):
            if field in p:
                p[field] *= ratio
    elif action.startswith("BUY "):
        sym = action.split()[1]
        px = bars[sym]["Open"]
        paid = p["cash"] * p["next_weight"]
        units = paid / (px * (1 + FEE))
        cost = units * px * FEE
        p.update(
            symbol=sym,
            cash=p["cash"] - paid,
            units=units,
            entry=px,
            paid=paid,
            opened=session,
            fees=p["fees"] + cost,
        )
        p["fills"].append(
            {
                "side": "buy",
                "symbol": sym,
                "units": units,
                "price": px,
                "fee": cost,
                "reason": "prior_close",
            }
        )
        if key != "C":
            p.update(
                stop=px * (1 - RULES[sym]["stop"]),
                target=px * (1 + RULES[sym]["target"]),
            )
    if sym:
        bar = bars[sym]
        p["mark"] = bar["Close"]
        if key != "C":
            o, h, low = bar["Open"], bar["High"], bar["Low"]
            px, why = barrier(o, h, low, p["stop"], p["target"])
            if action == "SELL" and not why.startswith("gap"):
                px, why = o, p["reason"]
            if px is not None:
                if why == "stop" and p["stop"] > p["entry"]:
                    why = "profit_lock"
                gross = p["units"] * px
                cost = gross * FEE
                gain = gross - cost - p["paid"]
                p["fills"].append(
                    {
                        "side": "sell",
                        "symbol": sym,
                        "units": p["units"],
                        "price": px,
                        "fee": cost,
                        "reason": why,
                        "pnl": gain,
                        "opened": p["opened"],
                    }
                )
                p.update(
                    cash=p["cash"] + gross - cost,
                    realized=p["realized"] + gain,
                    closed=p["closed"] + 1,
                    wins=p["wins"] + int(gain > 0),
                    fees=p["fees"] + cost,
                    units=0.0,
                    symbol="",
                    age=0,
                )
                for field in ("mark", "entry", "stop", "target", "paid", "opened"):
                    p.pop(field)
            else:
                p["stop"] = next_stop(p["entry"], h, p["stop"], RULES[sym], 1.0)
        if p["symbol"]:
            p["age"] += 1
    equity = p["cash"] + p["units"] * p.get("mark", 0.0)
    peak = max(equity, p["peak"])
    dd = 100 * (equity / peak - 1)
    p.update(
        equity=equity,
        peak=peak,
        daily_pnl=equity - old["equity"],
        pnl=equity - INITIAL,
        return_pct=100 * (equity / INITIAL - 1),
        drawdown_pct=dd,
        max_dd_pct=min(dd, p["max_dd_pct"]),
    )
    return plan(p, key, signal)


def session_due(now):
    import exchange_calendars as xc

    cal = xc.get_calendar("XNYS")
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    session = cal.date_to_session(today, direction="previous")
    if now < cal.session_close(session) + pd.Timedelta(hours=1):
        session = cal.previous_session(session)
    return cal, session


def prices(end):
    import yfinance as yf

    data = {}
    for sym in TICKERS:
        frame = yf.Ticker(sym).history(
            period="5y",
            interval="1d",
            auto_adjust=True,
            actions=False,
            prepost=False,
            timeout=15,
        )
        if frame.empty:
            raise ValueError("Empty price history for " + sym)
        frame.index = (
            frame.index.tz_convert("America/New_York").tz_localize(None).normalize()
        )
        data[sym] = frame.loc[:end, ["Open", "High", "Low", "Close"]].astype(float)
    return data


def validate(data, expected):
    for sym in TICKERS:
        d = data[sym]
        if (
            not d.index.is_monotonic_increasing
            or d.index.has_duplicates
            or not d.index[-len(expected) :].equals(expected)
            or not np.isfinite(d.values).all()
            or (d.values <= 0).any()
            or (d.High < d[["Open", "Close"]].max(axis=1) * 0.999999).any()
            or (d.Low > d[["Open", "Close"]].min(axis=1) * 1.000001).any()
        ):
            raise ValueError("Missing or invalid daily bars for " + sym)


def flush(db, writer):
    for day, raw in db.execute(
        "select day,payload from ledger where sent=0 order by day"
    ).fetchall():
        writer.append("paper", json.loads(raw))
        with db:
            db.execute("update ledger set sent=1 where day=?", (day,))
        print(f"[paper] {day} A/B/C synchronized to Supabase", flush=True)


def poll(path, writer, now, fetch=prices):
    cal, end = session_due(now)
    with closing(sqlite3.connect(path)) as db:
        db.execute(
            "create table if not exists ledger(day text primary key,payload text not null,sent integer not null default 0)"
        )
        flush(db, writer)
        row = db.execute(
            "select day,payload from ledger order by day desc limit 1"
        ).fetchone()
        last = pd.Timestamp(row[0]) if row else None
        if row and last >= end:
            return
        start = cal.next_session(last) if row else end
        days = cal.sessions_in_range(start, end)
        data = fetch(end)
        validate(data, cal.sessions_in_range(cal.session_offset(start, -300), end))
        signals = close_features(data)
        prior = json.loads(row[1]) if row else None
        for day in days:
            date = str(day.date())
            sig = signals.loc[day].to_dict()
            sig.pop("asof")
            bars = {
                s: dict(
                    d.loc[day].to_dict(),
                    prev=float(d.at[cal.previous_session(day), "Close"]),
                )
                for s, d in data.items()
            }
            # A first launch after the bell cannot fill at an earlier open.
            late_start = bool(
                prior
                and prior["event_type"] == "paper_start"
                and pd.Timestamp(prior["timestamp_utc"]) >= cal.session_open(day)
            )
            if prior and not late_start:
                books = {
                    k: advance(k, prior["portfolios"][k], bars, sig, date)
                    for k in BOOKS
                }
            else:
                books = initialize(sig)
            event = {
                "source": "phase4",
                "environment": "dry_run",
                "run_id": "phase4:v1:" + date,
                "timestamp_utc": utc_now_iso(),
                "event_type": "paper_close" if prior else "paper_start",
                "session": date,
                "signal": sig,
                "portfolios": books,
                "bars": bars,
                "revision": os.getenv("RENDER_GIT_COMMIT"),
                "next_session": str(cal.next_session(day).date()),
                "catch_up": day < end,
                "skipped_late_start": late_start,
            }
            with db:
                db.execute(
                    "insert into ledger(day,payload) values (?,?)",
                    (date, json.dumps(event, allow_nan=False)),
                )
            flush(db, writer)
            prior = event


def main():
    cfg = load_settings()
    if (
        cfg.environment != "dry_run"
        or cfg.auto_approve
        or cfg.enable_real_mcp
        or cfg.enable_real_mcp_orders
        or os.getenv("DRY_RUN") != "true"
        or not cfg.dry_audit_dsn
    ):
        raise RuntimeError(
            "Paper worker requires dry-run settings and a restricted writer"
        )
    if cfg.runner_state_path.with_name("STOP").exists():
        return
    poll(
        cfg.runner_state_path.with_name("paper_v1.sqlite3"),
        DryAuditWriter(cfg.dry_audit_dsn),
        datetime.now(UTC),
    )


if __name__ == "__main__":
    main()
