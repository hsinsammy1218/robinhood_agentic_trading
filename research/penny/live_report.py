"""Read-only live order reconciliation and isolated Supabase reporting."""
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal as D
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

import pandas as pd
import psycopg
from psycopg.types.json import Jsonb

from robinhood_agentic import log_backend
from .auto99 import ROOT, SERVICE, connect
from .mcp99 import CAL, Blocked, number, require, rows

START = D("99.16")
FIRST = pd.Timestamp("2026-12-23")
CERT = Path(log_backend.__file__).with_name("supabase-ca.crt")


def journal(account):
    key = sha256(account.encode()).hexdigest()
    uri = (ROOT/"orders.sqlite3").as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "select * from intents where account=? order by day,rowid", (key,))]


def observe(intent, broker):
    sym, side, qty = intent["symbol"], intent["side"], intent["qty"]
    data = dict(ref=sha256(intent["ref"].encode()).hexdigest()[:24], symbol=sym,
                side=side, qty=qty, reason=intent["reason"], limit=intent["price"],
                state="unresolved", filled=None, price=None, fees=None, final=False)
    if broker is None:
        return data
    order, final = broker
    require(order["ref_id"] == intent["ref"] and order["symbol"] == sym and
            order["side"] == side and order["type"] == "limit" and
            number(order["quantity"]) == qty and number(order["price"]) == number(intent["price"]),
            "Order mismatch")
    filled = number(order["cumulative_quantity"])
    require(0 <= filled <= qty and filled == int(filled), "Invalid quantity")
    price = number(order["average_price"]) if filled else None
    require(not filled or price > 0, "Invalid execution")
    if intent["filled"] is not None:
        require(final and filled == intent["filled"] and
                (not filled or price == number(intent["basis"])), "Journal mismatch")
    fees = number(order["fees"]) if order.get("fees") is not None else (None if filled else D(0))
    require(fees is None or fees >= 0, "Invalid fees")
    return dict(data, state=order["state"], filled=int(filled), price=price,
                fees=fees, final=final, transaction_at=order.get("last_transaction_at"))


def fetch(read, account, refs):
    matched = {}
    for group in ("open", "closed"):
        args = dict(account_number=account, state_group=group, limit=100)
        for _ in range(20):
            result = read("get_equity_orders", **args)
            require(not result.get("error") and isinstance(result.get("orders"),list),
                    "Invalid broker history")
            for order in result["orders"]:
                ref = order.get("ref_id")
                if ref in refs:
                    require(ref not in matched, "Order changed during sync")
                    matched[ref] = (order, group == "closed")
            cursor = result.get("next_cursor") or result.get("cursor")
            if not cursor or refs <= matched.keys():
                break
            args["cursor"] = cursor
        if refs <= matched.keys():
            break
    return matched


def mark(symbol, day):
    from .scan99 import history
    bar = history(symbol,day).loc[day]
    require(not bar["Stock Splits"] and bar.Volume > 0, "Check corporate action or mark")
    price = number(bar.Close)
    require(price > 0, "Missing close")
    return price


def close_day(prev, fills, day, prices=mark):
    cash = number(prev.get("cash", START))
    lots = {k:dict(v) for k,v in prev.get("positions",{}).items()}
    closed, wins = prev.get("closed",0), prev.get("wins",0)
    for order in fills:
        require(order["final"] and order["fees"] is not None, "Incomplete execution")
        qty = order["filled"]
        if not qty:
            continue
        symbol = order["symbol"]
        amount = number(order["price"])*qty
        fees = number(order["fees"])
        if order["side"] == "buy":
            require(symbol not in lots, "Unexpected overlapping lots")
            cash -= amount+fees
            lots[symbol] = dict(qty=qty, cost=amount+fees, partial_pnl=0)
        else:
            require(order["side"] == "sell" and symbol in lots and qty <= lots[symbol]["qty"],
                    "Unmatched sale")
            lot = lots[symbol]
            cost = number(lot["cost"])*qty/lot["qty"]
            cash += amount-fees
            lot.update(qty=lot["qty"]-qty, cost=number(lot["cost"])-cost,
                       partial_pnl=number(lot["partial_pnl"])+amount-fees-cost)
            if lot["qty"] == 0:
                closed += 1
                wins += int(lot["partial_pnl"] > 0)
                del lots[symbol]
    equity, unrealized = cash, D(0)
    for symbol, lot in lots.items():
        lot["mark"] = prices(symbol, day)
        value = lot["mark"]*lot["qty"]
        equity += value
        unrealized += value-number(lot["cost"])
    peak = max(equity,number(prev.get("peak",START)))
    dd = 100*(equity/peak-1)
    return dict(equity=equity,cash=cash,positions=lots,peak=peak,
                daily_pnl=equity-number(prev.get("equity",START)), total_pnl=equity-START,
                realized=equity-START-unrealized,unrealized=unrealized,
                return_pct=100*(equity/START-1), drawdown_pct=dd,
                max_dd_pct=min(dd,number(prev.get("max_dd_pct",0))),
                closed=closed,wins=wins,win_pct=100*D(wins)/closed if closed else None)


def queue(db, kind, day, data):
    raw = json.dumps(dict(data,environment="live"),sort_keys=True,default=str,allow_nan=False)
    event = f"{kind}:{day}"
    if kind != "close":
        event += ":"+sha256(raw.encode()).hexdigest()
    db.execute("insert or ignore into outbox values(?,?,?,?,0)",(event,kind,day,raw))


def flush(db):
    batch = db.execute("select id,kind,day,raw from outbox where sent=0 order by rowid limit 200").fetchall()
    if not batch:
        return
    with psycopg.connect(os.environ["DRY_AUDIT_DSN"],connect_timeout=8,sslmode="verify-full",
                         sslrootcert=str(CERT),prepare_threshold=None) as pg:
        pg.execute("set local statement_timeout='8s'")
        pg.execute("select set_config('penny.report_key',%s,true)",(os.environ["PENNY99_REPORT_KEY"],))
        for event,kind,day,raw in batch:
            pg.execute("insert into penny_live.events(id,kind,day,payload) values(%s,%s,%s,%s) "
                       "on conflict do nothing",(event,kind,day,Jsonb(json.loads(raw))))
    with db:
        db.executemany("update outbox set sent=1 where id=?",[(r[0],) for r in batch])
    print("[live-report] synced",len(batch),"events through",batch[-1][2],flush=True)


def collect(db, now):
    today = pd.Timestamp(now.astimezone(CAL.tz).date())
    day = CAL.date_to_session(today,direction="previous")
    if now < CAL.session_open(day):
        day = CAL.previous_session(day)
    last = db.execute("select day,raw from outbox where kind='close' order by day desc limit 1").fetchone()
    if last and pd.Timestamp(last[0]) >= day:
        return
    if day < FIRST:
        return
    read, account, _ = connect(preflight=True)
    account_id = account["account_number"]
    intents = journal(account_id)
    cache = {ref:json.loads(raw) for ref, raw in db.execute("select ref,raw from terminal")}
    missing = {i["ref"] for i in intents} - cache.keys()
    matched = fetch(read,account_id,missing) if missing else {}
    by_day = {}
    for i in intents:
        ref = i["ref"]
        data = cache.get(ref)
        if data is None:
            data = observe(i,matched.get(ref))
            with db:
                queue(db,"order",i["day"],data)
                if data["final"] and data["fees"] is not None:
                    db.execute("insert into terminal values(?,?)",(ref,json.dumps(data,default=str)))
        by_day.setdefault(i["day"],[]).append(data)
    positions = rows(read("get_equity_positions",account_number=account_id),"positions")
    actual = {p["symbol"]:number(p["quantity"]) for p in positions if number(p["quantity"])}
    current = str(day.date())
    with db:
        queue(db,"status",current,dict(starting_capital=START, broker_positions=len(actual),
              orders_today=len(by_day.get(current,[])),
              unresolved=sum(not x["final"] for values in by_day.values() for x in values),
              checked_hour_utc=now.strftime("%Y-%m-%d %H:00")))
    prev = json.loads(last[1]) if last else {}
    first = CAL.next_session(pd.Timestamp(last[0])) if last else FIRST
    for date in CAL.sessions_in_range(first,day):
        if now < CAL.session_close(date)+pd.Timedelta(hours=1):
            break
        stamp = str(date.date())
        summary = close_day(prev,by_day.get(stamp,[]),date)
        if date == day:
            require({s:p["qty"] for s,p in summary["positions"].items()} == actual,
                    "Position reconciliation failed")
        with db:
            queue(db,"close",stamp,summary)
        prev = summary


def main():
    require(os.getenv("RENDER_SERVICE_ID")==SERVICE and os.getenv("PENNY99_MODE")=="automatic-live"
            and os.getenv("TRADING_ENV")=="dry_run" and os.getenv("ENABLE_REAL_MCP_ORDERS")=="false",
            "Invalid reporting environment")
    os.umask(0o077)
    ROOT.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(ROOT/"reports.sqlite3")) as db:
        db.executescript("""create table if not exists outbox(id text primary key,kind,day,raw,sent);
                         create table if not exists terminal(ref text primary key,raw);""")
        try:
            collect(db,datetime.now(UTC))
        finally:
            flush(db)


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("[live-report] retry pending "+type(exc).__name__) from None
