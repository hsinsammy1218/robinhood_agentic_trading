"""Event-risk blackout rejection."""

from __future__ import annotations

from decimal import Decimal

from robinhood_agentic.models import Position
from robinhood_agentic.risk import validate_trade
from robinhood_agentic.signals import parse_alert_row, to_trade_intent


def _codes(result):
    return {v.code for v in result.violations}


def test_flat_buy_blocked_by_active_blackout(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio,
        settings=settings, now_utc=now_utc, positions=[], blackout_active=True,
    )
    assert not result.ok
    assert "event_blackout" in _codes(result)


def test_flat_buy_blocked_by_blackout_in_notes(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq_blackout"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio,
        settings=settings, now_utc=now_utc, positions=[], blackout_active=False,
    )
    assert not result.ok
    assert "event_blackout" in _codes(result)


def test_flat_cash_passes_during_blackout(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["cash_holding"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio,
        settings=settings, now_utc=now_utc, positions=[], blackout_active=True,
    )
    assert result.ok


def test_holding_sell_allowed_during_blackout(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["sell_tqqq"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio,
        settings=settings, now_utc=now_utc,
        positions=[Position("TQQQ", Decimal("10"))],
        blackout_active=True,
    )
    assert result.ok


def test_holding_buy_add_rejected_during_blackout(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio,
        settings=settings, now_utc=now_utc,
        positions=[Position("TQQQ", Decimal("10"))],
        blackout_active=True,
    )
    assert not result.ok
    assert "averaging_down" in _codes(result)
