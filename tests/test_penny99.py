import sqlite3
from datetime import datetime, UTC
from unittest.mock import Mock

import pytest
from robinhood_agentic.penny99 import initial, size, advance
from research.penny.paper99 import daily, main


def signal(name="ABC"):
    return dict(symbol=name,risk=.10,nominal=2.,score=80,allowed=True,dollars=2e6)


def test_whole_shares_with_costs():
    assert size(99,99,2,.10,2e6)==2
    assert size(99,99,2,.24,2e6)==0
    assert size(99,1,2,.10,2e6)==0
    assert size(99,99,4.99,.10,2e6)==0


def test_entry_gap_cancels_and_cap_applies():
    plan=advance(initial(),"1",{},[signal(),signal("B"),signal("C"),signal("D")])
    assert len(plan["pending"])==3
    s=advance(plan,"2",{k:(3,3,3,3) for k in ["ABC","B","C"]},[])
    assert not s["fills"] and s["cash"]==99


def test_gap_loss_and_duplicate_guard():
    plan=advance(initial(),"1",{},[signal()])
    s=advance(plan,"2",{"ABC":(2,2,2,2)},[])
    assert s["cash"]==pytest.approx(94.98)
    t=advance(s,"3",{"ABC":(1,2,1,2)},[])
    assert t["fills"][0]["reason"]=="gap_stop"
    assert t["equity"]==pytest.approx(96.97)
    with pytest.raises(ValueError):
        advance(t,"3",{},[])


def test_dry_only(monkeypatch):
    monkeypatch.setenv("DRY_RUN","false")
    with pytest.raises(RuntimeError):
        main()


def test_no_duplicate_day():
    db=sqlite3.connect(":memory:")
    fake=Mock(return_value=([],{"ABC":"checked"}))
    now=datetime(2026,12,22,23,tzinfo=UTC)
    assert daily(db,now,fake)==daily(db,now,fake)
    assert fake.call_count==1
    db.close()


def test_retry_report_once():
    from research.penny.paper99 import sync
    db = sqlite3.connect(":memory:")
    statuses = {str(i):"checked" for i in range(9)}
    statuses["BAD"] = "ValueError"
    daily(db, datetime(2026,12,22,23,tzinfo=UTC), lambda _: ([], statuses))
    writer = Mock()
    writer.append.side_effect = [TimeoutError, None]
    with pytest.raises(TimeoutError):
        sync(db, writer)
    sync(db, writer)
    sync(db, writer)
    assert writer.append.call_count == 2
    assert writer.append.call_args_list[0] == writer.append.call_args_list[1]
    event = writer.append.call_args.args[1]
    assert event["run_id"] == "penny99:v1:2026-12-22"
    assert event["equity"] == 99 and event["environment"] == "dry_run"
    assert event["skipped"] == 1 and event["scanned"] == 10
    db.close()


def test_incomplete_scan_retries():
    db = sqlite3.connect(":memory:")
    with pytest.raises(ValueError, match="90%"):
        daily(db, datetime(2026,12,22,23,tzinfo=UTC),
              lambda _: ([], {"A":"checked", "B":"Timeout"}))
    assert not db.execute("select * from paper").fetchall()
    db.close()
