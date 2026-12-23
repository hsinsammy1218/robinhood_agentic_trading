from decimal import Decimal as D
import json
import sqlite3
from unittest.mock import Mock

import pandas as pd
import pytest

from research.penny import live_report as r


def order(side="buy", qty=2, price="2"):
    return dict(symbol="ABC", side=side, price=price, filled=qty, fees=".01", final=True)


def test_net_close_partial_sale_and_drawdown():
    buy = r.close_day({},[order()],r.FIRST,lambda *_:D("2.20"))
    assert buy["equity"]==D("99.55") and buy["realized"]==0
    partial = r.close_day(buy,[order("sell",1,"2.30")],None,lambda *_:D("1.90"))
    assert partial["closed"]==0 and partial["realized"]==D(".285")
    assert partial["drawdown_pct"] < 0 and buy["positions"]["ABC"]["qty"]==2
    final = r.close_day(partial,[order("sell",1,"2.10")],None)
    assert final["equity"]==D("99.53") and final["win_pct"]==100
    assert final["closed"]==1 and final["max_dd_pct"]==partial["drawdown_pct"]
    assert final["total_pnl"]==D(".37") and final["unrealized"]==0


@pytest.mark.parametrize("changed",[{"final":False},{"fees":None},{"side":"sell"}])
def test_incomplete(changed):
    with pytest.raises(r.Blocked):
        r.close_day({},[order()|changed],None)


def test_only_matching_bot_executions():
    intent=dict(symbol="ABC",side="buy",qty=2,price="2",ref="bot",reason="entry",filled=None)
    broker=dict(ref_id="bot",symbol="ABC",side="buy",quantity="2",type="limit",price="2",
                cumulative_quantity="1",average_price="1.98",state="partial",fees="0")
    read=Mock(side_effect=[dict(orders=[broker|dict(ref_id="manual"),broker]),dict(orders=[])])
    result=r.fetch(read,"test",{"bot"})
    assert list(result)==["bot"]
    assert r.observe(intent,result["bot"])["filled"]==1
    assert r.observe(intent,None)["filled"] is None
    with pytest.raises(r.Blocked):
        r.observe(intent,(broker|dict(ref_id="paper"),True))


@pytest.fixture
def db():
    conn=sqlite3.connect(":memory:")
    conn.executescript("create table outbox(id text primary key,kind,day,raw,sent);"
                       "create table terminal(ref text primary key,raw);")
    yield conn
    conn.close()


def test_flat_day_and_replay(monkeypatch,db):
    read=Mock(return_value=dict(positions=[]))
    connect=Mock(return_value=(read,dict(account_number="test"),None))
    monkeypatch.setattr(r,"connect",connect)
    monkeypatch.setattr(r,"journal",lambda _:[])
    for time in ("20:00","20:05","22:02","22:10"):
        r.collect(db,pd.Timestamp(f"2026-12-23T{time}:00Z"))
    assert connect.call_count==3
    assert all(c.kwargs==dict(preflight=True) for c in connect.call_args_list)
    assert {c.args[0] for c in read.call_args_list}=={"get_equity_positions"}
    assert db.execute("select count(*) from outbox where kind='close'").fetchone()==(1,)
    data=json.loads(db.execute("select raw from outbox where kind='close'").fetchone()[0])
    assert data["equity"]=="99.16" and data["win_pct"] is None and data["environment"]=="live"


def test_partial_poll_and_db_outage(db,monkeypatch):
    for qty in (1,1,2,2):
        r.queue(db,"order","2026-12-23",order(qty=qty))
    monkeypatch.setenv("DRY_AUDIT_DSN","fixture")
    monkeypatch.setenv("PENNY99_REPORT_KEY","fixture")
    monkeypatch.setattr(r.psycopg,"connect",Mock(side_effect=TimeoutError))
    with pytest.raises(TimeoutError):
        r.flush(db)
    assert db.execute("select count(*) from outbox where sent=0").fetchone()==(2,)
