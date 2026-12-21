# robinhood_agentic_trading

Broker-assistant and risk-check layer for the [`tqqq-sqqq-alerts`](../tqqq-sqqq-alerts) signal engine.

The Python bot in `tqqq-sqqq-alerts` is the **strategy engine** and remains alert-only. This
project is the **broker-assistant**: it consumes the bot's BUY / SELL / FLIP / CASH signals,
validates them against hard risk rules, sizes positions, auto-approves when configured, and
records a production-grade audit trail.

## Public market data

Run from this checkout after installing requirements and initializing the pinned submodule.

```sh
git submodule update --init vendor/tqqq-sqqq-alerts
.venv/bin/python signal_engine/main.py --health-check --dry-run
```

This checks Yahoo Finance history and indicators without submitting orders.
Use this project's signal_engine/main.py entry point. Its configuration and entry
point are adapted from the pinned strategy at 0a4948c. Review both on upgrades.
The upstream standalone script has separate provider requirements.
One year of regular-session daily and hourly data is requested through yfinance.
Hourly bars are aggregated in UTC. Data can be delayed or unavailable, and
signals may differ from the previous feed. No market data API key is required.
The worker skips broker processing on signal errors.

## Render configuration

The worker forces dry-run settings even when inherited environment variables
enable live trading. Existing deployments require a separate rollout.

| Piece | Where |
|-------|--------|
| Runtime | Render worker `tqqq-agentic-trader` (`render.yaml`) — signal engine + broker-assistant in one loop |
| Durable state | Render disk `/var/data` — journal, position state, JSONL logs, `runner_state.json` |
| Audit trail | JSONL under `/var/data/dry_run/logs` plus Supabase via an insert-only database login |
| Trading mode | Mock broker, automatic approval off, Discord delivery off |

The CLI reads exported environment variables. It does not load .env automatically.
The login cache is local, unencrypted, and owner-only. Never share it. The read-only
check can use that cache. The trading CLI refuses real MCP settings.

## Allowed instruments

TQQQ, SQQQ, and cash only. No margin, options, crypto, futures, market orders, or any other ticker.

## Architecture

```
strategy -> alerts_journal.csv -> risk checks and sizing -> mock broker
    |                                  |
strategy_position.json             JSONL audit and runner_state.json
```

Both local and hosted previews use the in-memory mock broker. It starts without
quotes or holdings. A preview may skip a signal if it has no mock quote.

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

**Optional dual logging (disabled on the dry-run worker)** each event is written to JSONL on the Render disk
and inserted into Supabase `public.audit_events` (schema in `supabase/audit_events.sql`). RLS is
enabled with no public policies; the optional backend inserts with the **service role key**.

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
source .venv/bin/activate          # macOS / Linux
# .venv\Scripts\activate           # Windows
pip install -r requirements.txt
pip install -e .
cp .env.example .env               # keep TRADING_ENV=dry_run for local work
```

### Missing journal (local)

This repo does **not** ship `alerts_journal.csv`. The runner defaults to the sibling signal
engine path:

`ALERTS_JOURNAL_PATH=../tqqq-sqqq-alerts/alerts_journal.csv`
`POSITION_STATE_PATH=../tqqq-sqqq-alerts/position_state.json`

Locally you need either:

1. A checkout of [`tqqq-sqqq-alerts`](../tqqq-sqqq-alerts) next to this repo that has written
   those files, or
2. Explicit paths in `.env` pointing at a journal / position-state pair you control.

The `vendor/tqqq-sqqq-alerts` git submodule is for Render’s combined worker image; an empty
submodule directory is normal until `git submodule update --init` on deploy. Without a journal,
`python -m robinhood_agentic` / `--once` exits with setup guidance. Use `--demo` for an offline
fixture sample that does not need the sibling journal.

### Safe local commands

```bash
# Offline mock sample (temp state, fixture row, no orders — even if .env has live flags)
python -m robinhood_agentic --demo

# Renew an existing local grant without printing credentials
python scripts/robinhood_mcp_login.py --refresh

# Optional: obtain / cache MCP auth locally (does not print tokens by default)
python scripts/robinhood_mcp_login.py
python scripts/robinhood_mcp_login.py --check-ready

# User-initiated read-only MCP connectivity (official endpoint only; no orders; no secrets printed)
# Requires ROBINHOOD_MCP_AUTHORIZATION or a login-helper cache. Do not run this in CI.
python -m robinhood_agentic --check-mcp
```

## Running tests

```bash
.venv/bin/python -m pytest tests/ -v
```

Tests are offline (fixtures / mocks only). They do not start OAuth or contact Robinhood.

## Hosted audit setup

Apply `supabase/audit_events.sql` and the project-specific policy migration
`supabase/phase2.sql` once. Provision the writer password separately. Store
the transaction pooler URI only in the primary worker secret `DRY_AUDIT_DSN`.
The startup check records a dry-run event in both sinks before polling.
Never provision a broker token or Supabase service key for this worker.
Keep the duplicate worker suspended. Update the existing service on release.

## Dry-run worker and recovery

The worker starts one signal process and then one broker preview per cycle.
Run only one worker per state directory. The worker uses the pinned strategy
submodule. Its build fails if the pinned revision cannot be checked out.
The worker keeps all dry-run files under `/var/data/dry_run`.

- Create `/var/data/dry_run/logs/STOP` to pause the worker. Locally, put
  `STOP` beside `RUNNER_STATE_PATH`. The runner checks again before placement.
  This does not cancel any already submitted orders.
- Signal generation writes the journal before updating `strategy_position.json`.
  A write failure stops that cycle. Inspect the journal and strategy state
  together before restarting after a disk failure.
- The optional `confirmed_position.json` is an independent reconciliation input.
  A confirmed mock fill records the resulting quantity in `runner_state.json`
  under `last_fill`. Mock cash and holdings are process-local.
- Mock automation reserves a reference before submission. Only a matching
  full fill and consistent holdings count as execution. Any other result,
  including a timeout, cancellation or rejection, pauses further submissions.
  Inspect `pending_order`, the order audit and simulated holdings together.
  Keep the state file intact until reconciled. There is no automatic resubmission
  or live status polling. For a fresh simulation use a separate state directory
  and journal. Remove STOP only when ready to resume the preview.
- The CLI rejects real broker settings and the HTTP transport blocks order
  placement. The explicit read-only connectivity check remains separate.

The dry-run writer uses full TLS hostname verification with the
[Supabase production CA](https://supabase-downloads.s3-ap-southeast-1.amazonaws.com/prod/ssl/prod-ca-2021.crt)
bundled in the Python package. Review the CA before its April 2031 expiry.

## Phase 4 forward paper trading

If the initial snapshot was recorded at or after the next opening bell, all three
books stay in cash through that session. Its close generates the first eligible
instructions. The daily event records `skipped_late_start` for that session.

The primary Render worker runs an isolated daily simulator alongside the legacy preview loop. No broker transport is used. The launch snapshot is the most recent completed US session and contains no fills. Each portfolio begins with $100,000 simulated cash. The books use adjusted fractional units, 5 bp per side and no interest on idle cash.

- A uses the frozen Phase 3B daily strategy with TQQQ and SQQQ.
- B accepts only the TQQQ leg of the same signal.
- C spends 10% of starting capital including fees on QQQ on its first eligible open and holds it without rebalancing.

The worker checks every 15 minutes. One hour after the scheduled exchange close, it can process a complete Yahoo Finance session. The prior recorded instruction determines the simulated open fill. Today's ETF range determines any protective exits, stop first if both barriers are touched. Gap exits fill at the open. New trailing stops take effect the next session. No simulated intraday fills are reported until the session is finalized. Five years of daily history warm up the indicators only. Missing or misaligned recent sessions block progression. Late sessions are processed in order. Adjusted prices rebase quantities and thresholds for corporate actions.

Apply supabase/phase4.sql once before deployment. The existing restricted writer stores all three books as one dry-run event. In the Supabase SQL editor:

```sql
select session_date, portfolio, strategy, round(equity,2) as equity,
       round(pnl,2) as pnl, round(return_pct,3) as return_pct,
       round(max_dd_pct,3) as max_dd_pct, symbol, next_action
from public.paper_latest order by portfolio;

select session_date, portfolio, fill
from public.paper_daily cross join lateral jsonb_array_elements(fills) as fill
order by session_date desc, portfolio;
```

Use public.paper_daily for the full equity history. Its details JSON contains fees, units, stops, targets, realized gains, win counts and next weight. A paper_start row is a baseline. Performance begins with paper_close. Audit envelopes include the input bars and signal. The latest record should match the most recent finalized trading date, allowing an hour plus the polling interval.

Local ledger /var/data/dry_run/logs/paper_v1.sqlite3 is the authoritative checkpoint and outbox. Keep it across releases. Do not delete or initialize it again. Each day commits locally first. Failed deliveries retry under the same unique key. To pause, place STOP beside the ledger. Removing STOP permits catch-up, including missed sessions. If a disk is lost, restore its snapshot before resuming. Never run a second worker against this series.
