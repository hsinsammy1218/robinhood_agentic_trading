"""Offline demo and user-initiated MCP connectivity helpers for the runner CLI.

``--demo`` is fully isolated (temp state, fixture journal, mock broker) and never
places orders — even when the process inherits live trading flags.

``--check-mcp`` is a user-initiated read-only probe of the official Robinhood MCP
endpoint. It resolves auth from env or the login helper cache into memory, never
prints secrets, and never places orders. Tests inject a fake transport so they
never contact the brokerage.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from .broker.mcp import McpBrokerClient
from .broker.mcp_transport import HttpMcpTransport, McpTransport
from .broker.mock import MockRobinhoodClient
from .config import Settings, load_settings
from .models import PortfolioSnapshot, Quote

OFFICIAL_MCP_URL = "https://agent.robinhood.com/mcp/trading"
REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPO_ROOT / "fixtures"
LOGIN_HELPER_PATH = REPO_ROOT / "scripts" / "robinhood_mcp_login.py"
DEFAULT_LOGIN_CACHE_PATH = REPO_ROOT / "scripts" / ".robinhood_mcp_oauth_cache.json"

# Fixture row + clock used by the offline demo (matches fixtures/journal_rows.json).
DEMO_JOURNAL_KEY = "buy_tqqq"
DEMO_NOW_UTC = datetime(2026, 6, 30, 20, 0, 0, tzinfo=timezone.utc)


def _load_login_helper():
    spec = importlib.util.spec_from_file_location(
        "robinhood_mcp_login_helper",
        LOGIN_HELPER_PATH,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load login helper at {LOGIN_HELPER_PATH}")
    module = importlib.util.module_from_spec(spec)
    # Reuse a stable module name so repeated checks do not re-exec forever.
    existing = sys.modules.get(spec.name)
    if existing is not None:
        return existing
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def resolve_mcp_authorization(
    *,
    env: Mapping[str, str] | None = None,
    cache_path: Path | None = None,
) -> str | None:
    """Resolve Authorization header via the login helper (env, then in-memory cache)."""

    helper = _load_login_helper()
    return helper.resolve_authorization_header(
        cache_path=cache_path or DEFAULT_LOGIN_CACHE_PATH,
        env=env,
    )


def normalize_official_mcp_url(url: str) -> str:
    """Accept only the official Robinhood MCP trading endpoint."""

    normalized = (url or "").strip().rstrip("/")
    if normalized != OFFICIAL_MCP_URL:
        raise ValueError(
            f"--check-mcp only allows the official endpoint ({OFFICIAL_MCP_URL}); "
            f"got {url!r}"
        )
    return normalized


def build_demo_settings(
    temp_root: Path,
    inherited_env: Mapping[str, str] | None = None,
) -> Settings:
    """Build dry-run settings that ignore inherited live / order latches."""

    source: dict[str, str] = {}
    # Force-safe overlays win over any inherited live flags or secrets.
    source.update(
        {
            "TRADING_ENV": "dry_run",
            "ENABLE_REAL_MCP": "false",
            "ENABLE_REAL_MCP_ORDERS": "false",
            "AUTO_APPROVE": "false",
            "LOG_BACKEND": "jsonl",
            "LOG_DIR": str(temp_root / "logs"),
            "RUNNER_STATE_PATH": str(temp_root / "runner_state.json"),
            "ALERTS_JOURNAL_PATH": str(temp_root / "alerts_journal.csv"),
            "POSITION_STATE_PATH": str(temp_root / "position_state.json"),
            "ROBINHOOD_MCP_AUTHORIZATION": "",
            "ROBINHOOD_ACCOUNT_NUMBER": "DEMO-OFFLINE",
        }
    )
    return load_settings(source)


def _load_fixture_journal_row(key: str = DEMO_JOURNAL_KEY) -> dict[str, str]:
    payload = json.loads((FIXTURES_DIR / "journal_rows.json").read_text(encoding="utf-8"))
    row = payload.get(key)
    if not isinstance(row, dict):
        raise RuntimeError(f"Fixture journal row {key!r} missing from {FIXTURES_DIR}")
    return {str(k): "" if v is None else str(v) for k, v in row.items()}


def _load_fixture_portfolio() -> PortfolioSnapshot:
    payload = json.loads((FIXTURES_DIR / "portfolio_snapshots.json").read_text(encoding="utf-8"))
    block = payload.get("standard") or {}
    return PortfolioSnapshot(
        total_value=Decimal(str(block.get("total_value", "10000"))),
        cash=Decimal(str(block.get("cash", "10000"))),
        buying_power=Decimal(str(block.get("buying_power", "10000"))),
    )


def _write_demo_journal(path: Path, row: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(row.keys()))
        writer.writeheader()
        writer.writerow(row)


def _run_demo_in(root: Path, inherited_env: Mapping[str, str] | None) -> int:
    from .runner import AssistantRunner

    settings = build_demo_settings(root, inherited_env)
    if (
        settings.is_live
        or settings.enable_real_mcp
        or settings.enable_real_mcp_orders
        or settings.auto_approve
    ):
        raise RuntimeError("demo safety overlays failed; refusing to continue")

    row = _load_fixture_journal_row()
    _write_demo_journal(settings.alerts_journal_path, row)

    broker = MockRobinhoodClient(
        portfolio=_load_fixture_portfolio(),
        quotes={
            "TQQQ": Quote(
                "TQQQ",
                Decimal("71.95"),
                Decimal("72.05"),
                Decimal("72.00"),
            )
        },
    )
    runner = AssistantRunner(settings)
    runner.broker = broker
    runner.executor.broker = broker

    print(
        "[demo] Isolated offline mock sample "
        f"(temp_state={root}, fixture={DEMO_JOURNAL_KEY})",
        file=sys.stderr,
    )
    print(
        "[demo] Live MCP/order latches forced off; AUTO_APPROVE=false — no orders.",
        file=sys.stderr,
    )
    handled = runner.process_row(row, now_utc=DEMO_NOW_UTC, row_index=0)
    order_calls = broker.call_count("place_equity_order")
    if order_calls:
        raise RuntimeError(f"demo placed {order_calls} order(s); expected zero submissions")
    print(
        f"[demo] Completed handled={handled} place_equity_order_calls={order_calls}",
        file=sys.stderr,
    )
    print(
        "[demo] OK — fixture signal processed on mock broker with temporary state; "
        "no orders submitted.",
    )
    return 0


def run_demo(
    *,
    inherited_env: Mapping[str, str] | None = None,
    temp_root: Path | None = None,
) -> int:
    """Run an isolated offline mock-broker sample. Never places orders."""

    if temp_root is not None:
        return _run_demo_in(Path(temp_root), inherited_env)
    with tempfile.TemporaryDirectory(prefix="robinhood-demo-") as tmp:
        return _run_demo_in(Path(tmp), inherited_env)


def summarize_readonly_probe(data: Any) -> dict[str, Any]:
    """Reduce a read-only MCP tool payload to non-sensitive counters."""

    if not isinstance(data, dict):
        return {"ok": True, "tool": "get_equity_quotes", "result_items": 0}
    results = data.get("results")
    count = len(results) if isinstance(results, list) else 0
    return {"ok": True, "tool": "get_equity_quotes", "result_items": count}


def probe_mcp_readonly(transport: McpTransport) -> dict[str, Any]:
    """Call a single read-only MCP tool; return a non-sensitive summary only."""

    data = transport.call_tool("get_equity_quotes", {"symbols": ["TQQQ"]})
    return summarize_readonly_probe(data)


def build_check_mcp_settings(
    *,
    authorization: str,
    mcp_url: str = OFFICIAL_MCP_URL,
    inherited_env: Mapping[str, str] | None = None,
) -> Settings:
    """Settings for a read-only MCP probe: reads allowed, orders hard-disabled."""

    source: dict[str, str] = dict(os.environ if inherited_env is None else inherited_env)
    source.update(
        {
            "TRADING_ENV": "dry_run",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "false",
            "AUTO_APPROVE": "false",
            "ROBINHOOD_MCP_URL": normalize_official_mcp_url(mcp_url),
            "ROBINHOOD_MCP_AUTHORIZATION": authorization,
            # Account unused for quote probe; keep blank rather than echoing secrets.
            "ROBINHOOD_ACCOUNT_NUMBER": "",
            "LOG_BACKEND": "jsonl",
        }
    )
    return load_settings(source)


def run_check_mcp(
    *,
    inherited_env: Mapping[str, str] | None = None,
    cache_path: Path | None = None,
    transport: McpTransport | None = None,
    mcp_url: str | None = None,
) -> int:
    """User-initiated read-only connectivity check against the official MCP URL.

    Does not place orders and does not print tokens, account numbers, or quote bodies.
    When ``transport`` is omitted, builds an HTTP transport (network). Tests must
    inject a fake transport to stay offline.
    """

    env = os.environ if inherited_env is None else inherited_env
    auth = resolve_mcp_authorization(env=env, cache_path=cache_path)
    if not auth:
        print(
            "[check-mcp] Not ready: set ROBINHOOD_MCP_AUTHORIZATION or run "
            "scripts/robinhood_mcp_login.py so a token is cached.",
            file=sys.stderr,
        )
        return 2

    # Inherited ROBINHOOD_MCP_URL cannot redirect this probe away from official.
    url = normalize_official_mcp_url(mcp_url or OFFICIAL_MCP_URL)
    settings = build_check_mcp_settings(
        authorization=auth,
        mcp_url=url,
        inherited_env=env,
    )
    if settings.enable_real_mcp_orders or settings.auto_approve or settings.is_live:
        raise RuntimeError("check-mcp safety overlays failed; refusing to continue")

    active_transport: McpTransport = transport or HttpMcpTransport(
        settings.mcp_url,
        headers={"Authorization": auth},
    )
    # Broker client enforces ENABLE_REAL_MCP_ORDERS=false; probe stays read-only.
    client = McpBrokerClient(settings, transport=active_transport)
    quotes = client.get_equity_quotes(["TQQQ"])
    summary = {
        "ok": True,
        "tool": "get_equity_quotes",
        "result_items": len(quotes),
    }
    # Keep quote objects out of printed output (prices are not required for connectivity).
    _ = quotes

    print(
        "[check-mcp] OK — official Robinhood MCP responded to a read-only probe "
        f"(tool={summary['tool']}, result_items={summary['result_items']})."
    )
    print("[check-mcp] No orders placed; secrets not printed.")
    return 0


def explain_missing_journal(settings: Settings | None = None) -> str:
    """Human-readable guidance when the alerts journal is missing locally."""

    path = (
        settings.alerts_journal_path
        if settings is not None
        else Path("../tqqq-sqqq-alerts/alerts_journal.csv")
    )
    return (
        "Local automation expects an alerts journal from the tqqq-sqqq-alerts signal "
        f"engine at {path}. That file is not shipped in this repo: clone/run the sibling "
        "tqqq-sqqq-alerts project (or init the vendor/tqqq-sqqq-alerts submodule on "
        "Render) so alerts_journal.csv and position_state.json exist, then point "
        "ALERTS_JOURNAL_PATH / POSITION_STATE_PATH at them. For an offline sample that "
        "does not need the journal, use: python -m robinhood_agentic --demo"
    )
