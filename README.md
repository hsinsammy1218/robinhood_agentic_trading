# robinhood_agentic_trading

Broker-assistant and risk-check layer for the [`tqqq-sqqq-alerts`](../tqqq-sqqq-alerts) signal engine.

The Python bot in `tqqq-sqqq-alerts` is the **strategy engine** and remains alert-only. This
project is the **broker-assistant**: it consumes the bot's BUY / SELL / FLIP / CASH signals,
validates them against hard risk rules, sizes positions, enforces an explicit approval gate, and
records a production-grade audit trail. Real Robinhood MCP order placement is **disabled by
default** and stays disabled until logging and the full test suite pass and the operator flips the
environment latches.

## Allowed instruments

TQQQ, SQQQ, and cash only. No margin, options, crypto, futures, market orders, or any other ticker.

## Architecture

```
tqqq-sqqq-alerts (signals)  ->  robinhood_agentic (validate + size + approve + log)  ->  broker
        |                                   |                                              |
  alerts_journal.csv                  audit_logger.py  ->  logs/*.jsonl            MockRobinhoodClient (default)
  position_state.json                                                              McpBrokerClient (gated)
```

The assistant always talks to an injected `BrokerClient`. The default is `MockRobinhoodClient`
(in-memory, no network). `McpBrokerClient` raises unless the real-MCP latches are explicitly
enabled.

## Package layout

- `src/robinhood_agentic/config.py` — settings loaded from environment.
- `src/robinhood_agentic/models.py` — dataclasses (`ParsedAlert`, `TradeIntent`, `OrderDraft`, ...).
- `src/robinhood_agentic/audit_logger.py` — append-only JSONL audit trail.
- `src/robinhood_agentic/redaction.py` — strips secrets before writing logs.
- `src/robinhood_agentic/run_context.py` — `run_id` / `signal_id` / environment helpers.
- `src/robinhood_agentic/signals.py` — parse journal rows into signals and trade intents.
- `src/robinhood_agentic/freshness.py` — same-day (US/Eastern) staleness check.
- `src/robinhood_agentic/position_state.py` — reconcile bot memory vs broker holdings.
- `src/robinhood_agentic/risk.py` — the hard risk rules.
- `src/robinhood_agentic/sizing.py` — min-of-three position sizing.
- `src/robinhood_agentic/approval.py` — approval block + APPROVE-only gate.
- `src/robinhood_agentic/executor.py` — orchestration; every step emits audit events.
- `src/robinhood_agentic/broker/` — broker protocol, mock client, gated MCP client.

## Audit logs

Append-only JSONL, one event per line, under `LOG_DIR` (default `./logs`):

| File | Contents |
|------|----------|
| `signals.jsonl` | Every ingested signal |
| `risk_checks.jsonl` | Every risk check and rejection (with `rejection_reason`) |
| `approvals.jsonl` | Approval requests and user responses |
| `orders.jsonl` | Prepared, submitted, and broker-result events |
| `errors.jsonl` | Exceptions with traceback |
| `daily_summary.jsonl` | End-of-run rollups |

Secrets (tokens, API keys, account numbers, personal identifiers) are redacted before write. If a
log write fails, the logger becomes unhealthy and live order submission is blocked.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate     # Windows
pip install -r requirements.txt
pip install -e .
```

## Running tests

```bash
pytest tests/ -v
```

## Checklist before enabling live trading

1. All test modules pass locally and in CI.
2. `logs/` is writable and the audit-logger health check passes.
3. Set `TRADING_ENV=live` (default is `dry_run`).
4. Set both `ENABLE_REAL_MCP=true` and `ENABLE_REAL_MCP_ORDERS=true`.
5. Every order still requires an explicit `APPROVE` reply in chat. The bot alert is never, on its
   own, approval to trade.
