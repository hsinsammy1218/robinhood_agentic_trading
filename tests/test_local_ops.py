"""Offline tests for --demo / --check-mcp local ops (no brokerage contact)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from robinhood_agentic.broker.mcp_transport import CallableMcpTransport
from robinhood_agentic.local_ops import (
    OFFICIAL_MCP_URL,
    build_check_mcp_settings,
    build_demo_settings,
    explain_missing_journal,
    normalize_official_mcp_url,
    probe_mcp_readonly,
    run_check_mcp,
    run_demo,
    summarize_readonly_probe,
)
from robinhood_agentic.runner import main


def test_demo_settings_ignore_inherited_live_flags(tmp_path):
    settings = build_demo_settings(
        tmp_path,
        {
            "TRADING_ENV": "live",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "true",
            "AUTO_APPROVE": "true",
            "ROBINHOOD_MCP_AUTHORIZATION": "Bearer fake-should-be-cleared",
            "ROBINHOOD_ACCOUNT_NUMBER": "real-looking-acct",
        },
    )
    assert settings.environment == "dry_run"
    assert settings.enable_real_mcp is False
    assert settings.enable_real_mcp_orders is False
    assert settings.auto_approve is False
    assert settings.robinhood_mcp_authorization == ""
    assert settings.account_number == "DEMO-OFFLINE"
    assert settings.alerts_journal_path.parent == tmp_path
    assert settings.runner_state_path.parent == tmp_path


def test_run_demo_offline_no_orders_with_live_env(tmp_path, capsys):
    code = run_demo(
        inherited_env={
            "TRADING_ENV": "live",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "true",
            "AUTO_APPROVE": "true",
            "ROBINHOOD_MCP_AUTHORIZATION": "Bearer fake-live-token-should-not-leak",
        },
        temp_root=tmp_path,
    )
    assert code == 0
    captured = capsys.readouterr()
    blob = captured.out + captured.err
    assert "no orders" in blob.lower()
    assert "fake-live-token-should-not-leak" not in blob
    assert (tmp_path / "alerts_journal.csv").exists()
    assert (tmp_path / "runner_state.json").exists()


def test_main_demo_flag(monkeypatch, capsys):
    # Ensure main --demo stays offline and ignores live env.
    monkeypatch.setenv("TRADING_ENV", "live")
    monkeypatch.setenv("ENABLE_REAL_MCP", "true")
    monkeypatch.setenv("ENABLE_REAL_MCP_ORDERS", "true")
    monkeypatch.setenv("AUTO_APPROVE", "true")
    monkeypatch.setenv("ROBINHOOD_MCP_AUTHORIZATION", "Bearer fake-main-demo-token")

    assert main(["--demo"]) == 0
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "fake-main-demo-token" not in text
    assert "OK" in text or "no orders" in text.lower()


def test_normalize_official_mcp_url_accepts_only_official():
    assert normalize_official_mcp_url(OFFICIAL_MCP_URL) == OFFICIAL_MCP_URL
    assert normalize_official_mcp_url(OFFICIAL_MCP_URL + "/") == OFFICIAL_MCP_URL
    with pytest.raises(ValueError, match="official endpoint"):
        normalize_official_mcp_url("https://evil.example/mcp")


def test_check_mcp_settings_force_orders_off():
    settings = build_check_mcp_settings(
        authorization="Bearer fake-check-token",
        inherited_env={
            "TRADING_ENV": "live",
            "ENABLE_REAL_MCP_ORDERS": "true",
            "AUTO_APPROVE": "true",
        },
    )
    assert settings.environment == "dry_run"
    assert settings.enable_real_mcp is True
    assert settings.enable_real_mcp_orders is False
    assert settings.auto_approve is False
    assert settings.mcp_url == OFFICIAL_MCP_URL


def test_summarize_readonly_probe_strips_payload():
    summary = summarize_readonly_probe(
        {
            "results": [
                {
                    "quote": {
                        "symbol": "TQQQ",
                        "bid_price": "71.95",
                        "ask_price": "72.05",
                        "last_trade_price": "72.00",
                    }
                }
            ]
        }
    )
    blob = json.dumps(summary)
    assert summary["ok"] is True
    assert summary["result_items"] == 1
    assert "71.95" not in blob
    assert "TQQQ" not in blob


def test_probe_mcp_readonly_uses_quotes_tool_only():
    calls: list[tuple[str, dict]] = []

    def handler(name: str, arguments: dict):
        calls.append((name, arguments))
        assert name == "get_equity_quotes"
        return {"results": [{"quote": {"symbol": "TQQQ", "bid_price": "1", "ask_price": "1", "last_trade_price": "1"}}]}

    transport = CallableMcpTransport(handler)
    summary = probe_mcp_readonly(transport)
    assert summary["result_items"] == 1
    assert calls == [("get_equity_quotes", {"symbols": ["TQQQ"]})]


def test_run_check_mcp_with_fake_transport_env_auth(tmp_path, capsys):
    def handler(name: str, arguments: dict):
        assert name == "get_equity_quotes"
        return {
            "results": [
                {
                    "quote": {
                        "symbol": "TQQQ",
                        "bid_price": "71.95",
                        "ask_price": "72.05",
                        "last_trade_price": "72.00",
                    }
                }
            ]
        }

    transport = CallableMcpTransport(handler)
    code = run_check_mcp(
        inherited_env={
            "ROBINHOOD_MCP_AUTHORIZATION": "Bearer fake-env-token-for-check-mcp",
            "ROBINHOOD_MCP_URL": "https://evil.example/should-be-ignored",
            "ENABLE_REAL_MCP_ORDERS": "true",
            "AUTO_APPROVE": "true",
            "TRADING_ENV": "live",
        },
        cache_path=tmp_path / "absent-cache.json",
        transport=transport,
    )
    assert code == 0
    captured = capsys.readouterr()
    blob = captured.out + captured.err
    assert "OK" in blob
    assert "No orders" in blob
    assert "fake-env-token-for-check-mcp" not in blob
    assert "71.95" not in blob
    assert "evil.example" not in blob
    assert transport.calls and transport.calls[0][0] == "get_equity_quotes"
    assert not any(name.startswith("place_") or "order" in name for name, _ in transport.calls)


def test_run_check_mcp_auth_from_login_cache(tmp_path, capsys):
    from robinhood_agentic.local_ops import _load_login_helper

    helper = _load_login_helper()
    cache = tmp_path / "oauth-cache.json"
    helper.write_secure_json(
        cache,
        {
            "tokens": {
                "access_token": "fake-cache-access-token-jjjjjjjjjjjjjjjjjjjjjjjj",
                "token_type": "Bearer",
                "expires_in": 120,
            }
        },
    )

    def handler(name: str, arguments: dict):
        return {"results": [{"quote": {"symbol": "TQQQ", "bid_price": "1", "ask_price": "1", "last_trade_price": "1"}}]}

    code = run_check_mcp(
        inherited_env={},
        cache_path=cache,
        transport=CallableMcpTransport(handler),
    )
    assert code == 0
    blob = capsys.readouterr().out
    assert "fake-cache-access-token-" not in blob


def test_run_check_mcp_missing_auth(tmp_path, capsys):
    code = run_check_mcp(
        inherited_env={},
        cache_path=tmp_path / "nope.json",
        transport=CallableMcpTransport(lambda n, a: {}),
    )
    assert code == 2
    assert "Not ready" in capsys.readouterr().err


def test_run_check_mcp_rejects_non_official_url(tmp_path):
    with pytest.raises(ValueError, match="official endpoint"):
        run_check_mcp(
            inherited_env={"ROBINHOOD_MCP_AUTHORIZATION": "Bearer fake"},
            cache_path=tmp_path / "nope.json",
            transport=CallableMcpTransport(lambda n, a: {"results": []}),
            mcp_url="https://example.invalid/mcp",
        )


def test_main_missing_journal_explains_setup(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "missing_alerts_journal.csv"
    monkeypatch.setenv("ALERTS_JOURNAL_PATH", str(missing))
    monkeypatch.setenv("TRADING_ENV", "dry_run")
    monkeypatch.setenv("ENABLE_REAL_MCP", "false")
    monkeypatch.setenv("ENABLE_REAL_MCP_ORDERS", "false")
    monkeypatch.setenv("AUTO_APPROVE", "false")
    assert main(["--once"]) == 2
    err = capsys.readouterr().err
    assert "alerts journal" in err.lower() or "tqqq-sqqq-alerts" in err
    assert "--demo" in err


def test_explain_missing_journal_mentions_demo():
    text = explain_missing_journal()
    assert "ALERTS_JOURNAL_PATH" in text
    assert "--demo" in text


def test_check_cli_hides_transport_errors(monkeypatch, capsys):
    from robinhood_agentic.runner import main

    def fail():
        raise RuntimeError("Bearer FAKE_SECRET")

    monkeypatch.setattr("robinhood_agentic.local_ops.run_check_mcp", fail)
    assert main(["--check-mcp"]) == 1
    out = capsys.readouterr()
    assert "Failed" in out.err
    assert "FAKE_SECRET" not in out.err + out.out
