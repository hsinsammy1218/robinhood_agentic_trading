"""Executable ETF stops: journal QQQ levels are never used for sizing."""

from __future__ import annotations

from decimal import Decimal

import pytest

from robinhood_agentic.config import ConfigError, load_settings
from robinhood_agentic.etf_stops import long_stop_from_pct, resolve_executable_long_stop
from robinhood_agentic.signals import parse_alert_row
from robinhood_agentic.sizing import InvalidStopError, compute_share_quantity


def test_pct_stop_is_below_long_etf_limit():
    stop = long_stop_from_pct(Decimal("72.05"), Decimal("0.08"))
    assert stop == Decimal("72.05") * Decimal("0.92")
    assert stop < Decimal("72.05")


def test_pct_stop_applies_to_sqqq_as_a_long_share():
    # SQQQ is still a long ETF purchase; the stop is below the SQQQ limit.
    stop = long_stop_from_pct(Decimal("20.20"), Decimal("0.08"))
    assert stop < Decimal("20.20")
    assert stop == Decimal("20.20") * Decimal("0.92")


def test_invalid_pct_is_rejected():
    with pytest.raises(InvalidStopError, match="between 0 and 1"):
        long_stop_from_pct(Decimal("72"), Decimal("0"))
    with pytest.raises(InvalidStopError, match="between 0 and 1"):
        long_stop_from_pct(Decimal("72"), Decimal("1"))


def test_explicit_etf_stop_wins_when_valid():
    stop = resolve_executable_long_stop(
        limit_price=Decimal("72"),
        journal_etf_stop=Decimal("60"),
        stop_loss_pct=Decimal("0.08"),
    )
    assert stop == Decimal("60")


def test_invalid_explicit_etf_stop_does_not_fall_back_to_pct():
    with pytest.raises(InvalidStopError, match="not below long entry"):
        resolve_executable_long_stop(
            limit_price=Decimal("72"),
            journal_etf_stop=Decimal("480"),
            stop_loss_pct=Decimal("0.08"),
        )


def test_qqq_journal_stop_is_not_an_etf_stop(journal_rows):
    alert = parse_alert_row(journal_rows["buy_sqqq"])
    assert alert.signal_stop_price == Decimal("21.80")
    assert alert.etf_stop_price is None
    # Inverted SQQQ journal stop must not be usable as an ETF long stop.
    with pytest.raises(InvalidStopError):
        compute_share_quantity(
            account_value=Decimal("10000"),
            cash=Decimal("10000"),
            limit_price=Decimal("20.20"),
            stop_price=alert.signal_stop_price,
        )


def test_optional_journal_etf_stop_column(journal_rows):
    row = dict(journal_rows["buy_tqqq"])
    row["etf_stop_price"] = "66.00"
    alert = parse_alert_row(row)
    assert alert.etf_stop_price == Decimal("66.00")
    assert alert.signal_stop_price == Decimal("66.9264")


def test_default_paths_point_at_vendored_watcher():
    settings = load_settings({"TRADING_ENV": "dry_run"})
    assert settings.alerts_journal_path.as_posix() == "vendor/tqqq-sqqq-alerts/alerts_journal.csv"
    assert settings.position_state_path.as_posix() == "vendor/tqqq-sqqq-alerts/position_state.json"
    assert settings.stop_loss_pct == Decimal("0.08")


def test_invalid_stop_loss_pct_fails_at_config_load():
    with pytest.raises(ConfigError, match="STOP_LOSS_PCT"):
        load_settings({"TRADING_ENV": "dry_run", "STOP_LOSS_PCT": "0"})
    with pytest.raises(ConfigError, match="STOP_LOSS_PCT"):
        load_settings({"TRADING_ENV": "live", "STOP_LOSS_PCT": "1.5"})
