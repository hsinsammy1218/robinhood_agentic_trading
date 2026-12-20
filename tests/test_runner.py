"""Automated runner: journal polling and auto-execution."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from robinhood_agentic.config import load_settings
from robinhood_agentic.models import PortfolioSnapshot, Position, Quote
from robinhood_agentic.runner import (
    AssistantRunner,
    alert_fingerprint,
    pending_journal_entries,
    rows_to_process,
    validate_runner_settings,
)
from robinhood_agentic.broker.mock import MockRobinhoodClient
from robinhood_agentic.audit_logger import ORDERS_LOG
from conftest import read_jsonl


def _write_journal(path: Path, row: dict) -> None:
    fieldnames = list(row.keys())
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerow(row)


def _append_journal_row(path: Path, row: dict) -> None:
    fieldnames = list(row.keys())
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writerow(row)


def _write_journal_rows(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    fieldnames = list(rows[0].keys())
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _runner_with_broker(tmp_path, journal, broker, extra_env=None) -> AssistantRunner:
    env = {
        "TRADING_ENV": "dry_run",
        "AUTO_APPROVE": "true",
        "ALERTS_JOURNAL_PATH": str(journal),
        "LOG_DIR": str(tmp_path / "logs"),
        "RUNNER_STATE_PATH": str(tmp_path / "runner_state.json"),
    }
    if extra_env:
        env.update(extra_env)
    settings = load_settings(env)
    runner = AssistantRunner(settings)
    runner.broker = broker
    runner.executor.broker = broker
    return runner


def test_runner_auto_executes_buy_on_mock(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal(journal, row)

    settings = load_settings(
        {
            "TRADING_ENV": "dry_run",
            "AUTO_APPROVE": "true",
            "ALERTS_JOURNAL_PATH": str(journal),
            "LOG_DIR": str(tmp_path / "logs"),
            "RUNNER_STATE_PATH": str(tmp_path / "runner_state.json"),
        }
    )
    broker = MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        quotes={
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
        },
    )
    runner = AssistantRunner(settings)
    runner.broker = broker
    runner.executor.broker = broker

    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert runner.process_row(row, now_utc=now)
    assert broker.call_count("place_equity_order") == 1

    state = json.loads((tmp_path / "runner_state.json").read_text(encoding="utf-8"))
    assert state["last_fingerprint"] == alert_fingerprint(row)

    # Same row again should be skipped.
    assert not runner.process_row(row, now_utc=now)
    assert broker.call_count("place_equity_order") == 1


def test_flip_resumes_pending_buy_on_next_poll(tmp_path, journal_rows):
    """Sell leg done + pending state: buy retries via resume_pending_flip."""
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["flip_to_sqqq"]
    _write_journal(journal, row)

    broker = MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        positions=[],
        quotes={
            "SQQQ": Quote("SQQQ", Decimal("20.10"), Decimal("20.20"), Decimal("20.15")),
        },
    )
    runner = _runner_with_broker(tmp_path, journal, broker)
    runner.state.pending_flip_buy_symbol = "SQQQ"
    runner.state.pending_flip_signal_id = "sig-flip-1"
    runner.state.pending_flip_row = dict(row)
    runner.state.last_fingerprint = alert_fingerprint(row)

    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert runner.resume_pending_flip(now_utc=now)
    assert broker.call_count("place_equity_order") == 1
    assert runner.state.pending_flip_buy_symbol == ""


def test_flip_recovers_when_sell_already_done(tmp_path, journal_rows):
    """Stranded flat account after a lost pending state still completes the buy."""
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["flip_to_sqqq"]
    _write_journal(journal, row)

    broker = MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        positions=[],
        quotes={
            "SQQQ": Quote("SQQQ", Decimal("20.10"), Decimal("20.20"), Decimal("20.15")),
        },
    )
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert runner.process_row(row, now_utc=now)
    assert broker.call_count("place_equity_order") == 1
    placed = [call for name, call in broker.calls if name == "place_equity_order"]
    assert placed[0]["side"].value == "buy"
    assert placed[0]["symbol"] == "SQQQ"


class _FlakyQuoteBroker(MockRobinhoodClient):
    """Returns no SQQQ quote on the first request, then succeeds."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._sqqq_quote_attempts = 0

    def get_equity_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        if any(s.upper() == "SQQQ" for s in symbols) and self._sqqq_quote_attempts == 0:
            self._sqqq_quote_attempts += 1
            self._record("get_equity_quotes", symbols=symbols)
            return {}
        return super().get_equity_quotes(symbols)


def _write_position_state(path: Path, symbol: str) -> None:
    path.write_text(
        json.dumps({"symbol": symbol, "entry_price": "70", "last_signal": "BUY"}),
        encoding="utf-8",
    )


def test_flip_buy_retries_after_transient_failure(tmp_path, journal_rows):
    """Sell succeeds on poll 1; buy fails (no quote); poll 2 resumes the owed buy."""
    journal = tmp_path / "alerts_journal.csv"
    position_state = tmp_path / "position_state.json"
    row = journal_rows["flip_to_sqqq"]
    _write_journal(journal, row)
    _write_position_state(position_state, "TQQQ")

    broker = _FlakyQuoteBroker(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        positions=[Position("TQQQ", Decimal("12"), average_buy_price=Decimal("70"))],
        quotes={
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
            "SQQQ": Quote("SQQQ", Decimal("20.10"), Decimal("20.20"), Decimal("20.15")),
        },
    )
    runner = _runner_with_broker(
        tmp_path,
        journal,
        broker,
        extra_env={"POSITION_STATE_PATH": str(position_state)},
    )
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert runner.process_row(row, now_utc=now)
    assert broker.call_count("place_equity_order") == 1  # sell only
    assert runner.state.pending_flip_buy_symbol == "SQQQ"

    assert runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 2  # sell + buy
    assert runner.state.pending_flip_buy_symbol == ""


def test_run_once_skips_new_rows_while_flip_buy_pending(tmp_path, journal_rows):
    """A newer journal row must not trade until the owed FLIP buy finishes."""
    journal = tmp_path / "alerts_journal.csv"
    flip_row = journal_rows["flip_to_sqqq"]
    buy_row = journal_rows["buy_tqqq"]
    _write_journal(journal, flip_row)

    broker = MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        positions=[],
        quotes={
            "SQQQ": Quote("SQQQ", Decimal("20.10"), Decimal("20.20"), Decimal("20.15")),
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
        },
    )
    runner = _runner_with_broker(tmp_path, journal, broker)
    runner.state.pending_flip_buy_symbol = "SQQQ"
    runner.state.pending_flip_row = dict(flip_row)

    # Append a newer BUY row to the journal.
    with journal.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(buy_row.keys()))
        writer.writerow(buy_row)

    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    runner.run_once(now_utc=now)
    # Only the owed SQQQ buy; the newer TQQQ BUY row is ignored.
    assert broker.call_count("place_equity_order") == 1
    placed = [call for name, call in broker.calls if name == "place_equity_order"]
    assert placed[0]["symbol"] == "SQQQ"


def test_rows_to_process_first_run_only_latest(journal_rows):
    rows = [journal_rows["buy_tqqq"], journal_rows["buy_sqqq"]]
    assert rows_to_process(rows, "") == [rows[-1]]


def test_rows_to_process_returns_all_new_rows_since_last(journal_rows):
    rows = [journal_rows["buy_tqqq"], journal_rows["cash_holding"], journal_rows["buy_sqqq"]]
    last = alert_fingerprint(rows[0])
    assert rows_to_process(rows, last, last_processed_count=1) == [rows[1], rows[2]]


def test_pending_entries_keeps_rows_between_duplicate_fingerprints(journal_rows):
    first = journal_rows["buy_tqqq"]
    middle = journal_rows["cash_holding"]
    duplicate = dict(first)  # identical fingerprint to first
    rows = [first, middle, duplicate]
    pending = pending_journal_entries(rows, alert_fingerprint(first), last_processed_count=1)
    assert [row for _, row in pending] == [middle, duplicate]
    assert [idx for idx, _ in pending] == [1, 2]


def test_failed_middle_row_is_retried_before_later_rows(tmp_path, journal_rows):
    """A failed row must not be orphaned when a later row would otherwise succeed."""
    journal = tmp_path / "alerts_journal.csv"
    first = journal_rows["cash_holding"]
    middle = journal_rows["buy_tqqq"]
    later = dict(journal_rows["cash_holding"])
    later["timestamp_utc"] = "2026-06-30T17:12:00Z"
    later["notes"] = "Still holding cash after retry."
    _write_journal(journal, first)

    broker = MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        quotes={},  # TQQQ missing until the retry poll
    )
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert runner.run_once(now_utc=now)
    assert runner.state.last_fingerprint == alert_fingerprint(first)
    assert runner.state.last_processed_count == 1

    _write_journal_rows(journal, [first, middle, later])
    assert not runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 0
    assert runner.state.last_fingerprint == alert_fingerprint(first)
    assert runner.state.last_processed_count == 1
    assert runner.state.inflight_fingerprint == alert_fingerprint(middle)

    broker._quotes["TQQQ"] = Quote(
        "TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")
    )
    assert runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 1
    assert runner.state.last_fingerprint == alert_fingerprint(later)
    assert runner.state.last_processed_count == 3


def test_run_once_processes_two_new_rows_in_one_poll(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    first = journal_rows["buy_tqqq"]
    second = journal_rows["cash_holding"]
    third = dict(second)
    third["timestamp_utc"] = "2026-06-30T17:12:00Z"
    third["notes"] = "Still holding cash."
    _write_journal(journal, first)

    broker = MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        quotes={
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
        },
    )
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    assert runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 1

    _write_journal_rows(journal, [first, second, third])
    assert runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 1
    assert runner.state.last_fingerprint == alert_fingerprint(third)


def test_run_once_processes_multiple_appended_rows(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    first = journal_rows["buy_tqqq"]
    second = journal_rows["cash_holding"]
    _write_journal(journal, first)

    broker = MockRobinhoodClient(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        quotes={
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
        },
    )
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 1

    _append_journal_row(journal, second)
    assert runner.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 1
    assert runner.state.last_fingerprint == alert_fingerprint(second)


class _FlakyBuyQuoteBroker(MockRobinhoodClient):
    """Returns no TQQQ quote on the first buy attempt, then succeeds."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._tqqq_quote_attempts = 0

    def get_equity_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        if any(s.upper() == "TQQQ" for s in symbols) and self._tqqq_quote_attempts == 0:
            self._tqqq_quote_attempts += 1
            self._record("get_equity_quotes", symbols=symbols)
            return {}
        return super().get_equity_quotes(symbols)


def test_retry_reuses_signal_without_duplicate_log(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal(journal, row)

    broker = _FlakyBuyQuoteBroker(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        quotes={
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
        },
    )
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)

    assert not runner.process_row(row, now_utc=now)
    signals_path = tmp_path / "logs" / "signals.jsonl"
    assert len(read_jsonl(signals_path)) == 1

    assert runner.process_row(row, now_utc=now)
    assert broker.call_count("place_equity_order") == 1
    assert len(read_jsonl(signals_path)) == 1


def test_retry_does_not_duplicate_order_prepared(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    row = journal_rows["buy_tqqq"]
    _write_journal(journal, row)

    class _FlakyPlaceBroker(MockRobinhoodClient):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self._fail_place = True

        def place_equity_order(
            self,
            account_number: str,
            symbol: str,
            side,
            order_type: str,
            quantity: int,
            limit_price: Decimal,
            ref_id=None,
        ):
            if self._fail_place:
                self._fail_place = False
                self._record(
                    "place_equity_order",
                    account_number=account_number,
                    symbol=symbol,
                    side=side,
                    order_type=order_type,
                    quantity=quantity,
                    limit_price=limit_price,
                    ref_id=ref_id,
                )
                raise RuntimeError("transient place failure")
            return super().place_equity_order(
                account_number=account_number,
                symbol=symbol,
                side=side,
                order_type=order_type,
                quantity=quantity,
                limit_price=limit_price,
                ref_id=ref_id,
            )

    broker = _FlakyPlaceBroker(
        portfolio=PortfolioSnapshot(
            total_value=Decimal("10000"),
            cash=Decimal("10000"),
            buying_power=Decimal("10000"),
        ),
        quotes={
            "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72.00")),
        },
    )
    runner = _runner_with_broker(tmp_path, journal, broker)
    now = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)
    orders_path = tmp_path / "logs" / ORDERS_LOG

    with pytest.raises(RuntimeError, match="transient place failure"):
        runner.process_row(row, now_utc=now)
    prepared = [
        e for e in read_jsonl(orders_path) if e["event_type"] == "order_prepared"
    ]
    assert len(prepared) == 1
    assert runner.state.inflight_fingerprint == alert_fingerprint(row)

    ref = runner.state.pending_order["ref_id"]
    assert not runner.process_row(row, now_utc=now)
    restarted = _runner_with_broker(tmp_path, journal, broker)
    assert restarted.state.pending_order["ref_id"] == ref
    assert not restarted.run_once(now_utc=now)
    assert broker.call_count("place_equity_order") == 1


def test_missing_journal_is_noop(tmp_path):
    journal = tmp_path / "missing_journal.csv"
    settings = load_settings(
        {
            "TRADING_ENV": "dry_run",
            "AUTO_APPROVE": "true",
            "ALERTS_JOURNAL_PATH": str(journal),
            "LOG_DIR": str(tmp_path / "logs"),
            "RUNNER_STATE_PATH": str(tmp_path / "runner_state.json"),
        }
    )
    runner = AssistantRunner(settings)
    assert not runner.run_once()


def test_validate_runner_settings_requires_mcp_auth():
    settings = load_settings(
        {
            "TRADING_ENV": "live",
            "AUTO_APPROVE": "true",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "true",
            "ROBINHOOD_ACCOUNT_NUMBER": "123456",
        }
    )
    with pytest.raises(RuntimeError, match="ROBINHOOD_MCP_AUTHORIZATION"):
        validate_runner_settings(settings)


@pytest.fixture
def order_case(tmp_path, journal_rows):
    journal = tmp_path / "alerts_journal.csv"
    _write_journal(journal, journal_rows["buy_tqqq"])
    broker = MockRobinhoodClient(quotes={
        "TQQQ": Quote("TQQQ", Decimal("71.95"), Decimal("72.05"), Decimal("72"))
    })
    now = datetime(2026, 6, 30, 20, tzinfo=timezone.utc)
    return _runner_with_broker(tmp_path, journal, broker), broker, journal, now


@pytest.mark.parametrize("status", [
    "queued", "partially_filled", "rejected", "cancelled", "unknown", "short_fill", "inconsistent_holdings",
])
def test_unconfirmed_order_pauses_across_restart(order_case, tmp_path, monkeypatch, status):
    from robinhood_agentic.models import OrderResult

    runner, broker, journal, now = order_case
    calls = []

    def place(**kwargs):
        calls.append(kwargs["ref_id"])
        saved = json.loads(runner.settings.runner_state_path.read_text())
        assert saved["pending_order"]["ref_id"] == calls[0]
        return OrderResult("id", "TQQQ", kwargs["side"],
                           kwargs["quantity"] - int(status == "short_fill"),
                           kwargs["limit_price"], "filled" if status in {"short_fill", "inconsistent_holdings"} else status)

    monkeypatch.setattr(broker, "place_equity_order", place)
    assert not runner.run_once(now_utc=now)
    restarted = _runner_with_broker(tmp_path, journal, broker)
    assert not restarted.run_once(now_utc=now)
    assert calls == [restarted.state.pending_order["ref_id"]]
    assert restarted.state.trades_opened_today == restarted.state.last_processed_count == 0


def test_stop_before_poll(order_case, tmp_path):
    runner, broker, journal, now = order_case
    (tmp_path / "STOP").touch()
    assert not runner.run_once(now_utc=now)
    assert not broker.call_count("place_equity_order")
    assert not runner.settings.runner_state_path.exists()


def test_crash_before_submit(order_case, tmp_path, monkeypatch):
    runner, broker, journal, now = order_case

    def crash(**kwargs):
        raise SystemExit()

    monkeypatch.setattr(runner.executor, "submit_order", crash)
    with pytest.raises(SystemExit):
        runner.run_once(now_utc=now)
    restarted = _runner_with_broker(tmp_path, journal, broker)
    assert restarted.state.pending_order["ref_id"]
    assert not restarted.run_once(now_utc=now)
    assert not broker.call_count("place_equity_order")


def test_cursor_write_failure_after_fill(order_case, tmp_path, monkeypatch):
    import robinhood_agentic.runner as module

    runner, broker, journal, now = order_case
    save = module.save_runner_state

    def fail_commit(path, state):
        if state.last_processed_count:
            raise OSError("disk full")
        save(path, state)

    monkeypatch.setattr(module, "save_runner_state", fail_commit)
    with pytest.raises(OSError, match="disk full"):
        runner.run_once(now_utc=now)
    restarted = _runner_with_broker(tmp_path, journal, broker)
    assert not restarted.run_once(now_utc=now)
    assert restarted.state.last_processed_count == 0
    assert broker.call_count("place_equity_order") == 1


def test_network_submission_disabled():
    from robinhood_agentic.broker.mcp_transport import HttpMcpTransport, McpTransportError
    with pytest.raises(McpTransportError, match="disabled"):
        HttpMcpTransport("https://example.invalid").call_tool("place_equity_order", {})
