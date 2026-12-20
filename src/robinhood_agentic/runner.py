"""Dry-run journal watcher. Only mock orders can execute in this build."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
import sys
import time
from dataclasses import asdict, dataclass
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
from .freshness import EASTERN
from .models import (
    Action,
    ParsedAlert,
    PortfolioSnapshot,
    Position,
    Quote,
    Side,
    TradeIntent,
    ValidationResult,
)
from .position_state import load_position_state, reconcile
from .risk import validate_trade
from .run_context import RunContext
from .signals import parse_alert_row, read_journal_rows, to_trade_intent
from .sizing import compute_share_quantity

EASTERN_TZ = EASTERN


# A FLIP is two legs (sell the old ETF, buy the new one). Live limit sells fill
# asynchronously, so the buy leg often cannot complete on the same poll (cash from
# the sale has not settled yet). We persist the owed buy leg and retry it on later
# polls instead of losing it, up to this many attempts before giving up loudly.
MAX_FLIP_BUY_ATTEMPTS = 20


@dataclass
class RunnerState:
    pending_order: Optional[dict] = None
    last_fill: Optional[dict] = None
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
    if not path.exists():
        return RunnerState()
    data = json.loads(path.read_text(encoding="utf-8"))
    pending_row = data.get("pending_flip_row")
    return RunnerState(
        pending_order=data.get("pending_order"),
        last_fill=data.get("last_fill"),
        last_fingerprint=str(data.get("last_fingerprint") or ""),
        last_processed_count=int(data.get("last_processed_count") or 0),
        trades_opened_today=int(data.get("trades_opened_today") or 0),
        last_trade_date_et=str(data.get("last_trade_date_et") or ""),
        inflight_fingerprint=str(data.get("inflight_fingerprint") or ""),
        inflight_signal_id=str(data.get("inflight_signal_id") or ""),
        pending_flip_buy_symbol=str(data.get("pending_flip_buy_symbol") or ""),
        pending_flip_signal_id=str(data.get("pending_flip_signal_id") or ""),
        pending_flip_attempts=int(data.get("pending_flip_attempts") or 0),
        pending_flip_row=pending_row if isinstance(pending_row, dict) else None,
    )


def save_runner_state(path: Path, state: RunnerState) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A restart must see either the prior reservation or the entire new cursor.
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(asdict(state), tmp, indent=2)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def paused(settings: Settings, state: RunnerState) -> bool:
    if settings.runner_state_path.with_name("STOP").exists():
        print("[runner] Emergency STOP active", file=sys.stderr)
        return True
    if state.pending_order is not None:
        print("[runner] Unresolved order. Reconcile before resuming.", file=sys.stderr)
        return True
    return False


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
    ) -> bool:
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
            quantity=quantity,
            limit_price=limit_price,
            stale_exempt=stale_exempt,
            logger=self.executor.logger,
            log_context=log_ctx,
        )
        if not result.ok:
            print(
                f"[runner] Rejected {side.value} {quantity} {symbol}: "
                f"{result.rejection_reason}",
                file=sys.stderr,
            )
            return False

        draft = self.executor.build_draft(
            alert=alert,
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            portfolio=portfolio,
            signal_id=signal_id,
            log_prepared=log_prepared,
        )

        if self.settings.auto_approve:
            if paused(self.settings, self.state):
                return False
            ref = str(uuid.uuid4())
            self.state.pending_order = {
                "ref_id": ref, "signal_id": signal_id, "symbol": symbol,
                "side": side.value, "quantity": quantity, "state": "unknown",
                "limit_price": str(limit_price),
            }
            save_runner_state(self.settings.runner_state_path, self.state)
            order = self.executor.submit_order(
                ref_id=ref,
                draft=draft,
                signal_id=signal_id,
                validation_result=result,
            )
            reported = order.raw.get("order", {}).get("cumulative_quantity")
            self.state.pending_order.update(
                order_id=order.order_id, state=order.state, cumulative_quantity=reported
            )
            if not (order.order_id and order.state.lower() == "filled"
                    and order.symbol == symbol and order.side == side
                    and order.quantity == quantity
                    and (reported is None or Decimal(str(reported)) == quantity)):
                save_runner_state(self.settings.runner_state_path, self.state)
                print(f"[runner] Order {ref} requires reconciliation ({order.state})",
                      file=sys.stderr)
                return False
            holdings = self.executor.broker.get_equity_positions(self.account_number)
            before = sum(p.quantity for p in positions if p.symbol.upper() == symbol)
            after = sum(p.quantity for p in holdings if p.symbol.upper() == symbol)
            expected = before + (quantity if side == Side.BUY else -quantity)
            if after != expected:
                save_runner_state(self.settings.runner_state_path, self.state)
                print("[runner] Fill conflicts with holdings. Reconcile before resuming.", file=sys.stderr)
                return False
            self.state.last_fill = dict(self.state.pending_order, confirmed_quantity=str(expected))
            # Clear on disk only together with the cursor or the owed FLIP leg.
            self.state.pending_order = None
            if is_new_entry:
                self.state.trades_opened_today += 1
            print(f"[runner] Executed {side.value} {quantity} {symbol} @ ${limit_price}")
            return True

        block = format_approval_block(draft, preview=True)
        print(block)
        print("[runner] AUTO_APPROVE is false; order prepared but not submitted.", file=sys.stderr)
        return False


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
        )
        session.refresh_daily_counter()
        return session

    def _clear_pending_flip(self) -> None:
        self.state.pending_flip_buy_symbol = ""
        self.state.pending_flip_signal_id = ""
        self.state.pending_flip_attempts = 0
        self.state.pending_flip_row = None

    def _record_pending_flip(
        self,
        *,
        buy_symbol: str,
        signal_id: str,
        row: dict,
    ) -> None:
        self.state.pending_flip_buy_symbol = buy_symbol
        self.state.pending_flip_signal_id = signal_id
        self.state.pending_flip_attempts = 0
        self.state.pending_flip_row = dict(row)
        save_runner_state(self.settings.runner_state_path, self.state)

    def process_row(
        self,
        row: dict,
        *,
        now_utc: Optional[datetime] = None,
        row_index: Optional[int] = None,
    ) -> bool:
        now_utc = now_utc or datetime.now(timezone.utc)
        if paused(self.settings, self.state):
            return False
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
            save_runner_state(self.settings.runner_state_path, self.state)
        session = self._new_session(now_utc)

        handled = self._dispatch_alert(
            session,
            alert,
            intent,
            signal_id,
            row,
            log_prepared=not is_retry,
        )
        # A preview never sends an order. Do not let unavailable quotes or a
        # rejected preview indefinitely hide newer rows in the worker.
        preview = not self.settings.auto_approve and self.settings.environment == "dry_run"
        if handled or (preview and row_index is not None and self.state.pending_order is None):
            self.state.last_fingerprint = fingerprint
            if row_index is not None:
                self.state.last_processed_count = row_index + 1
            self.state.inflight_fingerprint = ""
            self.state.inflight_signal_id = ""
            save_runner_state(self.settings.runner_state_path, self.state)
            return True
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
    ) -> bool:
        if intent.action == Action.NO_TRADE:
            print(f"[runner] CASH signal at {alert.timestamp_utc}; no orders.")
            return True

        if intent.action == Action.CLOSE_POSITION:
            return self._process_sell(
                session, alert, intent, signal_id, log_prepared=log_prepared
            )

        if intent.action == Action.OPEN_LONG:
            return self._process_buy(
                session,
                alert,
                intent,
                signal_id,
                symbol=intent.symbol or "",
                log_prepared=log_prepared,
            )

        if intent.action == Action.FLIP_TO:
            sell_symbol = intent.symbol or ""
            buy_symbol = intent.flip_to_symbol or ""

            sold = self._process_sell(
                session,
                alert,
                TradeIntent(action=Action.CLOSE_POSITION, symbol=sell_symbol),
                signal_id,
                log_prepared=log_prepared,
            )
            if not sold:
                if self.state.pending_order is not None:
                    return False
                # Sell may have completed on a prior poll while pending state was
                # lost. If we are flat (not holding either leg), resume the owed buy
                # instead of retrying a sell that would fail forever.
                portfolio, positions, _, _ = session.broker_context()
                if (
                    buy_symbol
                    and _position_qty(positions, sell_symbol) < 1
                    and _position_qty(positions, buy_symbol) < 1
                ):
                    print(
                        f"[runner] FLIP sell leg for {sell_symbol} already flat; "
                        f"resuming owed buy for {buy_symbol}.",
                        file=sys.stderr,
                    )
                    self._record_pending_flip(
                        buy_symbol=buy_symbol,
                        signal_id=signal_id,
                        row=row,
                    )
                    if self._complete_flip_buy(
                        session, alert, signal_id, log_prepared=log_prepared
                    ):
                        return True
                    print(
                        f"[runner] FLIP buy leg for {buy_symbol} pending, "
                        f"will retry next poll.",
                        file=sys.stderr,
                    )
                    return True
                return False

            # The sell leg is done and must never repeat. Record the owed buy leg so
            # it survives an async sell fill or a transient failure and is retried on
            # later polls instead of being silently dropped (which would strand the
            # account in cash). Persist before attempting the buy so a crash in the
            # buy path cannot lose the obligation.
            self._record_pending_flip(
                buy_symbol=buy_symbol,
                signal_id=signal_id,
                row=row,
            )

            if not self._complete_flip_buy(
                session, alert, signal_id, log_prepared=log_prepared
            ):
                print(
                    f"[runner] FLIP sell done; buy leg for "
                    f"{self.state.pending_flip_buy_symbol} pending, will retry next poll.",
                    file=sys.stderr,
                )
            # Sell handled regardless of buy outcome; buy retries via pending state.
            return True
        return False

    def _complete_flip_buy(
        self,
        session: TradingSession,
        alert: ParsedAlert,
        signal_id: str,
        *,
        log_prepared: bool = True,
    ) -> bool:
        """Attempt the owed FLIP buy leg. On success, clear the pending state."""

        buy_symbol = self.state.pending_flip_buy_symbol
        if not buy_symbol:
            return True

        portfolio, positions, daily, weekly = session.broker_context()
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
            stale_exempt=True,
            log_prepared=log_prepared,
        )
        if bought:
            self._clear_pending_flip()
            save_runner_state(self.settings.runner_state_path, self.state)
        return bought

    def resume_pending_flip(self, *, now_utc: Optional[datetime] = None) -> bool:
        """Retry a FLIP buy leg whose sell already executed on an earlier poll.

        Returns True only when the buy completes. Gives up (loudly) after
        ``MAX_FLIP_BUY_ATTEMPTS`` so a permanently-blocked buy cannot spin forever.
        """

        if paused(self.settings, self.state):
            return False
        buy_symbol = self.state.pending_flip_buy_symbol
        if not buy_symbol:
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
            save_runner_state(self.settings.runner_state_path, self.state)
            return False

        signal_id = self.state.pending_flip_signal_id or self.executor.ingest_signal(alert)
        session = self._new_session(now_utc)
        self.state.pending_flip_attempts += 1
        attempts = self.state.pending_flip_attempts

        bought = self._complete_flip_buy(
            session, alert, signal_id, log_prepared=False
        )
        if bought:
            print(f"[runner] Completed pending FLIP buy for {buy_symbol}.")
            return True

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

        save_runner_state(self.settings.runner_state_path, self.state)
        return False

    def _process_sell(
        self,
        session: TradingSession,
        alert: ParsedAlert,
        intent: TradeIntent,
        signal_id: str,
        *,
        log_prepared: bool = True,
    ) -> bool:
        portfolio, positions, daily, weekly = session.broker_context()
        symbol = intent.symbol or alert.symbol
        qty = _position_qty(positions, symbol)
        if qty < 1:
            print(f"[runner] No {symbol} position to sell.", file=sys.stderr)
            return False

        quotes = session.executor.broker.get_equity_quotes([symbol])
        quote = quotes.get(symbol.upper())
        if quote is None:
            print(f"[runner] No quote for {symbol}.", file=sys.stderr)
            return False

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
    ) -> bool:
        if portfolio is None or positions is None or daily_pnl_pct is None or weekly_pnl_pct is None:
            portfolio, positions, daily_pnl_pct, weekly_pnl_pct = session.broker_context()

        quotes = session.executor.broker.get_equity_quotes([symbol])
        quote = quotes.get(symbol.upper())
        if quote is None:
            print(f"[runner] No quote for {symbol}.", file=sys.stderr)
            return False

        limit_price = limit_price_for_side(quote, Side.BUY)
        qty = compute_share_quantity(
            account_value=portfolio.total_value,
            cash=portfolio.cash,
            limit_price=limit_price,
            stop_price=alert.stop_loss,
            max_position_pct=session.settings.max_position_pct,
            min_cash_pct=session.settings.min_cash_pct,
            max_risk_pct=session.settings.max_risk_pct,
        )
        if qty < 1:
            print(f"[runner] Sized quantity is 0 for {symbol}; skipping.", file=sys.stderr)
            return False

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
        )

    def run_once(self, *, now_utc: Optional[datetime] = None) -> bool:
        now_utc = now_utc or datetime.now(timezone.utc)
        # Finish any FLIP whose sell executed but whose buy leg is still owed before
        # looking at new rows, so a rotation always completes both legs.
        if paused(self.settings, self.state):
            return False
        resumed = self.resume_pending_flip(now_utc=now_utc)
        if self.state.pending_flip_buy_symbol:
            # Do not process newer journal rows until the owed buy completes or is
            # abandoned; otherwise a new signal could trade while still flat.
            return resumed
        rows = _load_journal_rows(self.settings.alerts_journal_path)
        if not rows:
            return resumed
        any_handled = resumed
        pending = pending_journal_entries(
            rows,
            self.state.last_fingerprint,
            self.state.last_processed_count,
        )
        for idx, row in pending:
            if self.process_row(row, now_utc=now_utc, row_index=idx):
                any_handled = True
            else:
                # Do not advance past a failed row; later rows must wait until this
                # one succeeds so they cannot orphan it when last_fingerprint moves.
                break
            if self.state.pending_flip_buy_symbol:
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
            except Exception as exc:  # noqa: BLE001
                self.state = load_runner_state(self.settings.runner_state_path)
                self.logger.log_error({"source": "runner"}, exc)
                print(f"[runner] Error: {exc}", file=sys.stderr)
            time.sleep(self.settings.poll_interval_seconds)


def _position_state_dict(settings: Settings) -> Optional[dict]:
    state_path = Path(settings.position_state_path)
    if not state_path.exists():
        return None
    return json.loads(state_path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    import argparse

    from .local_ops import explain_missing_journal, run_check_mcp, run_demo

    parser = argparse.ArgumentParser(description="Robinhood agentic trading runner")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--once",
        action="store_true",
        help="Process pending journal rows once and exit (default: poll forever).",
    )
    mode.add_argument(
        "--demo",
        action="store_true",
        help=(
            "Isolated offline mock-broker sample using fixtures and temporary state. "
            "Ignores inherited live flags and never places orders."
        ),
    )
    mode.add_argument(
        "--check-mcp",
        action="store_true",
        help=(
            "User-initiated read-only connectivity check against the official Robinhood "
            "MCP endpoint using env or login-helper cache auth. No orders; no secrets printed."
        ),
    )
    args = parser.parse_args(argv)

    if args.demo:
        return run_demo()
    if args.check_mcp:
        try:
            return run_check_mcp()
        except Exception:
            # Transport exceptions may contain private response data.
            print("[check-mcp] Failed. Check network and Robinhood sign-in.", file=sys.stderr)
            return 1

    settings = load_settings()
    if settings.environment != "dry_run" or settings.enable_real_mcp or settings.enable_real_mcp_orders:
        print("Dry-run only. Disable real MCP and live settings.", file=sys.stderr)
        return 2
    if not Path(settings.alerts_journal_path).exists():
        print(explain_missing_journal(settings), file=sys.stderr)
        return 2

    runner = AssistantRunner(settings)
    if args.once:
        runner.run_once()
    else:
        runner.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
