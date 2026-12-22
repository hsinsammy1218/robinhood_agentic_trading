"""Run after market close. Isolated, $99 simulation only."""
from contextlib import closing
from datetime import datetime, UTC
import json
import os
from pathlib import Path
import sqlite3

import pandas as pd

from robinhood_agentic.penny99 import initial, advance
from robinhood_agentic.paper import session_due
from .scan99 import scan, history

LOG = Path(os.getenv("LOG_DIR", Path(__file__).resolve().parents[2]/"logs"))/"penny99"
VALID = {"checked", "no_recent_earnings", "no_breakout", "no_setup"}


def report(state):
    if state["environment"] != "dry_run":
        raise ValueError("Expected simulated account")
    event = {k: state[k] for k in ("date", "environment", "equity", "cash", "drawdown",
                                   "positions", "pending", "fills")}
    issues = {k:v for k,v in state["scan"].items() if v not in VALID}
    sells = [f for f in state["fills"] if f["action"] == "sell"]
    return dict(event, source="penny99", event_type="paper_close",
                run_id="penny99:v1:"+state["date"], timestamp_utc=state["checked_at"],
                scanned=len(state["scan"]), skipped=len(issues), issues=issues,
                closed=len(sells), wins=sum(f["pnl"] > 0 for f in sells))


def sync(db, writer):
    db.execute("CREATE TABLE IF NOT EXISTS reported(day TEXT PRIMARY KEY)")
    rows = db.execute("SELECT day,snapshot FROM paper WHERE day NOT IN "
                      "(SELECT day FROM reported) ORDER BY day").fetchall()
    for day, raw in rows:
        event = report(json.loads(raw))
        writer.append("paper", event)
        with db:
            db.execute("INSERT INTO reported VALUES (?)", (day,))
        print(f"[penny99] dry_run reported {day} scanned={event['scanned']} "
              f"skipped={event['skipped']} equity={event['equity']:.2f}", flush=True)



def daily(db, now, scanner=scan, prices=history):
    cal,end = session_due(now)
    db.execute("CREATE TABLE IF NOT EXISTS paper(day TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
    row = db.execute("SELECT day,snapshot FROM paper ORDER BY day DESC LIMIT 1").fetchone()
    state = json.loads(row[1]) if row else initial()
    if row and pd.Timestamp(row[0]) >= end:
        return state
    first = cal.next_session(pd.Timestamp(row[0])) if row else end
    for day in cal.sessions_in_range(first,end):
        bars = {}
        for sym in set(state["positions"]) | {p["symbol"] for p in state["pending"]}:
            bar = prices(sym,day).loc[day]
            if bar["Stock Splits"] or not bar.Volume > 0:
                raise ValueError(f"{sym} needs split or missing price review on {day}")
            bars[sym] = [float(bar[k]) for k in ("Open","High","Low","Close")]
        orders,status = [],{}
        next_open = cal.session_open(cal.next_session(day))
        if day==end and now<next_open:
            orders,status = scanner(cal.sessions_in_range(cal.session_offset(day,-180),day))
            if not status or sum(x in VALID for x in status.values()) < .9 * len(status):
                raise ValueError("Less than 90% usable public history")
        state = advance(state,str(day.date()),bars,orders)
        state["scan"] = status
        state["checked_at"] = now.isoformat()
        if datetime.now(UTC) >= next_open:
            state["pending"] = []
        with db:
            db.execute("INSERT INTO paper VALUES(?,?)",
                       (state["date"],json.dumps(state,allow_nan=False)))
    return state


def main():
    if os.getenv("DRY_RUN")!="true" or os.getenv("TRADING_ENV")!="dry_run" or any(
        os.getenv(k,"false")!="false" for k in ("ENABLE_REAL_MCP","ENABLE_REAL_MCP_ORDERS","AUTO_APPROVE")
    ):
        raise RuntimeError("Requires explicit dry-run settings")
    if (LOG.parent/"STOP").exists() or (LOG/"STOP").exists():
        return
    LOG.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(LOG/"paper.sqlite3")) as db:
        writer = None
        if os.getenv("DRY_AUDIT_DSN"):
            from robinhood_agentic.log_backend import DryAuditWriter
            writer = DryAuditWriter(os.environ["DRY_AUDIT_DSN"])
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='paper'").fetchone():
                sync(db, writer)
        state = daily(db,datetime.now(UTC))
        if writer:
            sync(db, writer)
    (LOG/"latest.json").write_text(json.dumps(state,indent=2))
    if not writer:
        print({k:v for k,v in state.items() if k!="scan"})


if __name__=="__main__":
    main()
