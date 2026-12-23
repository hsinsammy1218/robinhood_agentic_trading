"""Opt-in penny worker. Shares no order client or state with the ETF runner."""
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal as D
import base64
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import uuid

import pandas as pd

from robinhood_agentic.broker.mcp_transport import HttpMcpTransport
from robinhood_agentic.local_ops import OFFICIAL_MCP_URL
from robinhood_agentic.penny99 import size
from .renew99 import authorization, expiry
from .mcp99 import CAL, Blocked, TOOLS, exit_reason, number, quote, reconcile, require, rows, session

SERVICE = "srv-dcg6aflg1s2s73degglg"
ROOT = Path("/var/data/penny99-live")
PAPER = Path("/var/data/dry_run/logs/penny99")
WATCH = set(Path(__file__).with_name("account99").joinpath("watchlist.txt").read_text().split())


def clock():
    return datetime.now(UTC)


def armed():
    env = os.environ
    commit = env.get("RENDER_GIT_COMMIT", "")
    require(env.get("RENDER_SERVICE_ID") == SERVICE and len(commit) == 40 and
            env.get("PENNY99_ARM_COMMIT") == commit and
            env.get("PENNY99_MODE") == "automatic-live" and
            env.get("TRADING_ENV") == "live" and env.get("DRY_RUN") == "false",
            "Execution disabled")
    require(not any((p/"STOP").exists() for p in (ROOT, PAPER, PAPER.parent)), "Paused")


def connect(preflight=False):
    if not preflight:
        armed()
    account_id = os.environ["PENNY99_ACCOUNT"]
    auth = authorization()
    require(auth.startswith("Bearer ") and account_id, "Missing credentials")
    transport = HttpMcpTransport(OFFICIAL_MCP_URL, headers={"Authorization": auth})

    def read(tool, **args):
        require(tool in TOOLS, "Unexpected tool")
        return transport.call_tool(tool, args)

    accounts = rows(read("get_accounts"), "accounts")
    account, = [a for a in accounts if a.get("agentic_allowed") is True]
    require(account["account_number"] == account_id and not account.get("deactivated"),
            "Wrong account")

    if preflight:
        return read, account, None

    def submit(order):
        # Separate from the always-disabled dry-run transport entrypoint.
        import asyncio
        from mcp import ClientSession
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        async def send():
            async with (
                create_mcp_http_client(headers={"Authorization": auth}) as client,
                streamable_http_client(OFFICIAL_MCP_URL, http_client=client) as (r, w),
                ClientSession(r, w) as broker,
            ):
                await broker.initialize()
                armed()
                require(order["account_number"] == account_id, "Wrong account")
                session(clock())
                result = await broker.call_tool("place_equity_order", order)
                require(not result.is_error, "Unknown broker response")

        asyncio.run(send())

    return read, account, submit


def ledger(db, account):
    db.execute("""CREATE TABLE IF NOT EXISTS intents(
      account TEXT, day TEXT, symbol TEXT, side TEXT, ref TEXT UNIQUE,
      qty INTEGER, price TEXT, risk TEXT, reason TEXT, filled INTEGER, basis TEXT,
      PRIMARY KEY(account,day,symbol,side))""")
    return sha256(account["account_number"].encode()).hexdigest()


def recover(db, key, call, account, positions):
    # Never replay a request, including a crash between the commit and the network.
    pending = db.execute("SELECT ref,symbol,side,qty,price FROM intents "
                         "WHERE account=? AND filled IS NULL", (key,)).fetchall()
    if pending:
        closed = rows(call("get_equity_orders", account_number=account["account_number"],
                           state_group="closed", limit=100), "orders")
        for ref, sym, side, qty, price in pending:
            matches = [o for o in closed if o.get("ref_id") == ref]
            require(len(matches) == 1, "Unresolved submission")
            order = matches[0]
            filled = number(order["cumulative_quantity"])
            require(order["symbol"] == sym and order["side"] == side and
                    order["type"] == "limit" and number(order["price"]) == number(price)
                    and number(order["quantity"]) == qty and 0 <= filled <= qty and
                    filled == int(filled), "Broker mismatch")
            basis = number(order["average_price"]) if filled else D(0)
            require(not filled or basis > 0, "Missing basis")
            with db:
                db.execute("UPDATE intents SET filled=?,basis=? WHERE ref=? AND filled IS NULL",
                           (int(filled), str(basis), ref))
    held = {}
    seen = set()
    for day, sym, side, qty, basis, risk in db.execute(
            "SELECT day,symbol,side,filled,basis,risk FROM intents WHERE account=? ORDER BY rowid",
            (key,)):
        seen.add((day, sym, side))
        if not qty:
            continue
        if side == "buy":
            require(sym not in held, "Duplicate entry")
            held[sym] = [qty, number(basis), number(risk), pd.Timestamp(day)]
        else:
            require(sym in held and qty <= held[sym][0], "Unmatched exit")
            held[sym][0] -= qty
            if not held[sym][0]:
                del held[sym]
    require(held.keys() == positions.keys(), "Unmanaged positions")
    for sym, (qty, price, _, _) in held.items():
        p = positions[sym]
        require(number(p["quantity"]) == qty and
                abs(number(p["average_buy_price"])-price) <= D(".0001"), "Position drift")
    return held, seen


def snapshot():
    with closing(sqlite3.connect((PAPER/"paper.sqlite3").as_uri()+"?mode=ro", uri=True)) as db:
        row = db.execute("SELECT snapshot FROM paper ORDER BY day DESC LIMIT 1").fetchone()
    return json.loads(row[0]) if row else None


def budget():
    cap = number(os.getenv("PENNY99_CASH_CAP", "99"))
    require(cap > 0 and cap == cap.quantize(D(".01")), "Invalid cash cap")
    return cap


def check_lifetime(day):
    # Metadata only. The broker authenticates the credential on every call.
    try:
        raw = authorization().split(".")[1]
        expiry = datetime.fromtimestamp(json.loads(base64.urlsafe_b64decode(raw+"==="))["exp"], UTC)
    except Exception:
        raise Blocked("Credential expiry unavailable") from None
    require(expiry > CAL.session_close(CAL.session_offset(day, 4))+pd.Timedelta(hours=1),
            "Credential expires before planned exit")


def decide(read, held, seen, cash, now):
    day = session(now)
    date = str(day.date())
    cost = D(0)
    marked = D(0)
    for sym, (qty, basis, risk, opened) in held.items():
        cost += basis*qty
        bid, _ = quote(read, sym)
        marked += bid*qty
        reason = exit_reason(opened, basis, risk, bid, now)
        if reason:
            require((date, sym, "sell") not in seen, "Prior exit needs inspection")
            return sym, "sell", qty, bid, risk, reason
    cap = budget()
    available = min(cash, cap-cost)
    equity = min(cap, cash+marked)
    if (len(held) >= 3 or available <= 0 or
            now >= CAL.session_open(day)+pd.Timedelta(minutes=15)):
        return
    state = snapshot()
    if not state or CAL.next_session(pd.Timestamp(state["date"])) != day:
        return
    require(CAL.session_close(pd.Timestamp(state["date"])) <= pd.Timestamp(state["checked_at"])
            < CAL.session_open(day), "Invalid scan time")
    require(state["environment"] == "dry_run", "Unexpected scanner source")
    for row in state["pending"]:
        sym = row["symbol"]
        if (sym not in WATCH or sym in held or state["scan"].get(sym) != "checked"
                or any((date, sym, side) in seen for side in ("buy", "sell"))):
            continue
        bid, ask = quote(read, sym)
        if ask-bid > ask*D(".01"):
            continue
        if sym in state["positions"] or not 80 <= row["score"] <= 100:
            continue
        risk = number(row["risk"])
        qty = size(float(equity), float(available), float(ask), float(risk), row["dollars"])
        if qty and qty*ask*D("1.005") <= min(available, equity*D(".05")):
            return sym, "buy", qty, ask, risk, "entry"


def cycle(db, read, account, submit):
    armed()
    key = ledger(db, account)
    positions, cash, working, approvals, advanced = reconcile(read, account)
    require(not (working or approvals or advanced), "Outstanding orders")
    held, seen = recover(db, key, read, account, positions)
    start = clock()
    day = session(start)
    plan = decide(read, held, seen, cash, start)
    if not plan:
        return
    sym, side, qty, price, risk, reason = plan
    if side == "buy":
        check_lifetime(day)
    account_id = account["account_number"]
    setting = read("get_trade_approval_setting", account_number=account_id)["setting"]
    require(setting["account_number"] == account_id and
            setting["human_must_approve_trades"] is False, "Manual approvals active")
    order = dict(account_number=account_id, symbol=sym, side=side, quantity=str(qty),
                 type="limit", limit_price=str(price), time_in_force="gfd",
                 market_hours="regular_hours")
    result = read("review_equity_order", **order)
    require(result.get("customer_approval_required") is False and
            result.get("order_checks") in ({}, []) and
            not any(result.get(k) for k in ("error","alerts","warnings")) and
            all(result[k] == order[k] for k in ("side","symbol","type")) and
            number(result["quantity"]) == qty and number(result["limit_price"]) == price and
            result["quote_data"]["symbol"] == sym, "Review rejected")
    latest = reconcile(read, account)
    require(latest == (positions, cash, 0, 0, 0), "Account changed")
    bid, ask = quote(read, sym)
    require((ask if side == "buy" else bid) == price and
            (side != "buy" or ask-bid <= ask*D(".01")), "Quote changed")
    now = clock()
    require(session(now) == day and 0 <= (now-start).total_seconds() < 45 and
            (side != "buy" or now < CAL.session_open(day)+pd.Timedelta(minutes=15)),
            "Expired decision")
    ref = str(uuid.uuid4())
    with db:
        db.execute("INSERT INTO intents VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL)",
                   (key,str(day.date()),sym,side,ref,qty,str(price),str(risk),reason))
    armed()
    submit(dict(order, ref_id=ref))
    print("[penny99] request sent, awaiting broker reconciliation", flush=True)


def preflight():
    require(os.getenv("RENDER_SERVICE_ID") == SERVICE and
            os.getenv("DRY_RUN") == "true" and os.getenv("TRADING_ENV") == "dry_run",
            "Invalid preflight environment")
    read, account, _ = connect(preflight=True)
    positions, cash, working, pending, advanced = reconcile(read, account)
    require(not (positions or working or pending or advanced), "Account not flat")
    require(cash >= budget() > 0, "Check available dedicated cash")
    setting = read("get_trade_approval_setting", account_number=account["account_number"])["setting"]
    require(setting["account_number"] == account["account_number"] and
            setting["human_must_approve_trades"] is False, "Check trade approvals")
    require(snapshot() is not None, "Missing paper scanner ledger")
    print("[penny99] account and cash checks passed, no orders enabled", flush=True)
    today = pd.Timestamp(clock().astimezone(CAL.tz).date())
    first = CAL.date_to_session(today, direction="next")
    if clock() >= CAL.session_open(first)+pd.Timedelta(minutes=15):
        first = CAL.next_session(first)
    print(f"[penny99] access expires {datetime.fromtimestamp(expiry(authorization()), UTC):%Y-%m-%d %H:%M UTC}, required through {CAL.session_close(CAL.session_offset(first, 4))+pd.Timedelta(hours=1):%Y-%m-%d %H:%M UTC}", flush=True)
    check_lifetime(first)
    print("[penny99] read-only preflight passed, no orders enabled")


def main():
    if os.getenv("PENNY99_MODE") == "preflight":
        return preflight()
    armed()
    try:
        session(clock())
    except Blocked:
        return
    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(ROOT/"orders.sqlite3")) as db:
            cycle(db, *connect())


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit("[penny99] automatic cycle blocked: " +
                         (str(error) if isinstance(error, Blocked) else type(error).__name__)) from None
