"""Workflow orchestration.

The executor ties the pieces together and emits an audit event at every step. It always talks to an
injected ``BrokerClient`` (mock by default) and never imports a concrete MCP client at module load.

Before any *live* order is submitted, the executor calls ``assert_logging_healthy()`` - if a prior
log write failed, the audit trail is broken and live submission is refused. Order placement is also
limit-only; a non-limit draft is rejected before it can reach the broker.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from .approval import ApprovalGate
from .audit_logger import AuditLogger
from .config import Settings
from .models import (
    Action,
    OrderDraft,
    OrderResult,
    ParsedAlert,
    PortfolioSnapshot,
    Side,
    Signal,
    ValidationResult,
)
from .order_state import AmbiguousOrderSubmitError, classify_place_exception
from .run_context import new_signal_id


class OrderRejectedError(RuntimeError):
    """Raised when an order that failed validation is asked to be submitted."""


class NonLimitOrderError(RuntimeError):
    """Raised if a non-limit order ever reaches submission."""


@dataclass
class Executor:
    settings: Settings
    broker: object  # BrokerClient
    logger: AuditLogger
    account_number: str

    # -- audit context ----------------------------------------------------------

    def log_context(
        self,
        signal_id: str,
        alert: Optional[ParsedAlert] = None,
        portfolio: Optional[PortfolioSnapshot] = None,
        **extra,
    ) -> dict:
        ctx: dict = {"signal_id": signal_id}
        if alert is not None:
            ctx.update(
                {
                    "ticker": alert.symbol or None,
                    "confidence": alert.confidence,
                    "regime": alert.regime,
                }
            )
        if portfolio is not None:
            ctx.update(
                {
                    "account_value": portfolio.total_value,
                    "buying_power": portfolio.buying_power,
                }
            )
        ctx.update(extra)
        return ctx

    # -- step 1: ingest signal --------------------------------------------------

    def ingest_signal(
        self,
        alert: ParsedAlert,
        *,
        position_state_before: Optional[dict] = None,
        signal_id: Optional[str] = None,
    ) -> str:
        signal_id = signal_id or new_signal_id()
        event = self.log_context(signal_id, alert=alert)
        event["action"] = alert.signal.value.lower()
        event["position_state_before"] = position_state_before
        event["stop_loss"] = alert.stop_loss
        event["take_profit"] = alert.take_profit
        event["raw_payload_redacted"] = {
            "signal": alert.signal.value,
            "symbol": alert.symbol,
            "bull_score": alert.bull_score,
            "bear_score": alert.bear_score,
            "notes": alert.notes,
            "qqq_trend_reason": alert.qqq_trend_reason,
        }
        self.logger.log_signal(event)
        return signal_id

    # -- step 2: build a sized draft -------------------------------------------

    def build_draft(
        self,
        *,
        alert: ParsedAlert,
        symbol: str,
        side: Side,
        quantity: int,
        limit_price: Decimal,
        portfolio: PortfolioSnapshot,
        signal_id: str,
        stop_loss: Optional[Decimal] = None,
        take_profit: Optional[Decimal] = None,
        reason: Optional[str] = None,
        log_prepared: bool = True,
    ) -> OrderDraft:
        notional = Decimal(limit_price) * Decimal(quantity)
        allocation_pct = (
            notional / portfolio.total_value if portfolio.total_value > 0 else Decimal("0")
        )
        draft = OrderDraft(
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=Decimal(limit_price),
            stop_loss=stop_loss if stop_loss is not None else alert.stop_loss,
            take_profit=take_profit if take_profit is not None else alert.take_profit,
            account_value=portfolio.total_value,
            allocation_pct=allocation_pct,
            signal=alert.signal,
            confidence=alert.confidence,
            regime=alert.regime,
            reason=reason or (alert.notes or alert.qqq_trend_reason),
        )
        if log_prepared:
            event = self.log_context(signal_id, alert=alert, portfolio=portfolio)
            event.update(
                {
                    "ticker": draft.symbol,
                    "action": draft.side.value,
                    "limit_price": draft.limit_price,
                    "stop_loss": draft.stop_loss,
                    "take_profit": draft.take_profit,
                    "allocation_pct": draft.allocation_pct,
                    "raw_payload_redacted": {"quantity": draft.quantity, "notional": notional},
                }
            )
            self.logger.log_order_prepared(event)
        return draft

    # -- step 3: approval gate --------------------------------------------------

    def make_gate(
        self,
        draft: OrderDraft,
        *,
        signal_id: str,
        validation_result: ValidationResult,
    ) -> ApprovalGate:
        return ApprovalGate(
            on_approve=lambda d: self.submit_order(
                draft=d,
                signal_id=signal_id,
                validation_result=validation_result,
            ),
            logger=self.logger,
            log_context=self.log_context(signal_id),
        )

    # -- step 4: submit ---------------------------------------------------------

    def submit_order(
        self,
        *,
        draft: OrderDraft,
        signal_id: str,
        validation_result: ValidationResult,
        ref_id: Optional[str] = None,
        execution_key: str = "",
    ) -> OrderResult:
        if not validation_result.ok:
            raise OrderRejectedError(
                f"Order failed risk validation: {validation_result.rejection_reason}"
            )

        if draft.order_type != "limit":
            raise NonLimitOrderError(
                f"Order type {draft.order_type!r} is not allowed; limit orders only."
            )

        if self.settings.is_live:
            self.logger.assert_logging_healthy()
            if not (ref_id or "").strip():
                raise OrderRejectedError("Live order placement requires a stable ref_id.")

        order_type = draft.order_type

        ctx = self.log_context(signal_id)
        ctx.update(
            {
                "ticker": draft.symbol,
                "action": draft.side.value,
                "limit_price": draft.limit_price,
                "stop_loss": draft.stop_loss,
                "take_profit": draft.take_profit,
                "allocation_pct": draft.allocation_pct,
                "account_value": draft.account_value,
                "approval_status": "approved",
            }
        )

        placement_attempted = False
        try:
            review = self.broker.review_equity_order(
                account_number=self.account_number,
                symbol=draft.symbol,
                side=draft.side,
                order_type=order_type,
                quantity=draft.quantity,
                limit_price=draft.limit_price,
            )
            attempt_event = dict(ctx)
            attempt_event["raw_payload_redacted"] = {
                "order_checks": review.order_checks,
                "market_data_disclosure": review.market_data_disclosure,
                "ref_id": ref_id,
                "execution_key": execution_key,
                "stage": "placement_attempt",
            }
            self.logger.log_order_placement_attempted(attempt_event, strict=True)
            if self.settings.is_live:
                self.logger.assert_logging_healthy()

            placement_attempted = True
            result = self.broker.place_equity_order(
                account_number=self.account_number,
                symbol=draft.symbol,
                side=draft.side,
                order_type=order_type,
                quantity=draft.quantity,
                limit_price=draft.limit_price,
                ref_id=ref_id,
            )
        except Exception as exc:  # noqa: BLE001 - log then re-raise
            err = dict(ctx)
            err["raw_payload_redacted"] = {
                "ref_id": ref_id,
                "execution_key": execution_key,
                "placement_attempted": placement_attempted,
            }
            self.logger.log_error(err, exc)
            if placement_attempted and classify_place_exception(exc) == "ambiguous":
                raise AmbiguousOrderSubmitError(
                    str(exc),
                    ref_id=ref_id or "",
                    execution_key=execution_key,
                ) from exc
            raise

        submit_event = dict(ctx)
        submit_event["order_id"] = result.order_id
        submit_event["raw_payload_redacted"] = {
            "broker_state": result.state,
            "ref_id": result.ref_id or ref_id,
            "filled_quantity": result.filled_quantity,
            "stage": "broker_accepted",
        }
        self.logger.log_order_submitted(submit_event)

        result_event = dict(ctx)
        result_event["order_id"] = result.order_id
        result_event["raw_payload_redacted"] = result.raw
        self.logger.log_order_result(result_event)
        return result
