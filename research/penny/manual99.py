"""Local next-session review. No brokerage access or order submission."""
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sqlite3
from contextlib import closing

import exchange_calendars as xc
import pandas as pd

from robinhood_agentic.penny99 import size, START, FEE

ROOT = Path(__file__).resolve().parents[2]
BOOK = ROOT / "logs" / "penny99"


def preview(state, now, symbol, bid, ask, available, slots):
    cal = xc.get_calendar("XNYS")
    day = cal.next_session(pd.Timestamp(state["date"]))
    if state["environment"] != "dry_run" or not cal.session_open(day) <= now < cal.session_close(day):
        raise ValueError("Only the next regular session is eligible")
    if not (0 < bid <= ask and Decimal(".50") <= ask < 5 and
            0 < available <= START and 1 <= slots <= 3):
        raise ValueError("Invalid quote, cash or capacity")
    row, = [p for p in state["pending"] if p["symbol"] == symbol]
    qty = row["qty"]
    maximum = size(min(START, state["equity"]), float(available),
                   float(ask), row["risk"], row["dollars"])
    if (type(qty) is not int or not 0 < qty <= maximum or
            not 80 <= row["score"] <= 100 or symbol in state["positions"]):
        raise ValueError("Candidate failed sizing or eligibility")
    debit = qty * ask * (1 + Decimal(str(FEE)))
    if debit > min(available, Decimal("4.95")):
        raise ValueError("Budget exceeded")
    return f"REVIEW ONLY | {state['date']} | BUY {qty} {symbol} | DAY limit ${ask} | " \
           f"principal ${qty * ask} | model risk/share ${row['risk']:.4f}"


def main():
    print("Local paper signals only. No orders or automatic exits.")
    if any((folder / "STOP").exists() for folder in (BOOK, BOOK.parent)):
        raise ValueError("Paused")
    with closing(sqlite3.connect((BOOK/"paper.sqlite3").as_uri()+"?mode=ro", uri=True)) as db:
        row = db.execute("SELECT snapshot FROM paper ORDER BY day DESC LIMIT 1").fetchone()
    if not row:
        raise ValueError("Missing local snapshot")
    state = json.loads(row[0])
    watch = set(Path(__file__).with_name("account99").joinpath("watchlist.txt").read_text().split())
    candidates = [p["symbol"] for p in state["pending"] if p["symbol"] in watch]
    print(state["date"], "Pending candidates", candidates)
    if not candidates:
        return
    symbol = input("Symbol with no existing position or working order: ").strip().upper()
    if symbol not in candidates:
        raise ValueError("Unknown candidate")
    slots = 3 - int(input("Positions plus pending entries already committed (0-2): "))
    cash = Decimal(input("Uncommitted settled cash within the $99 budget: "))
    bid = Decimal(input("Current Robinhood bid: "))
    ask = Decimal(input("Current Robinhood ask: "))
    print(preview(state, datetime.now(UTC), symbol, bid, ask, cash, slots))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, InvalidOperation, KeyError, sqlite3.Error, EOFError) as exc:
        raise SystemExit(f"Review blocked: {exc}") from None
