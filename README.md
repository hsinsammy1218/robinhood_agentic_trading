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

Set `LOG_BACKEND=supabase` or `dual` to also insert events into Supabase `audit_events` (see
`supabase/audit_events.sql`). Use the **service role key** on the server only; enable RLS on the
table with no public policies. In `dual` mode JSONL is written first; if Supabase then fails, the
stores can diverge until the event is re-persisted, but the logger marks itself unhealthy and live
orders are blocked.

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

## Full automation

The runner watches ``alerts_journal.csv`` and auto-executes when risk checks pass.

```bash
# 1. Copy and edit environment
cp .env.example .env

# 2. Install (includes MCP HTTP client)
pip install -r requirements.txt
pip install -e .

# 3. Verify tests
pytest tests/ -v

# 4. Dry-run automation against the mock broker (safe)
AUTO_APPROVE=true TRADING_ENV=dry_run python -m robinhood_agentic --once

# 5. Live automation (real money — triple latch)
#    Set in .env:
#      TRADING_ENV=live
#      ENABLE_REAL_MCP=true
#      ENABLE_REAL_MCP_ORDERS=true
#      AUTO_APPROVE=true
#      ROBINHOOD_ACCOUNT_NUMBER=<your agentic account>
#      ROBINHOOD_MCP_AUTHORIZATION=Bearer <token>   # required outside Cursor
python -m robinhood_agentic
```

Poll interval defaults to 30 seconds (`POLL_INTERVAL_SECONDS`). State is tracked in
``logs/runner_state.json`` so each journal row is processed once.

**Important:** ``AUTO_APPROVE=true`` skips the manual ``APPROVE`` chat step. Risk rules still
apply, but there is no human confirmation per order. Only enable this when you accept fully
automated execution.

## Deploying to Render

Render runs this as a **single Background Worker** that hosts *both* bots. Cron
jobs are not usable here: Render cron jobs cannot attach a persistent disk, and
disks cannot be shared between services — so the append-only audit log and the
`runner_state` dedup fingerprint would be lost on every run. A worker with a
disk is the only shape that preserves state.

**Layout**

- The signal engine (`tqqq-sqqq-alerts`) is vendored as a git submodule under
  `vendor/tqqq-sqqq-alerts`.
- `render_start.sh` loops: run the signal engine once (`--market-hours-only`, so
  it self-skips when the market is closed) to refresh `alerts_journal.csv`, then
  run `python -m robinhood_agentic --once` to validate/size/execute the latest
  row.
- `render.yaml` declares the worker, a 1 GB persistent disk at `/var/data`, and
  all env vars. Every stateful path (journal, position state, logs,
  `runner_state.json`) lives on the disk so it survives deploys/restarts.

**Steps**

1. Push this repo (with the submodule) to GitHub.
2. In Render: **New → Blueprint**, select this repo. It reads `render.yaml`.
3. Fill in the `sync: false` secrets in the dashboard:
   - `ROBINHOOD_ACCOUNT_NUMBER`, `ROBINHOOD_MCP_AUTHORIZATION` (Bearer token)
   - `KLICKANALYTICS_CLI_API_KEY` (signal engine market data), `DISCORD_WEBHOOK_URL` (optional)
   - `GITHUB_TOKEN` if `tqqq_sqqq_alerts` is **private** (read-only PAT); otherwise make that repo public and omit the token.
4. Deploy. It starts in **`dry_run`** against the mock broker. Watch the logs for
   a full cycle (signal → risk check → prepared order).
5. To go live, flip the four `TODO-LIVE` env vars in `render.yaml` (or the
   dashboard): `TRADING_ENV=live`, `ENABLE_REAL_MCP=true`,
   `ENABLE_REAL_MCP_ORDERS=true`, `AUTO_APPROVE=true`.

**Caveats**

- Requires a paid Render tier (worker + persistent disk).
- `AUTO_APPROVE=true` + live latches = fully automated real orders, no per-order
  human approval.
- The `ROBINHOOD_MCP_AUTHORIZATION` Bearer token must stay valid; if it expires,
  live orders fail until you rotate it in the dashboard.
- Confirm `klickanalytics-cli` works from Render's IPs (no allowlist/quota surprises).
- To pull signal-engine updates later: `git submodule update --remote vendor/tqqq-sqqq-alerts`.

## Checklist before enabling live trading

1. All test modules pass locally and in CI.
2. `logs/` is writable and the audit-logger health check passes.
3. Set `TRADING_ENV=live` (default is `dry_run`).
4. Set both `ENABLE_REAL_MCP=true` and `ENABLE_REAL_MCP_ORDERS=true`.
5. Every order still requires an explicit `APPROVE` reply in chat. The bot alert is never, on its
   own, approval to trade.
