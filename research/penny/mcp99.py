"""Interactive MCP simulations. Broker submission is exclusively manual."""
from contextlib import closing
from datetime import datetime, UTC
from decimal import Decimal as D
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

import exchange_calendars as xc
import pandas as pd

from robinhood_agentic.broker.mcp_transport import HttpMcpTransport
from robinhood_agentic.local_ops import OFFICIAL_MCP_URL, resolve_mcp_authorization
from .manual99 import BOOK, preview

CAL = xc.get_calendar("XNYS")
TOOLS = frozenset(("get_accounts", "get_portfolio", "get_equity_positions",
                   "get_equity_orders", "get_trade_approvals", "get_advanced_orders",
                   "get_trade_approval_setting",
                   "get_equity_quotes", "review_equity_order"))


class Blocked(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def number(value):
    d = D(str(value))
    require(d.is_finite(), "Invalid broker number")
    return d


def rows(data, key):
    require(isinstance(data.get(key), list) and not any(
        data.get(k) for k in ("next", "cursor", "next_cursor", "has_more", "error")),
        "Missing or incomplete broker data")
    return data[key]


def connect():
    auth = resolve_mcp_authorization(env=os.environ)
    require(auth, "MCP login required")
    transport = HttpMcpTransport(OFFICIAL_MCP_URL, headers={"Authorization": auth})

    def call(tool, **args):
        require(tool in TOOLS, "Forbidden operation")
        return transport.call_tool(tool, args)

    accounts = rows(call("get_accounts"), "accounts")
    eligible = [a for a in accounts if a.get("agentic_allowed") is True]
    require(len(eligible) == 1, "Expected one eligible account")
    return call, eligible[0]


def reconcile(call, account):
    args = dict(account_number=account["account_number"])
    portfolio = call("get_portfolio", **args)
    positions = {}
    for p in rows(call("get_equity_positions", **args), "positions"):
        qty = number(p["quantity"])
        if qty:
            require(p["symbol"] not in positions, "Duplicate positions")
            positions[p["symbol"]] = p
    working = rows(call("get_equity_orders", state_group="open", **args), "orders")
    pending = rows(call("get_trade_approvals", **args), "approvals")
    advanced = rows(call("get_advanced_orders", **args), "advanced_orders")
    active = [a for a in advanced if a.get("state") not in
              {"done", "filled", "completed", "cancelled", "canceled", "rejected", "failed", "closed"}]
    cash = min(number(portfolio["cash"]) - abs(number(account["unsettled_funds"])),
               number(portfolio["buying_power"]["unleveraged_buying_power"]))
    return positions, cash, len(working), len(pending), len(active)


def session(now):
    day = pd.Timestamp(now.astimezone(CAL.tz).date())
    require(CAL.is_session(day) and CAL.session_open(day) <= now < CAL.session_close(day),
            "Outside regular session")
    return day


def quote(call, symbol):
    item, = rows(call("get_equity_quotes", symbols=[symbol]), "results")
    q = item["quote"]
    require(q["symbol"] == symbol and q["state"] == "active", "Unavailable symbol")
    for side in ("bid", "ask"):
        age = datetime.now(UTC) - pd.Timestamp(q[f"venue_{side}_time"])
        require(0 <= age.total_seconds() <= 60, "Stale market data")
    bid, ask = number(q["bid_price"]), number(q["ask_price"])
    require(0 < bid <= ask, "Invalid spread")
    return bid, ask


def exit_reason(opened, price, risk, bid, now):
    day = session(now)
    require(0 < risk < price and opened <= day and CAL.is_session(opened), "Invalid basis")
    if bid <= price - risk:
        return "stop"
    if bid >= price + 2*risk:
        return "target"
    last = CAL.session_offset(opened, 4)
    if day > last or (day == last and now >= CAL.session_close(day)-pd.Timedelta(minutes=15)):
        return "time"
    return None


def matched_entry(position, orders, tickets):
    # No inference from simulated fills. Require an acknowledged ticket, a
    # matching broker execution and the exact remaining whole-share position.
    sym = position["symbol"]
    qty = number(position["quantity"])
    require(qty > 0 and qty == int(qty), "Unsupported position")
    history = sorted((o for o in orders if o["symbol"] == sym and
                      number(o["cumulative_quantity"]) > 0),
                     key=lambda o: pd.Timestamp(o["last_transaction_at"]), reverse=True)
    remaining = qty
    for order in history:
        filled = number(order["cumulative_quantity"])
        if order["side"] == "sell":
            remaining += filled
            continue
        require(order["side"] == "buy" and filled == remaining and
                order["type"] == "limit", "Mixed or unmatched holdings")
        created = pd.Timestamp(order["created_at"])
        day = session(created)
        plan = tickets.get((str(day.date()), sym, "buy"))
        require(plan and pd.Timestamp(plan["at"]) <= created and
                number(order["quantity"]) == plan["qty"] and
                number(order["price"]) == number(plan["limit"]) and
                filled <= plan["qty"], "No matching manual entry")
        price = number(order["average_price"])
        require(abs(number(position["average_buy_price"])-price) <= D(".0001"),
                "Broker basis changed")
        return day, price, number(plan["risk"])
    raise ValueError("Unmatched position")


def propose(call, account, state, tickets, now):
    positions, cash, working, pending, advanced = reconcile(call, account)
    print(f"Broker positions={len(positions)} working={working} approvals={pending} advanced={advanced}")
    print("Local paper positions", sorted(state["positions"]), "Broker positions", sorted(positions))
    for symbol in positions.keys() | state["positions"].keys():
        actual = number(positions.get(symbol, {}).get("quantity", 0))
        simulated = state["positions"].get(symbol, {}).get("qty", 0)
        if actual != simulated:
            print(symbol, "broker shares", actual, "paper shares", simulated)
    if working or pending or advanced:
        print("Blocked until open orders and approvals are resolved in Robinhood.")
        return []
    try:
        day = session(now)
    except Blocked:
        print("Outside regular hours. No proposals.")
        return []
    proposals = []
    cost = D(0)
    unmatched = False
    if positions:
        orders = rows(call("get_equity_orders", account_number=account["account_number"],
                           state_group="closed", limit=100), "orders")
    for sym, p in positions.items():
        try:
            opened, price, risk = matched_entry(p, orders, tickets)
            qty = int(number(p["quantity"]))
            cost += qty * price
            bid, _ = quote(call, sym)
            reason = exit_reason(opened, price, risk, bid, now)
            print(sym, "held", qty, "stop", price-risk, "target", price+2*risk,
                  "session five", CAL.session_offset(opened,4).date(), reason or "hold")
            if reason:
                proposals.append((sym, "sell", qty, bid, risk, reason))
        except (ValueError, KeyError, TypeError, ArithmeticError):
            print(sym, "unmatched or unavailable, manage manually")
            unmatched = True
    if proposals or unmatched or not state["pending"] or len(positions) >= 3:
        return proposals
    if CAL.next_session(pd.Timestamp(state["date"])) != day:
        print("Stale local scan. Entries blocked.")
        return []
    watch = Path(__file__).with_name("account99").joinpath("watchlist.txt").read_text().split()
    for candidate in state["pending"]:
        sym = candidate["symbol"]
        if sym in positions or sym not in watch or (str(day.date()), sym, "buy") in tickets:
            continue
        bid, ask = quote(call, sym)
        preview(state, now, sym, bid, ask, min(cash, D(99)-cost), 3-len(positions))
        return [(sym, "buy", candidate["qty"], ask, number(candidate["risk"]), "entry")]
    return []


def stopped():
    return any((folder/"STOP").exists() for folder in (BOOK, BOOK.parent))


def check_approval(call, account):
    account_id = account["account_number"]
    result = call("get_trade_approval_setting", account_number=account_id)
    setting = result.get("setting")
    require(isinstance(setting, dict) and not result.get("error") and
            setting.get("account_number") == account_id and
            setting.get("human_must_approve_trades") is True,
            "Manual approval is off or could not be verified for this account.")


def review(call, account, proposal):
    check_approval(call, account)
    sym, side, qty, price, risk, reason = proposal
    require(side in ("buy","sell") and type(qty) is int and qty > 0 and price > 0,
            "Invalid proposal")
    result = call("review_equity_order", account_number=account["account_number"],
                  symbol=sym, side=side, type="limit", quantity=str(qty),
                  limit_price=str(price), time_in_force="gfd", market_hours="regular_hours")
    require(result.get("customer_approval_required") is True,
            "Robinhood did not require customer approval. Enable Trade approvals.")
    require(result.get("symbol") == sym and result.get("side") == side and
            result.get("type") == "limit" and number(result["quantity"]) == qty and
            number(result["limit_price"]) == price, "Broker preview differs")
    require(not result.get("error") and result.get("order_checks") in ({}, []) and
            result.get("quote_data", {}).get("symbol") == sym and
            not result.get("alerts") and not result.get("warnings"),
            "Review incomplete or returned checks. Inspect Robinhood manually.")
    return f"{side.upper()} {qty} {sym} LIMIT {price} DAY"


def main():
    os.umask(0o077)
    require(not stopped() and os.getenv("AUTO_APPROVE","false") == "false" and
            os.getenv("ENABLE_REAL_MCP_ORDERS","false") == "false", "Paused or unsafe settings")
    call, account = connect()
    check_approval(call, account)
    print("Robinhood manual approvals verified. Simulation only.")
    key = sha256(account["account_number"].encode()).hexdigest()
    BOOK.mkdir(parents=True, exist_ok=True)
    state = {"positions": {}, "pending": []}
    if (BOOK/"paper.sqlite3").exists():
        with closing(sqlite3.connect((BOOK/"paper.sqlite3").as_uri()+"?mode=ro", uri=True)) as paper:
            row = paper.execute("SELECT snapshot FROM paper ORDER BY day DESC LIMIT 1").fetchone()
            if row:
                state = json.loads(row[0])
    with closing(sqlite3.connect(BOOK/"manual.sqlite3")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS reviews(account,day,symbol,side,data,"
                   "PRIMARY KEY(account,day,symbol,side))")
        tickets = {(d,s,b):json.loads(raw) for d,s,b,raw in db.execute(
            "SELECT day,symbol,side,data FROM reviews WHERE account=?", (key,))}
        now = datetime.now(UTC)
        plans = propose(call, account, state, tickets, now)
        for plan in plans:
            sym, side, qty, price, risk, reason = plan
            day = str(session(now).date())
            if (day,sym,side) in tickets:
                print(sym, "already reviewed today. Check order status manually.")
                continue
            label = review(call, account, plan)
            print("SIMULATION ONLY", label, reason, "principal", price*qty)
            if not sys.stdin.isatty() or input(f"Type APPROVE {label} for manual entry: ") != "APPROVE "+label:
                continue
            current = datetime.now(UTC)
            require(not stopped() and (current-now).total_seconds() < 60 and
                    plan in propose(call,account,state,tickets,current), "Expired or changed")
            require(review(call,account,plan) == label and not stopped() and
                    session(datetime.now(UTC)) == session(now) and
                    (datetime.now(UTC)-now).total_seconds() < 60, "Recheck failed")
            with db:
                db.execute("INSERT INTO reviews VALUES(?,?,?,?,?)", (key,day,sym,side,
                           json.dumps(dict(at=datetime.now(UTC).isoformat(),qty=qty,
                                           limit=str(price),risk=str(risk),reason=reason))))
            print("Recorded locally. Recheck and enter personally in Robinhood:", label)
            break
        print("No order transmitted.")


if __name__ == "__main__":
    try:
        require(sys.argv[1:] in ([], ["--watch"]), "Expected --watch or no arguments")
        while True:
            main()
            if not sys.argv[1:]:
                break
            time.sleep(60)
    except Exception as exc:
        # MCP exceptions may contain private account details.
        raise SystemExit("Stopped. No submission. " + (str(exc) if isinstance(exc, Blocked) else type(exc).__name__)) from None
