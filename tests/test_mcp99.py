from decimal import Decimal as D
from unittest.mock import Mock

import pandas as pd
import pytest

from research.penny import mcp99 as m

ACCOUNT = dict(account_number="fake", unsettled_funds="0")
PLAN = ("ABC", "buy", 2, D("1.50"), D(".05"), "entry")
DAY = pd.Timestamp("2026-12-21")
NOW = pd.Timestamp("2026-12-21T16:00Z")
TICKETS = {("2026-12-21", "ABC", "buy"): dict(at=NOW.isoformat(), qty=2,
                                               limit="1.50", risk=".05")}
BUY = dict(symbol="ABC", quantity="2", cumulative_quantity="1", type="limit",
           side="buy", created_at="2026-12-21T16:01Z", last_transaction_at="2026-12-21T16:02Z",
           price="1.50", average_price="1.49")
POS = dict(symbol="ABC", quantity="1", average_buy_price="1.49")


def response():
    return dict(symbol="ABC", quantity="2", type="limit", side="buy", limit_price="1.50",
                order_checks={}, quote_data={"symbol":"ABC"}, customer_approval_required=True)


def broker(result):
    setting = dict(account_number="fake", human_must_approve_trades=True)
    return Mock(side_effect=lambda name, **kw: {"setting": setting}
                if name == "get_trade_approval_setting" else result)


@pytest.mark.parametrize("setting", [None, {}, dict(account_number="other", human_must_approve_trades=True),
                                     dict(account_number="fake", human_must_approve_trades=False),
                                     dict(account_number="fake", human_must_approve_trades="true")])
def test_account_gate(setting):
    call = Mock(return_value={"setting": setting})
    with pytest.raises(m.Blocked):
        m.review(call, ACCOUNT, PLAN)
    call.assert_called_once_with("get_trade_approval_setting", account_number="fake")


def test_simulation_only():
    call = broker(response())
    assert m.review(call, ACCOUNT, PLAN) == "BUY 2 ABC LIMIT 1.50 DAY"
    assert call.call_count == 2 and call.call_args.args == ("review_equity_order",)
    assert all(k.startswith("get_") or k == "review_equity_order" for k in m.TOOLS)


@pytest.mark.parametrize("change", [dict(customer_approval_required=False),
                                    dict(customer_approval_required=None),
                                    dict(order_checks={"alert":1}), dict(quantity=1),
                                    dict(limit_price="1.51"), dict(side="sell")])
def test_blocked_review(change):
    with pytest.raises(m.Blocked):
        m.review(broker(response() | change), ACCOUNT, PLAN)


def test_partial_buy_and_sell():
    assert m.matched_entry(POS,[BUY],TICKETS) == (DAY,D("1.49"),D(".05"))
    sell = BUY | dict(side="sell", last_transaction_at="2026-12-22T15:00Z")
    assert m.matched_entry(POS,[BUY | dict(cumulative_quantity="2"),sell],TICKETS)[0] == DAY


@pytest.mark.parametrize("tickets,pos", [({},POS),(TICKETS,POS | dict(quantity="2")),
                                           (TICKETS,POS | dict(average_buy_price="1"))])
def test_manual_drift(tickets,pos):
    with pytest.raises(m.Blocked):
        m.matched_entry(pos,[BUY],tickets)


@pytest.mark.parametrize("bid,reason", [("1.45","stop"),("1.60","target"),("1.50",None)])
def test_barriers(bid,reason):
    assert m.exit_reason(DAY,D("1.50"),D(".05"),D(bid),NOW) == reason


def test_fifth_session_early_close():
    opened = pd.Timestamp("2026-12-18")
    def check(at):
        return m.exit_reason(opened,D("1.50"),D(".05"),D("1.50"),pd.Timestamp(at))
    assert check("2026-12-24T17:44Z") is None
    assert check("2026-12-24T17:45Z") == "time"


def test_incomplete_page():
    with pytest.raises(m.Blocked):
        m.rows({"positions":[],"next_cursor":"x"}, "positions")


@pytest.mark.parametrize("index",[2,3,4])
def test_pending_blocks(monkeypatch,index):
    result = [{},D(99),0,0,0]
    result[index] = 1
    monkeypatch.setattr(m,"reconcile",lambda *_:result)
    call = Mock()
    assert not m.propose(call,ACCOUNT,{"positions":{}},{},NOW)
    call.assert_not_called()


def test_real_qty_for_exit(monkeypatch):
    monkeypatch.setattr(m,"reconcile",lambda *_:({"ABC":POS},D(99),0,0,0))
    monkeypatch.setattr(m,"quote",lambda *_:(D("1.40"),D("1.41")))
    plans = m.propose(Mock(return_value={"orders":[BUY]}),ACCOUNT,{"positions":{}},
                      TICKETS,NOW+pd.Timedelta(hours=1))
    assert plans == [("ABC","sell",1,D("1.40"),D(".05"),"stop")]


@pytest.mark.parametrize("answer,count", [("APPROVE",0),("",0),
                                        ("APPROVE BUY 2 ABC LIMIT 1.50 DAY",1)])
def test_manual_gate_and_replay(monkeypatch,tmp_path,answer,count):
    from datetime import datetime
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return NOW.to_pydatetime()
    monkeypatch.setattr(m,"datetime",Clock)
    monkeypatch.setattr(m,"BOOK",tmp_path)
    monkeypatch.setattr(m,"connect",lambda:(broker(response()),ACCOUNT))
    monkeypatch.setattr(m,"propose",lambda *_:[PLAN])
    monkeypatch.setattr(m.sys,"stdin",Mock(isatty=lambda:True))
    prompt = Mock(return_value=answer)
    monkeypatch.setattr("builtins.input",prompt)
    old = m.os.umask(0o077)
    try:
        m.main()
        m.main()
    finally:
        m.os.umask(old)
    with m.closing(m.sqlite3.connect(tmp_path/"manual.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == count
    assert prompt.call_count == 2-count
