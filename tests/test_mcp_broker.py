"""McpBrokerClient with injectable transport."""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from types import SimpleNamespace

import pytest

from robinhood_agentic.broker.mcp import McpBrokerClient, RealMcpDisabledError
from robinhood_agentic.broker.mcp_transport import (
    CallableMcpTransport,
    HttpMcpTransport,
    McpTransportError,
    extract_tool_data,
)
from robinhood_agentic.config import load_settings
from robinhood_agentic.models import Side


def _portfolio_data():
    return {
        "total_value": "10000.00",
        "cash": "10000.00",
        "buying_power": {
            "buying_power": "10000.00",
            "unleveraged_buying_power": "10000.00",
            "display_currency": "USD",
        },
    }


def _live_realized_pnl(*, rate: str = "0", span: str = "day") -> dict:
    """Shape captured from live Robinhood MCP get_realized_pnl (equity)."""

    return {
        "account_number": "acct-1",
        "window": span,
        "display_currency": "USD",
        "data_points": [
            {
                "start_time": "2026-07-14T04:00:00Z",
                "end_time": "2026-07-14T15:33:58Z",
                "realized_gain": None,
                "rate_of_realized_gain": None,
                "number_of_trades": 0,
            }
        ],
        "total_returns": "0",
        "total_rate_of_return": rate,
    }


def _handler(name: str, arguments: dict):
    if name == "get_portfolio":
        return _portfolio_data()
    if name == "get_equity_positions":
        return {"positions": []}
    if name == "get_equity_quotes":
        symbol = arguments["symbols"][0]
        return {
            "results": [
                {
                    "quote": {
                        "symbol": symbol,
                        "bid_price": "71.95",
                        "ask_price": "72.05",
                        "last_trade_price": "72.00",
                    }
                }
            ]
        }
    if name == "get_realized_pnl":
        assert arguments.get("asset_classes") == ["equity"]
        return _live_realized_pnl(span=arguments.get("span", "day"))
    if name == "review_equity_order":
        return {
            "symbol": arguments["symbol"],
            "side": arguments["side"],
            "type": arguments["type"],
            "order_checks": {},
            "quote_data": {
                "symbol": arguments["symbol"],
                "bid_price": "71.95",
                "ask_price": "72.05",
                "last_trade_price": "72.00",
            },
            "market_data_disclosure": "mock",
        }
    if name == "place_equity_order":
        return {
            "order": {
                "id": "ord-1",
                "symbol": arguments["symbol"],
                "side": arguments["side"],
                "type": arguments["type"],
                "state": "queued",
                "quantity": arguments["quantity"],
                "price": arguments.get("limit_price"),
                "ref_id": arguments.get("ref_id"),
            }
        }
    if name == "get_equity_orders":
        return {
            "orders": [
                {
                    "order": {
                        "id": "ord-1",
                        "symbol": "TQQQ",
                        "side": "buy",
                        "state": "queued",
                        "quantity": "1",
                        "price": "72",
                        "ref_id": arguments.get("ref_id") or "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                    }
                }
            ]
        }
    raise AssertionError(f"unexpected tool {name}")


def test_mcp_client_uses_transport_for_reads():
    settings = load_settings({"ENABLE_REAL_MCP": "true"})
    transport = CallableMcpTransport(_handler)
    client = McpBrokerClient(settings, transport=transport)

    portfolio = client.get_portfolio("acct-1")
    assert portfolio.total_value == Decimal("10000.00")
    assert portfolio.buying_power == Decimal("10000.00")


def test_mcp_client_places_order_when_orders_enabled():
    settings = load_settings(
        {
            "TRADING_ENV": "live",
            "ENABLE_REAL_MCP": "true",
            "ENABLE_REAL_MCP_ORDERS": "true",
        }
    )
    transport = CallableMcpTransport(_handler)
    client = McpBrokerClient(settings, transport=transport)

    result = client.place_equity_order(
        account_number="acct-1",
        symbol="TQQQ",
        side=Side.BUY,
        order_type="limit",
        quantity=1,
        limit_price=Decimal("72"),
        ref_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    )
    assert result.order_id == "ord-1"
    assert transport.calls[-1][0] == "place_equity_order"
    assert transport.calls[-1][1]["ref_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def test_mcp_place_blocked_by_default():
    client = McpBrokerClient(load_settings({}), transport=CallableMcpTransport(_handler))
    with pytest.raises(RealMcpDisabledError):
        client.place_equity_order(
            account_number="x",
            symbol="TQQQ",
            side=Side.BUY,
            order_type="limit",
            quantity=1,
            limit_price=Decimal("72"),
        )


def test_mcp_realized_pnl_missing_return_field_raises():
    def handler(name: str, arguments: dict):
        if name == "get_realized_pnl":
            return {"span": arguments["span"], "unrelated": "0"}
        return _handler(name, arguments)

    client = McpBrokerClient(
        load_settings({"ENABLE_REAL_MCP": "true"}),
        transport=CallableMcpTransport(handler),
    )
    with pytest.raises(McpTransportError, match="missing a recognized rate-of-return field"):
        client.get_realized_pnl("acct-1", "day")


def test_mcp_realized_pnl_accepts_rate_of_return_alias():
    def handler(name: str, arguments: dict):
        if name == "get_realized_pnl":
            return {"rate_of_return": "-2.5"}
        return _handler(name, arguments)

    client = McpBrokerClient(
        load_settings({"ENABLE_REAL_MCP": "true"}),
        transport=CallableMcpTransport(handler),
    )
    window = client.get_realized_pnl("acct-1", "week")
    assert window.realized_pnl == Decimal("-0.025")


def test_mcp_realized_pnl_live_shape_percent_and_asset_classes():
    def handler(name: str, arguments: dict):
        if name == "get_realized_pnl":
            assert arguments == {
                "account_number": "acct-1",
                "span": "day",
                "asset_classes": ["equity"],
            }
            return _live_realized_pnl(rate="-2.5", span="day")
        return _handler(name, arguments)

    client = McpBrokerClient(
        load_settings({"ENABLE_REAL_MCP": "true"}),
        transport=CallableMcpTransport(handler),
    )
    window = client.get_realized_pnl("acct-1", "day")
    assert window.realized_pnl == Decimal("-0.025")


def test_extract_tool_data_unwraps_data_envelope():
    live = {"data": _live_realized_pnl(rate="-1.0"), "guide": "ignore"}
    assert extract_tool_data(live)["total_rate_of_return"] == "-1.0"


def test_extract_tool_data_parses_content_blocks():
    payload = {"data": _live_realized_pnl(rate="1.25")}
    result = SimpleNamespace(
        content=[SimpleNamespace(text=json.dumps(payload))],
        isError=False,
    )
    assert extract_tool_data(result)["total_rate_of_return"] == "1.25"


def test_extract_tool_data_rejects_unexpected_shape():
    with pytest.raises(McpTransportError, match="Unexpected MCP tool response"):
        extract_tool_data(SimpleNamespace(content=[]))


def test_http_mcp_transport_call_tool_uses_async_session(monkeypatch):
    """HttpMcpTransport opens a session, initializes, and unwraps tool data."""

    calls: list[tuple[str, dict]] = []

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def initialize(self):
            return None

        async def call_tool(self, name, arguments):
            calls.append((name, arguments))
            return SimpleNamespace(
                content=[
                    SimpleNamespace(
                        text=json.dumps({"data": _live_realized_pnl(rate="-2.5")})
                    )
                ],
                isError=False,
            )

    class _FakeStreams:
        async def __aenter__(self):
            return (object(), object(), None)

        async def __aexit__(self, *args):
            return False

    fake_mcp = SimpleNamespace(ClientSession=lambda *_a, **_k: _FakeSession())
    fake_http = SimpleNamespace(streamablehttp_client=lambda *_a, **_k: _FakeStreams())

    monkeypatch.setitem(sys.modules, "mcp", fake_mcp)
    monkeypatch.setitem(sys.modules, "mcp.client.streamable_http", fake_http)

    transport = HttpMcpTransport(
        "https://agent.robinhood.com/mcp/trading",
        headers={"Authorization": "Bearer test"},
    )
    data = transport.call_tool(
        "get_realized_pnl",
        {"account_number": "acct-1", "span": "day", "asset_classes": ["equity"]},
    )
    assert data["total_rate_of_return"] == "-2.5"
    assert calls == [
        (
            "get_realized_pnl",
            {"account_number": "acct-1", "span": "day", "asset_classes": ["equity"]},
        )
    ]
