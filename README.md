# robinhood_agentic_trading

Broker-assistant and risk-check layer for the [`tqqq-sqqq-alerts`](../tqqq-sqqq-alerts) signal engine.

The Python bot in `tqqq-sqqq-alerts` is the **strategy engine** and remains alert-only. This
project is the **broker-assistant**: it consumes the bot's BUY / SELL / FLIP / CASH signals,
validates them against hard risk rules, sizes positions, auto-approves when configured, and
records a production-grade audit trail.

## Current status

**Deployed and running** as a Render Background Worker with durable state on a persistent disk
and audit events mirrored to Supabase.

| Piece | Where |
|-------|--------|
| Runtime | Render worker `tqqq-agentic-trader` (`render.yaml`) — signal engine + broker-assistant in one loop |
| Durable state | Render disk `/var/data` — journal, position state, JSONL logs, `runner_state.json` |
| Audit trail | `LOG_BACKEND=dual` — local JSONL on disk **and** Supabase `audit_events` |
| Trading mode | Live latches set in `render.yaml` (`TRADING_ENV=live`, MCP orders enabled, `AUTO_APPROVE=true`) |

Secrets (`ROBINHOOD_*`, `SUPABASE_*`, market-data keys) live in the Render dashboard only. Local
defaults remain dry-run / mock broker until you override them in `.env`.

## Allowed instruments

TQQQ, SQQQ, and cash only. No margin, options, crypto, futures, market orders, or any other ticker.

## Architecture

```
tqqq-sqqq-alerts (signals)  ->  robinhood_agentic (validate + size + approve + log)  ->  Robinhood MCP
        |                                   |                                              |
  alerts_journal.csv                  audit_logger.py  ->  /var/data/logs/*.jsonl     (live on Render)
  position_state.json                                      + Supabase audit_events
```

Locally, the default broker is `MockRobinhoodClient` (in-memory, no network). On Render, live
latches enable `McpBrokerClient`.

## Package layout

- `src/robinhood_agentic/config.py` — settings loaded from environment.
- `src/robinhood_agentic/models.py` — dataclasses (`ParsedAlert`, `TradeIntent`, `OrderDraft`, ...).
- `src/robinhood_agentic/audit_logger.py` — audit trail (JSONL / Supabase / dual).
- `src/robinhood_agentic/log_backend.py` — JSONL and Supabase persistence backends.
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

**Production (`LOG_BACKEND=dual` on Render):** each event is written to JSONL on the Render disk
and inserted into Supabase `public.audit_events` (schema in `supabase/audit_events.sql`). RLS is
enabled with no public policies; the Render worker inserts with the **service role key**.

**Local default (`LOG_BACKEND=jsonl`):** append-only JSONL under `LOG_DIR` (default `./logs`):

| File | Contents |
|------|----------|
| `signals.jsonl` | Every ingested signal |
| `risk_checks.jsonl` | Every risk check and rejection (with `rejection_reason`) |
| `approvals.jsonl` | Approval requests and user responses |
| `orders.jsonl` | Prepared, submitted, and broker-result events |
| `errors.jsonl` | Exceptions with traceback |
| `daily_summary.jsonl` | End-of-run rollups |

Secrets (tokens, API keys, account numbers, personal identifiers) are redacted before write. If a
log write fails, the logger becomes unhealthy and live order submission is blocked. In `dual`
mode JSONL is written first; if Supabase then fails, the stores can diverge until the event is
re-persisted, but the logger marks itself unhealthy and live orders are blocked.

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

## Deployed infrastructure (Render + Supabase)

Production runs as a **single Render Background Worker** that hosts *both* bots. Cron jobs are
not usable here: they cannot attach a persistent disk, and disks cannot be shared between
services — so the audit log and `runner_state` dedup fingerprint would be lost every run.

**Layout**

- Signal engine (`tqqq-sqqq-alerts`) is vendored under `vendor/tqqq-sqqq-alerts`.
- `render_start.sh` loops: run the signal engine once (`--market-hours-only`), then
  `python -m robinhood_agentic --once`.
- `render.yaml` — worker, 1 GB disk at `/var/data`, live trading env, `LOG_BACKEND=dual`.
- Supabase — `audit_events` table (see `supabase/audit_events.sql`); `SUPABASE_URL` and
  `SUPABASE_SERVICE_ROLE_KEY` set as Render secrets.

**Market data providers** (signal engine, via `MARKET_DATA_PROVIDER`):

| Value | Real-time? | When to use |
|-------|------------|-------------|
| `alpaca` + `ALPACA_DATA_FEED=sip` (Render default) | Yes (~$99) | Cheapest real-time option from the comparison page |
| `polygon` (Stocks Advanced) | Yes (~$199) | Alternative real-time aggregates + websockets |
| `klickanalytics` | Plan-dependent | Existing CLI; tight monthly quota under a 60s poll |
| `yahoo` | No (delayed) | Only with `MARKET_DATA_REALTIME=false` |

`MARKET_DATA_REALTIME=true` (default) rejects delayed backends. Comparison source: [realtime stock data APIs](https://www.timestored.com/data/realtime-stock-data-apis).

**Dashboard secrets** (do not commit): `ROBINHOOD_ACCOUNT_NUMBER`,
`ROBINHOOD_MCP_AUTHORIZATION`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`,
`ALPACA_API_KEY` / `ALPACA_API_SECRET` (for real-time default), optional
`POLYGON_API_KEY` / `KLICKANALYTICS_CLI_API_KEY`, optional
`DISCORD_WEBHOOK_URL` / `GITHUB_TOKEN`.

**Ops notes**

- Paid Render tier (worker + disk). `autoDeploy` is off so pushes do not redeploy live infra.
- Live + `AUTO_APPROVE=true` means fully automated real orders when risk checks pass.
- Refresh MCP auth with `scripts/robinhood_mcp_login.py` and update the Render secret when the
  Bearer token expires.
- Signal-engine updates: `git submodule update --remote vendor/tqqq-sqqq-alerts`.
- After changing `MARKET_DATA_PROVIDER` on Render, manually deploy (autoDeploy is off).
## Local checklist before testing live paths

1. All test modules pass: `pytest tests/ -v`.
2. Audit logger is healthy (`LOG_DIR` writable; Supabase env set if using `dual` / `supabase`).
3. Live latches: `TRADING_ENV=live`, `ENABLE_REAL_MCP=true`, `ENABLE_REAL_MCP_ORDERS=true`.
4. With `AUTO_APPROVE=false`, every order still needs an explicit `APPROVE` reply in chat.
