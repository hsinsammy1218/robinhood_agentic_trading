"""Risk-rule enforcement: one focused case per major hard rule, plus a golden path."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from robinhood_agentic.models import (
    Action,
    PortfolioSnapshot,
    Position,
    TradeIntent,
)
from robinhood_agentic.risk import validate_trade
from robinhood_agentic.signals import parse_alert_row, to_trade_intent


def _codes(result):
    return {v.code for v in result.violations}


def test_reject_confidence_below_threshold(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq_low_confidence"])
    intent = to_trade_intent(alert)
    result = validate_trade(intent, alert, portfolio, settings=settings, now_utc=now_utc)
    assert not result.ok
    assert "confidence_below_threshold" in _codes(result)


def test_reject_non_whitelist_symbol(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = TradeIntent(action=Action.OPEN_LONG, symbol="SPY")
    result = validate_trade(intent, alert, portfolio, settings=settings, now_utc=now_utc)
    assert not result.ok
    assert "symbol_not_allowed" in _codes(result)


def test_reject_market_order(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio, settings=settings, now_utc=now_utc, order_type="market"
    )
    assert not result.ok
    assert "non_limit_order" in _codes(result)


def test_reject_daily_loss_breach(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio, settings=settings, now_utc=now_utc,
        daily_pnl_pct=Decimal("-0.021"),
    )
    assert not result.ok
    assert "daily_loss_limit_breached" in _codes(result)


def test_reject_weekly_loss_breach(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio, settings=settings, now_utc=now_utc,
        weekly_pnl_pct=Decimal("-0.051"),
    )
    assert not result.ok
    assert "weekly_loss_limit_breached" in _codes(result)


def test_reject_cash_below_minimum(journal_rows, settings, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    low_cash = PortfolioSnapshot(
        total_value=Decimal("10000"), cash=Decimal("2500"), buying_power=Decimal("2500")
    )
    # 13 shares * $72 = $936: under the 10% cap but drops cash to $1,564 (< 20% reserve).
    result = validate_trade(
        intent, alert, low_cash, settings=settings, now_utc=now_utc,
        quantity=13, limit_price=Decimal("72"),
    )
    assert not result.ok
    assert "cash_below_minimum" in _codes(result)


def test_reject_allocation_over_max(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    # 20 shares * $72 = $1,440 = 14.4% of a $10k account (> 10% cap).
    result = validate_trade(
        intent, alert, portfolio, settings=settings, now_utc=now_utc,
        quantity=20, limit_price=Decimal("72"),
    )
    assert not result.ok
    assert "allocation_exceeds_max" in _codes(result)


def test_reject_second_new_position_same_day(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio, settings=settings, now_utc=now_utc, trades_opened_today=1
    )
    assert not result.ok
    assert "daily_trade_limit_reached" in _codes(result)


def test_reject_stale_alert(journal_rows, settings, portfolio):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    next_day = datetime(2026, 7, 1, 20, 0, 0, tzinfo=timezone.utc)
    result = validate_trade(intent, alert, portfolio, settings=settings, now_utc=next_day)
    assert not result.ok
    assert "stale_alert" in _codes(result)


def test_stale_sell_exit_allowed(journal_rows, settings, portfolio):
    alert = parse_alert_row(journal_rows["sell_tqqq"])
    intent = to_trade_intent(alert)
    next_day = datetime(2026, 7, 1, 20, 0, 0, tzinfo=timezone.utc)
    result = validate_trade(
        intent, alert, portfolio, settings=settings, now_utc=next_day,
        positions=[Position("TQQQ", Decimal("10"))],
    )
    assert result.ok, [v.code for v in result.violations]


def test_stale_flip_buy_exempt(journal_rows, settings, portfolio):
    alert = parse_alert_row(journal_rows["flip_to_sqqq"])
    intent = TradeIntent(action=Action.OPEN_LONG, symbol="SQQQ")
    next_day = datetime(2026, 7, 1, 20, 0, 0, tzinfo=timezone.utc)
    result = validate_trade(
        intent,
        alert,
        portfolio,
        settings=settings,
        now_utc=next_day,
        stale_exempt=True,
        quantity=10,
        limit_price=Decimal("20.20"),
    )
    assert result.ok, [v.code for v in result.violations]
    assert "stale_alert" not in _codes(result)


def test_golden_path_passes(journal_rows, settings, portfolio, now_utc):
    alert = parse_alert_row(journal_rows["buy_tqqq"])
    intent = to_trade_intent(alert)
    result = validate_trade(
        intent, alert, portfolio, settings=settings, now_utc=now_utc,
        positions=[], trades_opened_today=0,
        daily_pnl_pct=Decimal("0"), weekly_pnl_pct=Decimal("0"),
        quantity=10, limit_price=Decimal("72"),
    )
    assert result.ok, [v.code for v in result.violations]
    assert result.rejection_reason is None
