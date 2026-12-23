from decimal import Decimal as D
import sqlite3
from unittest.mock import Mock

import pandas as pd
import pytest

from research.penny import auto99 as a

NOW = pd.Timestamp("2026-12-23T14:34:00Z")
ACCOUNT = {"account_number": "test"}
PLAN = ("AAL", "buy", 2, D("2"), D(".05"), "entry")


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("PENNY99_CASH_CAP","99")
    monkeypatch.setenv("PENNY99_AUTHORIZATION", "Bearer test." +
                       a.base64.urlsafe_b64encode(b'{"exp":2100000000}').decode() + ".test")
    monkeypatch.setattr(a, "ROOT", tmp_path)
    monkeypatch.setattr(a, "PAPER", tmp_path/"paper")
    for k,v in dict(RENDER_SERVICE_ID=a.SERVICE, RENDER_GIT_COMMIT="a"*40,
                    PENNY99_ARM_COMMIT="a"*40, PENNY99_MODE="automatic-live",
                    TRADING_ENV="live", DRY_RUN="false").items():
        monkeypatch.setenv(k,v)
    monkeypatch.setattr(a,"clock",lambda: NOW)
    monkeypatch.setattr(a,"quote",lambda *_:(D("1.99"),D("2")))
    monkeypatch.setattr(a,"reconcile",lambda *_:({},D("99"),0,0,0))
    state = dict(environment="dry_run", date="2026-12-22", checked_at="2026-12-22T22:30Z",
                 equity=99, positions={}, scan={"AAL":"checked"},
                 pending=[dict(symbol="AAL",score=80,qty=2,risk=.05,dollars=2e6)])
    monkeypatch.setattr(a,"snapshot",lambda:state)
    def read(tool,**kwargs):
        if tool=="get_trade_approval_setting":
            return {"setting":dict(ACCOUNT,human_must_approve_trades=False)}
        if tool=="get_equity_orders":
            return {"orders":[]}
        assert tool=="review_equity_order"
        return dict(kwargs,order_checks={},customer_approval_required=False,
                    quote_data={"symbol":"AAL"})
    with a.closing(sqlite3.connect(tmp_path/"test.db")) as db:
        yield db,read,ACCOUNT,Mock()


@pytest.mark.parametrize("key",["RENDER_SERVICE_ID","RENDER_GIT_COMMIT","PENNY99_ARM_COMMIT",
                                "PENNY99_MODE","TRADING_ENV","DRY_RUN"])
def test_disarmed(setup, monkeypatch,key):
    monkeypatch.delenv(key)
    with pytest.raises(a.Blocked):
        a.cycle(*setup)
    setup[-1].assert_not_called()


def test_stop(setup):
    (a.ROOT/"STOP").touch()
    with pytest.raises(a.Blocked):
        a.cycle(*setup)
    setup[-1].assert_not_called()


def test_uncertain_network_restart(setup):
    db,read,account,send = setup
    send.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        a.cycle(*setup)
    assert not db.in_transaction
    with a.closing(sqlite3.connect(a.ROOT/"test.db")) as fresh:
        with pytest.raises(a.Blocked, match="Unresolved"):
            a.cycle(fresh,read,account,send)
    assert send.call_count == 1


def test_partial_fill_stop(setup,monkeypatch):
    db,read,account,send = setup
    a.cycle(*setup)
    order = send.call_args.args[0]
    assert order["side"]=="buy" and order["quantity"]=="2"
    fill = dict(order,price="2",cumulative_quantity="1",average_price="2")
    def broker(tool,**kwargs):
        if tool=="get_equity_orders":
            return {"orders":[fill]}
        return read(tool,**kwargs)
    monkeypatch.setattr(a,"reconcile",lambda *_:(
        {"AAL":dict(quantity="1",average_buy_price="2")},D("97"),0,0,0))
    monkeypatch.setattr(a,"quote",lambda *_:(D("1.94"),D("1.95")))
    a.cycle(db,broker,account,send)
    sale = send.call_args.args[0]
    assert sale["side"]=="sell" and sale["quantity"]=="1"
    assert sale["ref_id"] != order["ref_id"]


@pytest.mark.parametrize("bid,offset",[("1.95",0),("1.99",11)])
def test_entry_constraints(setup,monkeypatch,bid,offset):
    monkeypatch.setattr(a,"quote",lambda *_:(D(bid),D("2")))
    assert not a.decide(None,{},set(),D(99),NOW+pd.Timedelta(minutes=offset))


@pytest.mark.parametrize("bid,reason",[("2.10","target"),("1.95","stop"),("2.00","time")])
def test_exit_first(setup,monkeypatch,bid,reason):
    monkeypatch.setattr(a,"quote",lambda *_:(D(bid),D("2.11")))
    held={"AAL":[1,D("2"),D(".05"),pd.Timestamp("2026-12-16")]}
    assert a.decide(None,held,set(),D(0),NOW)[-1]==reason


def test_manual_flag_blocks(setup):
    db,read,account,send=setup
    with pytest.raises(a.Blocked):
        a.cycle(db,lambda *args,**kw:{"setting":dict(ACCOUNT,human_must_approve_trades=True)},
                account,send)
    send.assert_not_called()


def test_preflight_is_read_only(setup,monkeypatch):
    _,read,account,send = setup
    monkeypatch.setenv("PENNY99_MODE","preflight")
    monkeypatch.setenv("DRY_RUN","true")
    monkeypatch.setenv("TRADING_ENV","dry_run")
    connect=Mock(return_value=(read,account,send))
    monkeypatch.setattr(a,"connect",connect)
    a.main()
    connect.assert_called_once_with(preflight=True)
    send.assert_not_called()


def test_account_changes_during_review(setup,monkeypatch):
    monkeypatch.setattr(a,"reconcile",Mock(side_effect=[
        ({},D("99"),0,0,0), ({},D("90"),1,0,0)]))
    with pytest.raises(a.Blocked,match="Account changed"):
        a.cycle(*setup)
    setup[-1].assert_not_called()


def test_account_sizing_is_capped_and_shrinks(setup,monkeypatch):
    monkeypatch.setenv("PENNY99_CASH_CAP","99.25")
    monkeypatch.setattr(a,"quote",lambda *_:(D("1.64"),D("1.645")))
    assert a.decide(None,{},set(),D("500"),NOW)[2] == 3
    assert a.decide(None,{},set(),D("50"),NOW)[2] == 1
    assert not a.decide(None,{},set(),D("15"),NOW)


def test_short_credential_blocks_buy(setup, monkeypatch):
    token = a.base64.urlsafe_b64encode(b'{"exp":1798214995}').decode()
    monkeypatch.setenv("PENNY99_AUTHORIZATION","Bearer test."+token+".test")
    with pytest.raises(a.Blocked,match="expires"):
        a.cycle(*setup)
    setup[-1].assert_not_called()
