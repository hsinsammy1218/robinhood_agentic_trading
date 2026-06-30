"""Broker-assistant and risk-check layer for the tqqq-sqqq-alerts signal engine.

This package consumes BUY / SELL / FLIP / CASH signals produced by the alert bot, validates them
against hard risk rules, sizes positions, enforces an explicit approval gate, and writes a
production-grade audit trail. Real Robinhood MCP order placement is gated behind environment
latches and is disabled by default.
"""

__version__ = "0.1.0"
