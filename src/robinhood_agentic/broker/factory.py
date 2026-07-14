"""Construct the active broker client from settings."""

from __future__ import annotations

from ..config import Settings
from .base import BrokerClient
from .mcp import McpBrokerClient
from .mcp_transport import McpTransport
from .mock import MockRobinhoodClient


def create_broker(
    settings: Settings,
    *,
    transport: McpTransport | None = None,
) -> BrokerClient:
    if settings.enable_real_mcp:
        return McpBrokerClient(settings, transport=transport)
    return MockRobinhoodClient()
