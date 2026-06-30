"""Signal interpretation (BUY/SELL/FLIP/CASH) plus same-day-ET stale rejection."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from robinhood_agentic.freshness import is_fresh_alert
from robinhood_agentic.models import Action, Signal
from robinhood_agentic.signals import (
    ParseError,
    is_actionable,
    parse_alert_row,
    to_trade_intent,
)


def test_buy_tqqq_intent(journal_rows):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    assert intent.action == Action.OPEN_LONG
    assert intent.symbol == "TQQQ"
    assert is_actionable(alert)


def test_buy_sqqq_intent(journal_rows):
    alert = parse_alert_row(journal_rows["buy_sqqq"])
    intent = to_trade_intent(alert)
    assert intent.action == Action.OPEN_LONG
    assert intent.symbol == "SQQQ"


def test_sell_intent(journal_rows):
    alert = parse_alert_row(journal_rows["sell_tqqq"])
    intent = to_trade_intent(alert)
    assert intent.action == Action.CLOSE_POSITION
    assert intent.symbol == "TQQQ"


def test_flip_is_two_legged(journal_rows):
    # Journal execution_symbol is the buy leg (bot sets symbol = flip_to); opposite is sold.
    alert = parse_alert_row(journal_rows["flip_to_sqqq"])
    intent = to_trade_intent(alert)
    assert intent.action == Action.FLIP_TO
    assert intent.symbol == "TQQQ"  # sell leg
    assert intent.flip_to_symbol == "SQQQ"  # buy leg


def test_cash_is_no_trade(journal_rows):
    alert = parse_alert_row(journal_rows["cash_holding"])
    intent = to_trade_intent(alert)
    assert intent.action == Action.NO_TRADE
    assert not is_actionable(alert)


def test_malformed_row_raises():
    with pytest.raises(ParseError):
        parse_alert_row({"alert_type": "WAT", "execution_symbol": "TQQQ",
                         "timestamp_utc": "2026-06-30T14:00:00Z"})


def test_missing_alert_type_raises():
    with pytest.raises(ParseError):
        parse_alert_row({"execution_symbol": "TQQQ", "timestamp_utc": "2026-06-30T14:00:00Z"})


def test_disallowed_symbol_raises():
    with pytest.raises(ParseError):
        parse_alert_row(
            {"alert_type": "BUY", "execution_symbol": "SPY",
             "timestamp_utc": "2026-06-30T14:00:00Z"}
        )


def test_fresh_alert_same_eastern_day(journal_rows, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    assert is_fresh_alert(alert.timestamp_utc, now_utc)


def test_stale_alert_prior_day(journal_rows):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    next_day = datetime(2026, 7, 1, 20, 0, 0, tzinfo=timezone.utc)
    assert not is_fresh_alert(alert.timestamp_utc, next_day)


def test_missing_timestamp_not_fresh(now_utc):
    assert not is_fresh_alert(None, now_utc)


def test_missing_timestamp_row_raises():
    with pytest.raises(ParseError):
        parse_alert_row({"alert_type": "BUY", "execution_symbol": "TQQQ"})
