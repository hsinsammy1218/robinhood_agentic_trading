"""Real Robinhood MCP broker client - gated and disabled by default.

This client is a hard safety latch. With default settings every method raises
:class:`RealMcpDisabledError`. Read-only methods require ``ENABLE_REAL_MCP=true``; placing an order
additionally requires ``ENABLE_REAL_MCP_ORDERS=true`` (a double latch).

The actual MCP transport (Cursor's ``CallMcpTool``) is intentionally not wired here. When the
latches are enabled, methods raise ``NotImplementedError`` to make clear that a deliberate
integration step is still required before any real order can be placed.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

from ..config import Settings
from ..models import (
    OrderResult,
    PnLWindow,
    PortfolioSnapshot,
    Position,
    Quote,
    ReviewResult,
    Side,
)


class RealMcpDisabledError(RuntimeError):
    """Raised when a real MCP call is attempted while the latches are disabled."""


class McpBrokerClient:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _require_read(self) -> None:
        if not self._settings.enable_real_mcp:
            raise RealMcpDisabledError(
                "Real Robinhood MCP is disabled. Set ENABLE_REAL_MCP=true to enable read access."
            )

    def _require_orders(self) -> None:
        self._require_read()
        if not self._settings.enable_real_mcp_orders:
            raise RealMcpDisabledError(
                "Real MCP order placement is disabled. Set ENABLE_REAL_MCP_ORDERS=true to enable it."
            )

    def get_portfolio(self, account_number: str) -> PortfolioSnapshot:
        self._require_read()
        raise NotImplementedError("MCP transport is not wired in this phase.")

    def get_equity_positions(self, account_number: str) -> list[Position]:
        self._require_read()
        raise NotImplementedError("MCP transport is not wired in this phase.")

    def get_equity_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        self._require_read()
        raise NotImplementedError("MCP transport is not wired in this phase.")

    def get_realized_pnl(self, account_number: str, span: str) -> PnLWindow:
        self._require_read()
        raise NotImplementedError("MCP transport is not wired in this phase.")

    def review_equity_order(
        self,
        account_number: str,
        symbol: str,
        side: Side,
        order_type: str,
        quantity: int,
        limit_price: Decimal,
    ) -> ReviewResult:
        self._require_read()
        raise NotImplementedError("MCP transport is not wired in this phase.")

    def place_equity_order(
        self,
        account_number: str,
        symbol: str,
        side: Side,
        order_type: str,
        quantity: int,
        limit_price: Decimal,
        ref_id: Optional[str] = None,
    ) -> OrderResult:
        self._require_orders()
        raise NotImplementedError("MCP transport is not wired in this phase.")
