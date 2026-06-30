"""Shared pytest fixtures for the broker-assistant test suite."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from robinhood_agentic.audit_logger import AuditLogger
from robinhood_agentic.config import Settings, load_settings
from robinhood_agentic.broker.mock import MockRobinhoodClient
from robinhood_agentic.executor import Executor
from robinhood_agentic.models import PortfolioSnapshot, Position, Quote, Side
from robinhood_agentic.signals import parse_alert_row

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


@pytest.fixture(scope="session")
def journal_rows() -> dict:
    return json.loads((FIXTURES_DIR / "journal_rows.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def portfolio_snapshots() -> dict:
    return json.loads((FIXTURES_DIR / "portfolio_snapshots.json").read_text(encoding="utf-8"))


@pytest.fixture
def settings() -> Settings:
    # Explicit env so tests never depend on the developer's shell.
    return load_settings(
        {
            "TRADING_ENV": "dry_run",
            "MIN_CONFIDENCE_TO_TRADE": "62",
            "MAX_DAILY_LOSS_PCT": "0.02",
            "MAX_WEEKLY_LOSS_PCT": "0.05",
            "MAX_POSITION_PCT": "0.10",
            "MIN_CASH_PCT": "0.20",
            "MAX_RISK_PCT": "0.01",
            "ALLOWED_SYMBOLS": "TQQQ,SQQQ",
        }
    )


@pytest.fixture
def now_utc() -> datetime:
    # Same US/Eastern day as the 2026-06-30 fixture timestamps.
    return datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def portfolio() -> PortfolioSnapshot:
    return PortfolioSnapshot(
        total_value=Decimal("10000"),
        cash=Decimal("10000"),
        buying_power=Decimal("10000"),
    )


@pytest.fixture
def tqqq_quote() -> Quote:
    return Quote(
        symbol="TQQQ",
        bid_price=Decimal("71.95"),
        ask_price=Decimal("72.05"),
        last_trade_price=Decimal("72.00"),
    )


@pytest.fixture
def logger(tmp_path) -> AuditLogger:
    return AuditLogger(log_dir=tmp_path / "logs", run_id="test-run", environment="dry_run")


@pytest.fixture
def mock_broker(portfolio, tqqq_quote) -> MockRobinhoodClient:
    return MockRobinhoodClient(
        portfolio=portfolio,
        positions=[],
        quotes={"TQQQ": tqqq_quote},
        realized_pnl={"day": Decimal("0"), "week": Decimal("0")},
    )


@pytest.fixture
def executor(settings, mock_broker, logger) -> Executor:
    return Executor(
        settings=settings,
        broker=mock_broker,
        logger=logger,
        account_number="RH-AGENTIC-TEST",
    )


@pytest.fixture
def buy_alert(journal_rows):
    return parse_alert_row(journal_rows["buy_tqqq"])


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
