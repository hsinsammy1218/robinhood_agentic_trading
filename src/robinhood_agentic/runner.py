"""Automated journal watcher and trade executor.

Polls ``alerts_journal.csv`` for new actionable rows, runs risk checks and sizing, then either
auto-submits (when ``AUTO_APPROVE=true``) or surfaces an approval block on stdout.

Live auto-trading requires all of:

- ``TRADING_ENV=live``
- ``ENABLE_REAL_MCP=true`` and ``ENABLE_REAL_MCP_ORDERS=true``
- ``AUTO_APPROVE=true``
- ``ROBINHOOD_ACCOUNT_NUMBER`` set
- ``ROBINHOOD_MCP_AUTHORIZATION`` (Bearer token for standalone runs outside Cursor)
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from .approval import format_approval_block
from .audit_logger import create_audit_logger
from .broker.factory import create_broker
from .config import Settings, load_settings
from .executor import Executor
from .freshness import EASTERN, is_fresh_alert
from .models import (
    Action,
    ParsedAlert,
    PortfolioSnapshot,
    Position,
    Quote,
    Side,
    TradeIntent,
)
from .order_state import (
    AmbiguousOrderSubmitError,
    ExecutionLeg,
    InFlightOrder,
    LegOutcome,
    OrderPhase,
    execution_key,
    normalize_order_state,
    stable_ref_id,
    utc_now_iso,
)
from .persistence import StateIntegrityError, atomic_write_json, load_json_object
from .position_state import load_position_state, reconcile
from .risk import validate_trade
from .run_context import RunContext
from .etf_stops import resolve_executable_long_stop
from .signals import parse_alert_row, read_journal_rows, to_trade_intent
from .sizing import InvalidStopError, compute_share_quantity

EASTERN_TZ = EASTERN


# A FLIP is two legs (sell the old ETF, buy the new one). Live limit sells fill
# asynchronously, so the buy leg often cannot complete on the same poll (cash from
# the sale has not settled yet). We persist the owed buy leg and retry it on later
# polls instead of losing it, up to this many attempts before giving up loudly.
MAX_FLIP_BUY_ATTEMPTS = 20


@dataclass
class RunnerState:
    last_fingerprint: str = ""
    # Absolute count of journal rows successfully processed (append-only cursor).
    # Prefer this over fingerprint matching so duplicate fingerprints and failed
    # middle rows cannot skip intervening work.
    last_processed_count: int = 0
    trades_opened_today: int = 0
    last_trade_date_et: str = ""
    # In-flight row: reuse the same signal_id on retries without re-logging signals.jsonl.
    inflight_fingerprint: str = ""
    inflight_signal_id: str = ""
    # FLIP resumption: set when a FLIP sell executed but the buy leg still owes.
    pending_flip_buy_symbol: str = ""
    pending_flip_signal_id: str = ""
    pending_flip_attempts: int = 0
    pending_flip_row: Optional[dict] = None
    pending_flip_close_filled: bool = False
    pending_flip_close_order_id: str = ""
    in_flight: Optional[InFlightOrder] = None


def _eastern_date(now_utc: datetime) -> str:
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    return now_utc.astimezone(EASTERN_TZ).date().isoformat()


def alert_fingerprint(row: dict) -> str:
    return "|".join(
        [
            (row.get("timestamp_utc") or "").strip(),
            (row.get("alert_type") or "").strip().upper(),
            (row.get("execution_symbol") or "").strip().upper(),
            (row.get("notes") or "").strip(),
        ]
    )


def pending_journal_entries(
    rows: list[dict],
    last_fingerprint: str,
    last_processed_count: int = 0,
) -> list[tuple[int, dict]]:
    """Return ``(index, row)`` pairs that still need processing.

    On first run (no cursor), only the latest row is returned so stale historical
    rows are not executed. Otherwise prefers the append-only count cursor so
    duplicate fingerprints cannot jump over intervening rows. Falls back to the
    first fingerprint match, then to latest-only on a journal rewrite.
    """

    if not rows:
        return []
    if not last_fingerprint and last_processed_count <= 0:
        idx = len(rows) - 1
        return [(idx, rows[idx])]

    if 0 < last_processed_count <= len(rows):
        if alert_fingerprint(rows[last_processed_count - 1]) == last_fingerprint:
            return [(i, rows[i]) for i in range(last_processed_count, len(rows))]

    for i, row in enumerate(rows):
        if alert_fingerprint(row) == last_fingerprint:
            return [(j, rows[j]) for j in range(i + 1, len(rows))]

    # Last processed row is gone (journal rewrite); safest is latest only.
    idx = len(rows) - 1
    return [(idx, rows[idx])]


def rows_to_process(
    rows: list[dict],
    last_fingerprint: str,
    last_processed_count: int = 0,
) -> list[dict]:
    """Compatibility wrapper: pending rows without indices."""

    return [row for _, row in pending_journal_entries(rows, last_fingerprint, last_processed_count)]


def _load_journal_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return read_journal_rows(path)


def load_runner_state(path: Path) -> RunnerState:
    data = load_json_object(path)
    if data is None:
        return RunnerState()
    pending_row = data.get("pending_flip_row")
    raw_in_flight = data.get("in_flight")
    in_flight = None
    if isinstance(raw_in_flight, dict) and raw_in_flight.get("ref_id"):
        in_flight = InFlightOrder.from_dict(raw_in_flight)
    pending_buy = str(data.get("pending_flip_buy_symbol") or "")
    close_filled_raw = data.get("pending_flip_close_filled")
    if close_filled_raw is None:
        close_filled = bool(pending_buy)
    else:
        close_filled = bool(close_filled_raw)
    return RunnerState(
        last_fingerprint=str(data.get("last_fingerprint") or ""),
        last_processed_count=int(data.get("last_processed_count") or 0),
        trades_opened_today=int(data.get("trades_opened_today") or 0),
        last_trade_date_et=str(data.get("last_trade_date_et") or ""),
        inflight_fingerprint=str(data.get("inflight_fingerprint") or ""),
        inflight_signal_id=str(data.get("inflight_signal_id") or ""),
        pending_flip_buy_symbol=pending_buy,
        pending_flip_signal_id=str(data.get("pending_flip_signal_id") or ""),
        pending_flip_attempts=int(data.get("pending_flip_attempts") or 0),
        pending_flip_row=pending_row if isinstance(pending_row, dict) else None,
        pending_flip_close_filled=close_filled,
        pending_flip_close_order_id=str(data.get("pending_flip_close_order_id") or ""),
        in_flight=in_flight,
    )


def save_runner_state(path: Path, state: RunnerState) -> None:
    atomic_write_json(
        path,
        {
            "last_fingerprint": state.last_fingerprint,
            "last_processed_count": state.last_processed_count,
            "trades_opened_today": state.trades_opened_today,
            "last_trade_date_et": state.last_trade_date_et,
            "inflight_fingerprint": state.inflight_fingerprint,
            "inflight_signal_id": state.inflight_signal_id,
            "pending_flip_buy_symbol": state.pending_flip_buy_symbol,
            "pending_flip_signal_id": state.pending_flip_signal_id,
            "pending_flip_attempts": state.pending_flip_attempts,
            "pending_flip_row": state.pending_flip_row,
            "pending_flip_close_filled": state.pending_flip_close_filled,
            "pending_flip_close_order_id": state.pending_flip_close_order_id,
            "in_flight": state.in_flight.to_dict() if state.in_flight else None,
        },
    )


def validate_runner_settings(settings: Settings) -> None:
    from .log_backend import validate_log_backend_settings

    validate_log_backend_settings(settings)

    if not settings.auto_approve:
        return
    if settings.is_live:
        missing = []
        if not settings.enable_real_mcp:
            missing.append("ENABLE_REAL_MCP=true")
        if not settings.enable_real_mcp_orders:
            missing.append("ENABLE_REAL_MCP_ORDERS=true")
        if not settings.account_number:
            missing.append("ROBINHOOD_ACCOUNT_NUMBER")
        if not settings.robinhood_mcp_authorization:
            missing.append("ROBINHOOD_MCP_AUTHORIZATION")
        if missing:
            raise RuntimeError(
                "AUTO_APPROVE in live mode requires: " + ", ".join(missing)
            )


def limit_price_for_side(quote: Quote, side: Side) -> Decimal:
    if side == Side.BUY:
        price = quote.ask_price if quote.ask_price > 0 else quote.last_trade_price
    else:
        price = quote.bid_price if quote.bid_price > 0 else quote.last_trade_price
    return Decimal(price)


def _position_qty(positions: list[Position], symbol: str) -> int:
    for pos in positions:
        if pos.symbol.upper() == symbol.upper() and pos.quantity > 0:
            return int(pos.quantity.to_integral_value(rounding=ROUND_DOWN))
    return 0


@dataclass
class TradingSession:
    settings: Settings
    executor: Executor
    account_number: str
    state: RunnerState
    now_utc: datetime
    state_path: Path

    def persist(self) -> None:
        save_runner_state(self.state_path, self.state)

    def refresh_daily_counter(self) -> None:
        today = _eastern_date(self.now_utc)
        if self.state.last_trade_date_et != today:
            self.state.trades_opened_today = 0
            self.state.last_trade_date_et = today

    def broker_context(self) -> tuple[PortfolioSnapshot, list[Position], Decimal, Decimal]:
        portfolio = self.executor.broker.get_portfolio(self.account_number)
        positions = self.executor.broker.get_equity_positions(self.account_number)
        daily = self.executor.broker.get_realized_pnl(self.account_number, "day").realized_pnl
        weekly = self.executor.broker.get_realized_pnl(self.account_number, "week").realized_pnl
        return portfolio, positions, daily, weekly

    def execute_leg(
        self,
        *,
        alert: ParsedAlert,
        intent: TradeIntent,
        symbol: str,
        side: Side,
        quantity: int,
        limit_price: Decimal,
        portfolio: PortfolioSnapshot,
        positions: list[Position],
        daily_pnl_pct: Decimal,
        weekly_pnl_pct: Decimal,
        signal_id: str,
        is_new_entry: bool,
        stale_exempt: bool = False,
        log_prepared: bool = True,
        require_executable_stop: bool = False,
        executable_stop: Optional[Decimal] = None,
        fingerprint: str = "",
        row_index: Optional[int] = None,
        row: Optional[dict] = None,
        leg: ExecutionLeg = ExecutionLeg.BUY,
        flip_buy_symbol: str = "",
    ) -> LegOutcome:
        log_ctx = self.executor.log_context(signal_id, alert=alert, portfolio=portfolio)
        result = validate_trade(
            intent,
            alert,
            portfolio,
            settings=self.settings,
            now_utc=self.now_utc,
            positions=positions,
            reconcile_result=reconcile(
                load_position_state(self.settings.position_state_path),
                positions,
            ),
            trades_opened_today=self.state.trades_opened_today,
            daily_pnl_pct=daily_pnl_pct,
            weekly_pnl_pct=weekly_pnl_pct,
            quantity=quantity if quantity >= 1 else None,
            limit_price=limit_price if quantity >= 1 else None,
            stale_exempt=stale_exempt,
            require_executable_stop=require_executable_stop,
            executable_stop=executable_stop,
            logger=self.executor.logger,
            log_context=log_ctx,
        )
        if not result.ok:
            print(
                f"[runner] Rejected {side.value} {quantity} {symbol}: "
                f"{result.rejection_reason}",
                file=sys.stderr,
            )
            return LegOutcome.REJECTED
        if quantity < 1:
            print(f"[runner] Sized quantity is 0 for {symbol}; skipping.", file=sys.stderr)
            return LegOutcome.REJECTED

        draft = self.executor.build_draft(
            alert=alert,
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            portfolio=portfolio,
            signal_id=signal_id,
            stop_loss=executable_stop,
            log_prepared=log_prepared,
        )

        if not self.settings.auto_approve:
            block = format_approval_block(draft)
            print(block)
            print("[runner] AUTO_APPROVE is false; order prepared but not submitted.", file=sys.stderr)
            return LegOutcome.REJECTED

        key = execution_key(signal_id=signal_id, leg=leg, symbol=symbol)
        ref = stable_ref_id(key)
        existing = self.state.in_flight
        if existing is not None:
            print(
                f"[runner] In-flight order {existing.ref_id} exists; not placing another.",
                file=sys.stderr,
            )
            if existing.ref_id == ref:
                return LegOutcome.WORKING if existing.submit_attempted else LegOutcome.AMBIGUOUS
            return LegOutcome.RECONCILIATION_REQUIRED

        inflight = InFlightOrder(
            signal_id=signal_id,
            execution_key=key,
            ref_id=ref,
            symbol=symbol.upper(),
            side=side.value,
            quantity=quantity,
            limit_price=str(limit_price),
            leg=leg.value,
            fingerprint=fingerprint,
            is_new_entry=is_new_entry,
            submit_attempted=False,
            row_index=row_index,
            flip_buy_symbol=flip_buy_symbol,
            row=dict(row) if row else None,
            submitted_at=utc_now_iso(),
        )
        self.state.in_flight = inflight
        self.persist()

        inflight.submit_attempted = True
        self.persist()
        try:
            order = self.executor.submit_order(
                draft=draft,
                signal_id=signal_id,
                validation_result=result,
                ref_id=ref,
                execution_key=key,
            )
        except AmbiguousOrderSubmitError as exc:
            inflight.broker_state = "submit_ambiguous"
            inflight.phase = OrderPhase.NON_TERMINAL.value
            inflight.extra["ambiguous_reason"] = str(exc)
            self.persist()
            print(
                f"[runner] Ambiguous submit for {side.value} {symbol} ref_id={ref}; "
                "will reconcile, will not resubmit.",
                file=sys.stderr,
            )
            return LegOutcome.AMBIGUOUS
        except Exception:
            # Definite local refusal (latches, validation, logging). Order was not accepted.
            self.state.in_flight = None
            self.persist()
            raise

        inflight.broker_order_id = order.order_id
        inflight.broker_state = order.state
        inflight.filled_quantity = int(order.filled_quantity or 0)
        phase = normalize_order_state(order.state)
        inflight.phase = phase.value
        if phase == OrderPhase.FILLED and inflight.filled_quantity <= 0:
            inflight.filled_quantity = inflight.quantity

        if phase == OrderPhase.FILLED:
            if inflight.filled_quantity < inflight.quantity:
                inflight.broker_state = "partially_filled"
                inflight.phase = OrderPhase.NON_TERMINAL.value
                self.persist()
                print(
                    f"[runner] Partial fill {inflight.filled_quantity}/{inflight.quantity} "
                    f"{symbol}; reconciliation required, not treating as complete.",
                    file=sys.stderr,
                )
                return LegOutcome.RECONCILIATION_REQUIRED
            if is_new_entry:
                self.state.trades_opened_today += 1
            self.state.in_flight = None
            self.persist()
            print(f"[runner] Filled {side.value} {quantity} {symbol} @ ${limit_price}")
            return LegOutcome.FILLED

        if phase == OrderPhase.TERMINAL_FAILURE:
            self.persist()
            print(
                f"[runner] Order {order.state} for {side.value} {symbol}; not retrying.",
                file=sys.stderr,
            )
            return LegOutcome.FAILED

        if phase == OrderPhase.UNKNOWN:
            inflight.broker_state = order.state or "unknown"
            inflight.extra["reason"] = "unknown_broker_state"
            self.persist()
            print(
                f"[runner] Unknown broker state {order.state!r} for {symbol}; "
                "failing closed.",
                file=sys.stderr,
            )
            return LegOutcome.RECONCILIATION_REQUIRED

        self.persist()
        print(
            f"[runner] {side.value} {quantity} {symbol} is {order.state} "
            f"(not filled); holding in-flight ref_id={ref}."
        )
        return LegOutcome.WORKING


class AssistantRunner:
    def __init__(self, settings: Settings) -> None:
        validate_runner_settings(settings)
        self.settings = settings
        self.run_context = RunContext(environment=settings.environment)
        self.logger = create_audit_logger(settings, run_id=self.run_context.run_id)
        self.broker = create_broker(settings)
        account = settings.account_number or "DRY-RUN-ACCOUNT"
        self.executor = Executor(
            settings=settings,
            broker=self.broker,
            logger=self.logger,
            account_number=account,
        )
        self.state = load_runner_state(settings.runner_state_path)

    def _new_session(self, now_utc: datetime) -> "TradingSession":
        session = TradingSession(
            settings=self.settings,
            executor=self.executor,
            account_number=self.executor.account_number,
            state=self.state,
            now_utc=now_utc,
            state_path=self.settings.runner_state_path,
        )
        session.refresh_daily_counter()
        return session

    def _persist(self) -> None:
        save_runner_state(self.settings.runner_state_path, self.state)

    def _clear_pending_flip(self) -> None:
        self.state.pending_flip_buy_symbol = ""
        self.state.pending_flip_signal_id = ""
        self.state.pending_flip_attempts = 0
        self.state.pending_flip_row = None
        self.state.pending_flip_close_filled = False
        self.state.pending_flip_close_order_id = ""

    def _record_pending_flip(
        self,
        *,
        buy_symbol: str,
        signal_id: str,
        row: dict,
        close_order_id: str = "",
    ) -> None:
        self.state.pending_flip_buy_symbol = buy_symbol
        self.state.pending_flip_signal_id = signal_id
        self.state.pending_flip_attempts = 0
        self.state.pending_flip_row = dict(row)
        self.state.pending_flip_close_filled = True
        if close_order_id:
            self.state.pending_flip_close_order_id = close_order_id
        self._persist()

    def _flip_close_was_filled(self) -> bool:
        return bool(self.state.pending_flip_close_filled and self.state.pending_flip_buy_symbol)

    def process_row(
        self,
        row: dict,
        *,
        now_utc: Optional[datetime] = None,
        row_index: Optional[int] = None,
    ) -> bool:
        now_utc = now_utc or datetime.now(timezone.utc)
        fingerprint = alert_fingerprint(row)
        if row_index is not None:
            if row_index < self.state.last_processed_count:
                return False
        elif fingerprint == self.state.last_fingerprint:
            return False

        alert = parse_alert_row(row)
        intent = to_trade_intent(alert)
        is_retry = (
            fingerprint == self.state.inflight_fingerprint
            and bool(self.state.inflight_signal_id)
        )
        if is_retry:
            signal_id = self.state.inflight_signal_id
        else:
            signal_id = self.executor.ingest_signal(
                alert,
                position_state_before=_position_state_dict(self.settings),
            )
            self.state.inflight_fingerprint = fingerprint
            self.state.inflight_signal_id = signal_id
            self._persist()
        session = self._new_session(now_utc)

        handled = self._dispatch_alert(
            session,
            alert,
            intent,
            signal_id,
            row,
            log_prepared=not is_retry,
            fingerprint=fingerprint,
            row_index=row_index,
        )
        if handled:
            self.state.last_fingerprint = fingerprint
            if row_index is not None:
                self.state.last_processed_count = row_index + 1
            self.state.inflight_fingerprint = ""
            self.state.inflight_signal_id = ""
            self._persist()
        return handled

    def _dispatch_alert(
        self,
        session: TradingSession,
        alert: ParsedAlert,
        intent: TradeIntent,
        signal_id: str,
        row: dict,
        *,
        log_prepared: bool = True,
        fingerprint: str = "",
        row_index: Optional[int] = None,
    ) -> bool:
        if intent.action == Action.NO_TRADE:
            print(f"[runner] CASH signal at {alert.timestamp_utc}; no orders.")
            return True

        if intent.action == Action.CLOSE_POSITION:
            outcome = self._process_sell(
                session,
                alert,
                intent,
                signal_id,
                log_prepared=log_prepared,
                fingerprint=fingerprint,
                row_index=row_index,
                row=row,
                leg=ExecutionLeg.SELL,
            )
            return outcome == LegOutcome.FILLED

        if intent.action == Action.OPEN_LONG:
            outcome = self._process_buy(
                session,
                alert,
                intent,
                signal_id,
                symbol=intent.symbol or "",
                log_prepared=log_prepared,
                fingerprint=fingerprint,
                row_index=row_index,
                row=row,
                leg=ExecutionLeg.BUY,
            )
            return outcome == LegOutcome.FILLED

        if intent.action == Action.FLIP_TO:
            sell_symbol = intent.symbol or ""
            buy_symbol = intent.flip_to_symbol or ""
            if session.settings.is_live and not self._flip_close_was_filled():
                try:
                    priced = _buy_limit_and_stop(session, buy_symbol, alert)
                except InvalidStopError as exc:
                    print(
                        f"[runner] Live FLIP open cannot use an executable ETF stop "
                        f"for {buy_symbol}: {exc}; refusing the rotation.",
                        file=sys.stderr,
                    )
                    log_ctx = session.executor.log_context(signal_id, alert=alert)
                    log_ctx["rejection_reason"] = "invalid_executable_stop"
                    self.logger.log_rejection(log_ctx)
                    return False
                if priced is None:
                    print(
                        f"[runner] Live FLIP open has no quote for {buy_symbol}; "
                        "refusing the rotation so a close is not stranded in cash.",
                        file=sys.stderr,
                    )
                    log_ctx = session.executor.log_context(signal_id, alert=alert)
                    log_ctx["rejection_reason"] = "missing_executable_stop"
                    self.logger.log_rejection(log_ctx)
                    return False
            if not is_fresh_alert(alert.timestamp_utc, session.now_utc):
                if not self._flip_close_was_filled():
                    print(
                        "[runner] Stale FLIP is not a fresh entry and has no persisted "
                        "filled close; refusing to trade.",
                        file=sys.stderr,
                    )
                    log_ctx = session.executor.log_context(signal_id, alert=alert)
                    log_ctx["rejection_reason"] = "stale_alert"
                    self.logger.log_rejection(log_ctx)
                    return False

            sold = self._process_sell(
                session,
                alert,
                TradeIntent(action=Action.CLOSE_POSITION, symbol=sell_symbol),
                signal_id,
                log_prepared=log_prepared,
                fingerprint=fingerprint,
                row_index=row_index,
                row=row,
                leg=ExecutionLeg.FLIP_CLOSE,
                flip_buy_symbol=buy_symbol,
            )
            if sold != LegOutcome.FILLED:
                if self._flip_close_was_filled():
                    buy = self._complete_flip_buy(
                        session,
                        alert,
                        signal_id,
                        log_prepared=log_prepared,
                        fingerprint=fingerprint,
                        row_index=row_index,
                        row=row,
                    )
                    return buy == LegOutcome.FILLED
                return False

            self._record_pending_flip(
                buy_symbol=buy_symbol,
                signal_id=signal_id,
                row=row,
            )
            buy = self._complete_flip_buy(
                session,
                alert,
                signal_id,
                log_prepared=log_prepared,
                fingerprint=fingerprint,
                row_index=row_index,
                row=row,
            )
            if buy != LegOutcome.FILLED:
                print(
                    f"[runner] FLIP sell filled; buy leg for "
                    f"{self.state.pending_flip_buy_symbol} pending.",
                    file=sys.stderr,
                )
            return True
        return False

    def _complete_flip_buy(
        self,
        session: TradingSession,
        alert: ParsedAlert,
        signal_id: str,
        *,
        log_prepared: bool = True,
        fingerprint: str = "",
        row_index: Optional[int] = None,
        row: Optional[dict] = None,
    ) -> LegOutcome:
        """Attempt the owed FLIP buy leg. On fill, clear the pending state."""

        buy_symbol = self.state.pending_flip_buy_symbol
        if not buy_symbol:
            return LegOutcome.FILLED

        portfolio, positions, daily, weekly = session.broker_context()
        resume_open = self._flip_close_was_filled()
        bought = self._process_buy(
            session,
            alert,
            TradeIntent(action=Action.OPEN_LONG, symbol=buy_symbol),
            signal_id,
            symbol=buy_symbol,
            portfolio=portfolio,
            positions=positions,
            daily_pnl_pct=daily,
            weekly_pnl_pct=weekly,
            is_new_entry=True,
            stale_exempt=resume_open,
            log_prepared=log_prepared,
            fingerprint=fingerprint or alert_fingerprint(row or self.state.pending_flip_row or {}),
            row_index=row_index,
            row=row or self.state.pending_flip_row,
            leg=ExecutionLeg.FLIP_OPEN,
        )
        if bought == LegOutcome.FILLED:
            self._clear_pending_flip()
            self._persist()
        return bought

    def resume_pending_flip(self, *, now_utc: Optional[datetime] = None) -> bool:
        """Retry a FLIP buy leg whose sell already filled on an earlier poll."""

        buy_symbol = self.state.pending_flip_buy_symbol
        if not buy_symbol or not self.state.pending_flip_close_filled:
            return False
        if self.state.in_flight:
            return False

        now_utc = now_utc or datetime.now(timezone.utc)
        row = self.state.pending_flip_row or {}
        try:
            alert = parse_alert_row(row)
        except Exception as exc:  # noqa: BLE001 - unparseable pending row must not loop forever
            self.logger.log_error(
                {"source": "runner", "raw_payload_redacted": {"pending_flip_buy_symbol": buy_symbol}},
                exc,
            )
            print(f"[runner] Cannot resume pending FLIP buy: {exc}", file=sys.stderr)
            self._clear_pending_flip()
            self._persist()
            return False

        signal_id = self.state.pending_flip_signal_id or self.executor.ingest_signal(alert)
        session = self._new_session(now_utc)
        self.state.pending_flip_attempts += 1
        attempts = self.state.pending_flip_attempts

        bought = self._complete_flip_buy(
            session, alert, signal_id, log_prepared=False, row=row
        )
        if bought == LegOutcome.FILLED:
            print(f"[runner] Completed pending FLIP buy for {buy_symbol}.")
            return True

        if bought in {
            LegOutcome.WORKING,
            LegOutcome.AMBIGUOUS,
            LegOutcome.RECONCILIATION_REQUIRED,
        }:
            self._persist()
            return False

        if attempts >= MAX_FLIP_BUY_ATTEMPTS:
            self.logger.log_error(
                {
                    "source": "runner",
                    "raw_payload_redacted": {
                        "pending_flip_buy_symbol": buy_symbol,
                        "attempts": attempts,
                        "reason": "flip_buy_leg_abandoned",
                    },
                },
                RuntimeError(
                    "FLIP buy leg exhausted retries; account left in cash after the "
                    "sell leg. Manual intervention required."
                ),
            )
            print(
                f"[runner] FLIP buy leg for {buy_symbol} abandoned after {attempts} "
                f"attempts; account is flat. Manual intervention required.",
                file=sys.stderr,
            )
            self._clear_pending_flip()

        self._persist()
        return False

    def _process_sell(
        self,
        session: TradingSession,
        alert: ParsedAlert,
        intent: TradeIntent,
        signal_id: str,
        *,
        log_prepared: bool = True,
        fingerprint: str = "",
        row_index: Optional[int] = None,
        row: Optional[dict] = None,
        leg: ExecutionLeg = ExecutionLeg.SELL,
        flip_buy_symbol: str = "",
    ) -> LegOutcome:
        portfolio, positions, daily, weekly = session.broker_context()
        symbol = intent.symbol or alert.symbol
        qty = _position_qty(positions, symbol)
        if qty < 1:
            print(f"[runner] No {symbol} position to sell.", file=sys.stderr)
            return LegOutcome.REJECTED

        quotes = session.executor.broker.get_equity_quotes([symbol])
        quote = quotes.get(symbol.upper())
        if quote is None:
            print(f"[runner] No quote for {symbol}.", file=sys.stderr)
            return LegOutcome.REJECTED

        limit_price = limit_price_for_side(quote, Side.SELL)
        return session.execute_leg(
            alert=alert,
            intent=intent,
            symbol=symbol,
            side=Side.SELL,
            quantity=qty,
            limit_price=limit_price,
            portfolio=portfolio,
            positions=positions,
            daily_pnl_pct=daily,
            weekly_pnl_pct=weekly,
            signal_id=signal_id,
            is_new_entry=False,
            log_prepared=log_prepared,
            fingerprint=fingerprint,
            row_index=row_index,
            row=row,
            leg=leg,
            flip_buy_symbol=flip_buy_symbol,
        )

    def _process_buy(
        self,
        session: TradingSession,
        alert: ParsedAlert,
        intent: TradeIntent,
        signal_id: str,
        *,
        symbol: str,
        portfolio: Optional[PortfolioSnapshot] = None,
        positions: Optional[list[Position]] = None,
        daily_pnl_pct: Optional[Decimal] = None,
        weekly_pnl_pct: Optional[Decimal] = None,
        is_new_entry: bool = True,
        stale_exempt: bool = False,
        log_prepared: bool = True,
        fingerprint: str = "",
        row_index: Optional[int] = None,
        row: Optional[dict] = None,
        leg: ExecutionLeg = ExecutionLeg.BUY,
    ) -> LegOutcome:
        if portfolio is None or positions is None or daily_pnl_pct is None or weekly_pnl_pct is None:
            portfolio, positions, daily_pnl_pct, weekly_pnl_pct = session.broker_context()

        require_stop = session.settings.is_live and is_new_entry
        try:
            priced = _buy_limit_and_stop(session, symbol, alert)
        except InvalidStopError as exc:
            print(f"[runner] Invalid ETF stop for {symbol}: {exc}", file=sys.stderr)
            return LegOutcome.REJECTED
        if priced is None:
            print(f"[runner] No quote for {symbol}.", file=sys.stderr)
            return LegOutcome.REJECTED
        limit_price, executable_stop = priced

        try:
            qty = compute_share_quantity(
                account_value=portfolio.total_value,
                cash=portfolio.cash,
                limit_price=limit_price,
                stop_price=executable_stop,
                max_position_pct=session.settings.max_position_pct,
                min_cash_pct=session.settings.min_cash_pct,
                max_risk_pct=session.settings.max_risk_pct,
                require_stop=require_stop,
            )
        except InvalidStopError as exc:
            print(f"[runner] Invalid stop for {symbol}: {exc}", file=sys.stderr)
            return LegOutcome.REJECTED
        if qty < 1:
            print(f"[runner] Sized quantity is 0 for {symbol}; skipping.", file=sys.stderr)
            return LegOutcome.REJECTED

        return session.execute_leg(
            alert=alert,
            intent=intent,
            symbol=symbol,
            side=Side.BUY,
            quantity=qty,
            limit_price=limit_price,
            portfolio=portfolio,
            positions=positions,
            daily_pnl_pct=daily_pnl_pct,
            weekly_pnl_pct=weekly_pnl_pct,
            signal_id=signal_id,
            is_new_entry=is_new_entry,
            stale_exempt=stale_exempt,
            log_prepared=log_prepared,
            require_executable_stop=require_stop,
            executable_stop=executable_stop,
            fingerprint=fingerprint,
            row_index=row_index,
            row=row,
            leg=leg,
        )

    def reconcile_in_flight(self, *, now_utc: Optional[datetime] = None) -> LegOutcome:
        """Reconcile a persisted in-flight order. Never places a new logical order."""

        inf = self.state.in_flight
        if inf is None:
            return LegOutcome.FILLED

        now_utc = now_utc or datetime.now(timezone.utc)
        session = self._new_session(now_utc)
        inf.poll_count += 1
        max_polls = self.settings.order_reconcile_max_polls
        if inf.poll_count >= max_polls:
            inf.broker_state = "reconciliation_timeout"
            inf.phase = OrderPhase.TERMINAL_FAILURE.value
            inf.extra["reason"] = "reconciliation_timeout"
            self.logger.log_error(
                {
                    "source": "runner",
                    "raw_payload_redacted": {
                        "ref_id": inf.ref_id,
                        "poll_count": inf.poll_count,
                        "reason": "reconciliation_timeout",
                    },
                },
                RuntimeError(
                    f"In-flight order {inf.ref_id} still non-terminal after {inf.poll_count} polls."
                ),
            )
            self._persist()
            print(
                f"[runner] Reconciliation timeout for ref_id={inf.ref_id}; "
                "leaving unresolved, not resubmitting.",
                file=sys.stderr,
            )
            return LegOutcome.RECONCILIATION_REQUIRED

        try:
            found = self.broker.get_equity_orders(
                self.executor.account_number,
                order_id=inf.broker_order_id or None,
                ref_id=inf.ref_id,
            )
        except Exception as exc:  # noqa: BLE001
            self.logger.log_error(
                {"source": "runner", "raw_payload_redacted": {"ref_id": inf.ref_id}},
                exc,
            )
            self._persist()
            return LegOutcome.AMBIGUOUS

        if not found:
            if not inf.submit_attempted:
                # Identity was persisted but the brokerage write never started.
                self.state.in_flight = None
                self._persist()
                return LegOutcome.REJECTED
            inf.broker_state = "reconciliation_required"
            inf.extra["reason"] = "order_not_found_after_submit"
            self.logger.log_error(
                {
                    "source": "runner",
                    "raw_payload_redacted": {
                        "ref_id": inf.ref_id,
                        "reason": "order_not_found_after_submit",
                    },
                },
                RuntimeError(
                    "Submit was attempted but the broker has no matching order; "
                    "refusing to place a second order."
                ),
            )
            self._persist()
            return LegOutcome.RECONCILIATION_REQUIRED

        order = found[0]
        inf.broker_order_id = order.order_id or inf.broker_order_id
        inf.broker_state = order.state
        inf.filled_quantity = int(order.filled_quantity or 0)
        phase = normalize_order_state(order.state)
        inf.phase = phase.value

        if phase == OrderPhase.FILLED:
            if inf.filled_quantity <= 0:
                inf.filled_quantity = inf.quantity
            if inf.filled_quantity < inf.quantity:
                inf.extra["reason"] = "partial_fill_not_complete"
                self._persist()
                print(
                    f"[runner] Partial fill {inf.filled_quantity}/{inf.quantity} "
                    f"{inf.symbol}; not completing the leg.",
                    file=sys.stderr,
                )
                return LegOutcome.RECONCILIATION_REQUIRED
            if inf.is_new_entry:
                self.state.trades_opened_today += 1
            fingerprint = inf.fingerprint
            row_index = inf.row_index
            row = inf.row
            signal_id = inf.signal_id
            flip_buy = inf.flip_buy_symbol
            was_close = inf.leg == ExecutionLeg.FLIP_CLOSE.value
            was_open = inf.leg == ExecutionLeg.FLIP_OPEN.value
            self.state.in_flight = None
            if was_close:
                self._record_pending_flip(
                    buy_symbol=flip_buy,
                    signal_id=signal_id,
                    row=row or {},
                    close_order_id=order.order_id,
                )
                self.state.last_fingerprint = fingerprint
                if row_index is not None:
                    self.state.last_processed_count = row_index + 1
                self.state.inflight_fingerprint = ""
                self.state.inflight_signal_id = ""
                self._persist()
                if row:
                    try:
                        alert = parse_alert_row(row)
                    except Exception:
                        alert = None
                    if alert is not None:
                        self._complete_flip_buy(
                            session,
                            alert,
                            signal_id,
                            log_prepared=False,
                            fingerprint=fingerprint,
                            row_index=row_index,
                            row=row,
                        )
            else:
                self.state.last_fingerprint = fingerprint
                if row_index is not None:
                    self.state.last_processed_count = row_index + 1
                self.state.inflight_fingerprint = ""
                self.state.inflight_signal_id = ""
                if was_open:
                    self._clear_pending_flip()
                self._persist()
            print(f"[runner] Reconciled fill for {inf.symbol} ref_id={inf.ref_id}.")
            return LegOutcome.FILLED

        if phase == OrderPhase.TERMINAL_FAILURE:
            self._persist()
            print(
                f"[runner] Reconciled terminal failure {order.state} for {inf.symbol}.",
                file=sys.stderr,
            )
            return LegOutcome.FAILED

        if phase == OrderPhase.UNKNOWN:
            inf.extra["reason"] = "unknown_broker_state"
            self._persist()
            return LegOutcome.RECONCILIATION_REQUIRED

        self._persist()
        print(f"[runner] Order {inf.ref_id} still {order.state}.")
        return LegOutcome.WORKING

    def run_once(self, *, now_utc: Optional[datetime] = None) -> bool:
        now_utc = now_utc or datetime.now(timezone.utc)
        completed = False
        if self.state.in_flight:
            outcome = self.reconcile_in_flight(now_utc=now_utc)
            if self.state.in_flight:
                return False
            completed = outcome == LegOutcome.FILLED
            if self.state.pending_flip_buy_symbol:
                resumed = self.resume_pending_flip(now_utc=now_utc)
                if self.state.in_flight or self.state.pending_flip_buy_symbol:
                    return resumed
                completed = completed or resumed
        else:
            resumed = self.resume_pending_flip(now_utc=now_utc)
            if self.state.in_flight:
                return False
            if self.state.pending_flip_buy_symbol:
                return resumed
            completed = resumed
        rows = _load_journal_rows(self.settings.alerts_journal_path)
        if not rows:
            return completed
        any_handled = completed
        pending = pending_journal_entries(
            rows,
            self.state.last_fingerprint,
            self.state.last_processed_count,
        )
        for idx, row in pending:
            if self.process_row(row, now_utc=now_utc, row_index=idx):
                any_handled = True
            else:
                break
            if self.state.pending_flip_buy_symbol or self.state.in_flight:
                break
        return any_handled

    def run_forever(self) -> None:
        print(
            f"[runner] Watching {self.settings.alerts_journal_path} "
            f"(poll={self.settings.poll_interval_seconds}s, env={self.settings.environment}, "
            f"auto_approve={self.settings.auto_approve})"
        )
        while True:
            try:
                self.run_once()
            except StateIntegrityError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.logger.log_error({"source": "runner"}, exc)
                print(f"[runner] Error: {exc}", file=sys.stderr)
            time.sleep(self.settings.poll_interval_seconds)


def _buy_limit_and_stop(
    session: TradingSession,
    symbol: str,
    alert: ParsedAlert,
) -> Optional[tuple[Decimal, Decimal]]:
    """Live ETF ask/limit plus an executable long stop. None if no quote."""

    quotes = session.executor.broker.get_equity_quotes([symbol])
    quote = quotes.get(symbol.upper())
    if quote is None:
        return None
    limit_price = limit_price_for_side(quote, Side.BUY)
    stop = resolve_executable_long_stop(
        limit_price=limit_price,
        journal_etf_stop=alert.etf_stop_price,
        stop_loss_pct=session.settings.stop_loss_pct,
    )
    return limit_price, stop


def _position_state_dict(settings: Settings) -> Optional[dict]:
    state_path = Path(settings.position_state_path)
    if not state_path.exists():
        return None
    return json.loads(state_path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Robinhood agentic trading runner")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process the latest journal row once and exit (default: poll forever).",
    )
    args = parser.parse_args(argv)

    settings = load_settings()
    runner = AssistantRunner(settings)
    if args.once:
        runner.run_once()
    else:
        runner.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
