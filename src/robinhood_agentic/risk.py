"""Hard risk-rule enforcement.

``validate_trade`` runs every applicable rule and returns a :class:`ValidationResult` containing
the per-rule outcomes (:class:`RiskCheck`) and any blocking :class:`Violation`. Exits to cash (SELL) are intentionally lenient: they may proceed even under a loss-limit breach,
event blackout, or a stale alert timestamp, because moving to cash reduces risk. New entries (BUY
and the open leg of a FLIP) are held to the full rule set.

When an ``AuditLogger`` and ``log_context`` are supplied, each rule outcome is written to
``risk_checks.jsonl`` and any rejection is written with its machine-readable reason.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

from .config import Settings
from .models import (
    Action,
    ParsedAlert,
    PortfolioSnapshot,
    Position,
    ReconcileResult,
    ReconcileStatus,
    RiskCheck,
    Signal,
    TradeIntent,
    ValidationResult,
    Violation,
)
from datetime import datetime

from .freshness import is_fresh_alert


def _held_symbol(positions) -> Optional[str]:
    for pos in positions:
        if pos.quantity != 0:
            return pos.symbol.upper()
    return None


def validate_trade(
    intent: TradeIntent,
    alert: Optional[ParsedAlert],
    portfolio: PortfolioSnapshot,
    *,
    settings: Settings,
    now_utc: datetime,
    positions=(),
    reconcile_result: Optional[ReconcileResult] = None,
    blackout_active: bool = False,
    trades_opened_today: int = 0,
    daily_pnl_pct: Decimal = Decimal("0"),
    weekly_pnl_pct: Decimal = Decimal("0"),
    order_type: str = "limit",
    quantity: Optional[int] = None,
    limit_price: Optional[Decimal] = None,
    stale_exempt: bool = False,
    require_executable_stop: bool = False,
    executable_stop: Optional[Decimal] = None,
    logger=None,
    log_context: Optional[dict] = None,
) -> ValidationResult:
    checks: list[RiskCheck] = []
    violations: list[Violation] = []

    def record(name: str, passed: bool, detail: str = "", code: Optional[str] = None) -> None:
        checks.append(RiskCheck(name=name, passed=passed, detail=detail))
        if not passed:
            violations.append(Violation(code=code or name, message=detail))
        if logger is not None and log_context is not None:
            event = dict(log_context)
            event["raw_payload_redacted"] = {
                "check": name,
                "passed": passed,
                "detail": detail,
            }
            logger.log_risk_check(event)

    # CASH / no-trade short-circuits: nothing to validate, nothing to place.
    if intent.action == Action.NO_TRADE:
        record("no_trade", True, "CASH signal; no order to validate.")
        return ValidationResult(ok=True, checks=checks, violations=[])

    # 0. Missing alert.
    if alert is None:
        record("alert_present", False, "No alert supplied.", code="missing_alert")
        result = ValidationResult(ok=False, checks=checks, violations=violations)
        _log_rejection(logger, log_context, result)
        return result
    record("alert_present", True, "Alert present.")

    is_entry = intent.action in (Action.OPEN_LONG, Action.FLIP_TO)
    is_exit = intent.action == Action.CLOSE_POSITION
    held = _held_symbol(positions)
    flat = held is None

    # 1. Instrument whitelist (covers no options / crypto / futures / other ETFs).
    target = intent.flip_to_symbol if intent.action == Action.FLIP_TO else intent.symbol
    if target and target.upper() in settings.allowed_symbols:
        record("symbol_allowed", True, f"{target} is allowed.")
    else:
        record(
            "symbol_allowed",
            False,
            f"{target} is not in allowed symbols {settings.allowed_symbols}.",
            code="symbol_not_allowed",
        )

    # 2. Limit orders only (no market orders).
    if order_type == "limit":
        record("limit_order_only", True, "Order type is limit.")
    else:
        record(
            "limit_order_only",
            False,
            f"Order type {order_type!r} is not allowed; limit orders only.",
            code="non_limit_order",
        )

    # 3. Freshness (same US/Eastern day). Exits and owed FLIP buy legs are exempt so a
    # delayed close or async rotation can still complete.
    if is_exit or stale_exempt:
        detail = (
            "Exit exempt from stale-alert check."
            if is_exit
            else "Owed FLIP buy leg exempt from stale-alert check."
        )
        record("fresh_alert", True, detail)
    elif is_fresh_alert(alert.timestamp_utc, now_utc):
        record("fresh_alert", True, "Alert is from the current trading day.")
    else:
        record(
            "fresh_alert",
            False,
            "Alert is stale (not on the current US/Eastern day).",
            code="stale_alert",
        )

    # 4. Position-state reconciliation must not be a hard mismatch.
    if reconcile_result is not None and reconcile_result.status == ReconcileStatus.BROKER_MISMATCH:
        record(
            "position_reconciled",
            False,
            reconcile_result.reason,
            code="position_state_mismatch",
        )
    else:
        record("position_reconciled", True, "Bot memory reconciles with broker (or broker wins).")

    # Exit-only path: allow closing to cash with minimal gating.
    if is_exit:
        if held is None:
            record(
                "position_to_close",
                False,
                "SELL signal but no open position to close.",
                code="position_conflict",
            )
        elif intent.symbol and held != intent.symbol.upper():
            record(
                "position_to_close",
                False,
                f"SELL {intent.symbol} but broker holds {held}.",
                code="position_conflict",
            )
        else:
            record("position_to_close", True, f"Closing {held} to cash.")
        result = ValidationResult(ok=not violations, checks=checks, violations=violations)
        if not result.ok:
            _log_rejection(logger, log_context, result)
        return result

    # ---- New-entry rules (BUY and FLIP open leg) ----

    # 5. Confidence threshold.
    if alert.confidence >= settings.min_confidence_to_trade:
        record("confidence_threshold", True, f"Confidence {alert.confidence} >= {settings.min_confidence_to_trade}.")
    else:
        record(
            "confidence_threshold",
            False,
            f"Confidence {alert.confidence} < {settings.min_confidence_to_trade}.",
            code="confidence_below_threshold",
        )

    # 5b. Executable ETF stop required for live entries. Journal QQQ stops are not usable.
    if require_executable_stop:
        from .sizing import InvalidStopError, assert_valid_long_stop

        if executable_stop is None:
            record(
                "executable_stop",
                False,
                "Live entry requires an instrument-correct ETF stop; journal signal stops are QQQ-denominated and cannot be used.",
                code="missing_executable_stop",
            )
        elif limit_price is not None:
            try:
                assert_valid_long_stop(limit_price, Decimal(executable_stop))
                record("executable_stop", True, "Executable ETF stop produces positive risk-per-share.")
            except InvalidStopError as exc:
                record(
                    "executable_stop",
                    False,
                    str(exc),
                    code="invalid_executable_stop",
                )
        else:
            record(
                "executable_stop",
                False,
                "Live entry is missing a limit price to validate the ETF stop against.",
                code="invalid_executable_stop",
            )

    # 6. Event-risk blackout (blocks new entries while flat).
    blackout = blackout_active or alert.blackout_in_notes
    if blackout and flat:
        record(
            "event_blackout",
            False,
            "Event-risk blackout active; no new entries while flat.",
            code="event_blackout",
        )
    else:
        record("event_blackout", True, "No blocking event-risk blackout.")

    # 7. Position conflict / no averaging down.
    if intent.action == Action.OPEN_LONG:
        if held == (intent.symbol or "").upper():
            record(
                "no_averaging_down",
                False,
                f"Already holding {held}; refusing to add to the position.",
                code="averaging_down",
            )
        elif held is not None:
            record(
                "position_conflict",
                False,
                f"BUY {intent.symbol} conflicts with held {held}; a FLIP would be required.",
                code="position_conflict",
            )
        else:
            record("position_conflict", True, "No conflicting position.")
    else:  # FLIP open leg
        record("position_conflict", True, "FLIP rotates the existing position.")

    # 8. One new position per day.
    if trades_opened_today >= 1:
        record(
            "one_new_position_per_day",
            False,
            f"Already opened {trades_opened_today} position(s) today.",
            code="daily_trade_limit_reached",
        )
    else:
        record("one_new_position_per_day", True, "No new position opened yet today.")

    # 9. Daily loss limit.
    if daily_pnl_pct <= -settings.max_daily_loss_pct:
        record(
            "daily_loss_limit",
            False,
            f"Daily P&L {daily_pnl_pct} breaches -{settings.max_daily_loss_pct}.",
            code="daily_loss_limit_breached",
        )
    else:
        record("daily_loss_limit", True, "Daily loss within limit.")

    # 10. Weekly loss limit.
    if weekly_pnl_pct <= -settings.max_weekly_loss_pct:
        record(
            "weekly_loss_limit",
            False,
            f"Weekly P&L {weekly_pnl_pct} breaches -{settings.max_weekly_loss_pct}.",
            code="weekly_loss_limit_breached",
        )
    else:
        record("weekly_loss_limit", True, "Weekly loss within limit.")

    # Order-level checks (only when a sized order is supplied).
    if quantity is not None and limit_price is not None:
        notional = Decimal(limit_price) * Decimal(quantity)
        account_value = portfolio.total_value

        if quantity < 1:
            record(
                "min_one_share",
                False,
                "Sized quantity is below one share.",
                code="below_one_share",
            )
        else:
            record("min_one_share", True, "At least one share.")

        # 11. Max allocation 10%.
        if account_value > 0 and notional <= account_value * settings.max_position_pct:
            record("max_allocation", True, "Allocation within 10% cap.")
        else:
            record(
                "max_allocation",
                False,
                f"Allocation {notional} exceeds {settings.max_position_pct} of {account_value}.",
                code="allocation_exceeds_max",
            )

        # 12. Minimum 20% cash after trade.
        cash_after = portfolio.cash - notional
        if account_value > 0 and cash_after >= account_value * settings.min_cash_pct:
            record("min_cash_reserve", True, "Cash reserve stays at/above 20%.")
        else:
            record(
                "min_cash_reserve",
                False,
                "Trade would drop cash below the 20% reserve.",
                code="cash_below_minimum",
            )

        # 13. No margin: notional must fit within unleveraged buying power.
        if notional <= portfolio.buying_power:
            record("no_margin", True, "Notional fits within unleveraged buying power.")
        else:
            record(
                "no_margin",
                False,
                "Notional exceeds unleveraged buying power (would require margin).",
                code="insufficient_buying_power",
            )

    result = ValidationResult(ok=not violations, checks=checks, violations=violations)
    if not result.ok:
        _log_rejection(logger, log_context, result)
    return result


def _log_rejection(logger, log_context, result: ValidationResult) -> None:
    if logger is None or log_context is None:
        return
    event = dict(log_context)
    event["rejection_reason"] = result.rejection_reason
    event["raw_payload_redacted"] = {
        "violations": [{"code": v.code, "message": v.message} for v in result.violations]
    }
    logger.log_rejection(event)
