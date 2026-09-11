"""Settings loaded from the environment.

Values mirror the bot where applicable (for example MIN_CONFIDENCE_TO_TRADE=62). Nothing here
reads secrets; account numbers and tokens are supplied at call time, never defaulted.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

VALID_ENVIRONMENTS = ("dry_run", "paper", "live")

# Vendored watcher writes these files when run from the repo root without DATA_DIR.
_DEFAULT_JOURNAL = "vendor/tqqq-sqqq-alerts/alerts_journal.csv"
_DEFAULT_POSITION_STATE = "vendor/tqqq-sqqq-alerts/position_state.json"


class ConfigError(Exception):
    """Raised when an environment value cannot be parsed into a valid setting."""


def _to_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _to_decimal(value: str | None, default: Decimal) -> Decimal:
    if value is None or value.strip() == "":
        return default
    try:
        return Decimal(value.strip())
    except Exception as exc:  # noqa: BLE001 - surface a clear config error
        raise ConfigError(f"Expected a numeric value, got {value!r}") from exc


def _to_int(value: str | None, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ConfigError(f"Expected an integer, got {value!r}") from exc


@dataclass(frozen=True)
class Settings:
    """Resolved runtime configuration for the broker-assistant."""

    environment: str = "dry_run"
    log_dir: Path = Path("./logs")
    enable_real_mcp: bool = False
    enable_real_mcp_orders: bool = False
    auto_approve: bool = False
    poll_interval_seconds: int = 30
    account_number: str = ""
    mcp_url: str = "https://agent.robinhood.com/mcp/trading"
    robinhood_mcp_authorization: str = ""
    runner_state_path: Path = Path("./logs/runner_state.json")
    log_backend: str = "jsonl"
    supabase_url: str = ""
    supabase_service_role_key: str = ""
    alerts_journal_path: Path = Path(_DEFAULT_JOURNAL)
    position_state_path: Path = Path(_DEFAULT_POSITION_STATE)
    min_confidence_to_trade: int = 62
    max_daily_loss_pct: Decimal = Decimal("0.02")
    max_weekly_loss_pct: Decimal = Decimal("0.05")
    max_position_pct: Decimal = Decimal("0.10")
    min_cash_pct: Decimal = Decimal("0.20")
    max_risk_pct: Decimal = Decimal("0.01")
    # Same default as vendor/tqqq-sqqq-alerts STOP_LOSS_PCT. Applied to the live
    # ETF limit for executable long stops; not a QQQ→ETF dollar conversion.
    stop_loss_pct: Decimal = Decimal("0.08")
    allowed_symbols: tuple[str, ...] = ("TQQQ", "SQQQ")
    order_reconcile_max_polls: int = 20

    def __post_init__(self) -> None:
        if self.environment not in VALID_ENVIRONMENTS:
            raise ConfigError(
                f"TRADING_ENV must be one of {VALID_ENVIRONMENTS}, got {self.environment!r}"
            )
        if self.stop_loss_pct <= 0 or self.stop_loss_pct >= 1:
            raise ConfigError(
                f"STOP_LOSS_PCT must be between 0 and 1 exclusive, got {self.stop_loss_pct!r}"
            )

    @property
    def is_live(self) -> bool:
        return self.environment == "live"

    @property
    def automation_enabled(self) -> bool:
        return self.auto_approve and self.is_live and self.enable_real_mcp_orders


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """Build a :class:`Settings` from a mapping (defaults to ``os.environ``)."""

    source = os.environ if env is None else env

    allowed_raw = source.get("ALLOWED_SYMBOLS", "TQQQ,SQQQ")
    allowed = tuple(s.strip().upper() for s in allowed_raw.split(",") if s.strip())

    return Settings(
        environment=(source.get("TRADING_ENV") or "dry_run").strip().lower(),
        log_dir=Path(source.get("LOG_DIR") or "./logs"),
        enable_real_mcp=_to_bool(source.get("ENABLE_REAL_MCP"), False),
        enable_real_mcp_orders=_to_bool(source.get("ENABLE_REAL_MCP_ORDERS"), False),
        auto_approve=_to_bool(source.get("AUTO_APPROVE"), False),
        poll_interval_seconds=_to_int(source.get("POLL_INTERVAL_SECONDS"), 30),
        account_number=(source.get("ROBINHOOD_ACCOUNT_NUMBER") or "").strip(),
        mcp_url=(source.get("ROBINHOOD_MCP_URL") or "https://agent.robinhood.com/mcp/trading").strip(),
        robinhood_mcp_authorization=(source.get("ROBINHOOD_MCP_AUTHORIZATION") or "").strip(),
        runner_state_path=Path(source.get("RUNNER_STATE_PATH") or "./logs/runner_state.json"),
        log_backend=(source.get("LOG_BACKEND") or "jsonl").strip().lower(),
        supabase_url=(source.get("SUPABASE_URL") or "").strip(),
        supabase_service_role_key=(source.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip(),
        alerts_journal_path=Path(source.get("ALERTS_JOURNAL_PATH") or _DEFAULT_JOURNAL),
        position_state_path=Path(source.get("POSITION_STATE_PATH") or _DEFAULT_POSITION_STATE),
        min_confidence_to_trade=_to_int(source.get("MIN_CONFIDENCE_TO_TRADE"), 62),
        max_daily_loss_pct=_to_decimal(source.get("MAX_DAILY_LOSS_PCT"), Decimal("0.02")),
        max_weekly_loss_pct=_to_decimal(source.get("MAX_WEEKLY_LOSS_PCT"), Decimal("0.05")),
        max_position_pct=_to_decimal(source.get("MAX_POSITION_PCT"), Decimal("0.10")),
        min_cash_pct=_to_decimal(source.get("MIN_CASH_PCT"), Decimal("0.20")),
        max_risk_pct=_to_decimal(source.get("MAX_RISK_PCT"), Decimal("0.01")),
        stop_loss_pct=_to_decimal(source.get("STOP_LOSS_PCT"), Decimal("0.08")),
        allowed_symbols=allowed or ("TQQQ", "SQQQ"),
        order_reconcile_max_polls=_to_int(source.get("ORDER_RECONCILE_MAX_POLLS"), 20),
    )
