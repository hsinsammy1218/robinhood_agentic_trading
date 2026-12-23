# AGENTS.md

## Cursor Cloud specific instructions

This is a pure-Python broker-assistant (`robinhood_agentic`) that consumes trading
signals, runs hard risk checks, sizes positions, and records an audit trail. It is
**mock-first**: tests and local/dry-run execution need no secrets or network.

### Environment

- Dependencies are installed into a virtualenv at `.venv` (the startup update script
  creates it and installs `requirements.txt` + the editable package). Use
  `.venv/bin/python` and `.venv/bin/pytest`, or activate with `source .venv/bin/activate`.
- Python 3.11+ is required (`pyproject.toml`); the VM uses system Python 3.12. The
  `python3.12-venv` system package is required to create the venv and is baked into the
  VM snapshot (not the update script).

### Test / lint / run

- Tests: `.venv/bin/pytest tests/ -v` (117 tests, all mock-based, run in well under a
  second). This is exactly what CI runs (`.github/workflows/ci.yml`).
- Lint: there is **no** linter configured (no ruff/flake8/black/mypy, no pre-commit
  hooks). CI is tests only. Do not invent a lint step.
- Run (dry-run, safe): `python -m robinhood_agentic --once` reads `ALERTS_JOURNAL_PATH`
  (a signal-engine CSV) and processes the latest row. In `dry_run` the broker is
  `MockRobinhoodClient`. Configure via env vars / `.env` (see `.env.example`).

### Non-obvious gotchas

- The bare CLI's default `MockRobinhoodClient()` is seeded with **no quotes**, so
  `python -m robinhood_agentic --once` will log `No quote for <symbol>` and skip the
  buy leg even for a valid, fresh BUY row. That is expected locally — production uses
  the live MCP broker for market data. To exercise a full trade end-to-end offline,
  drive `AssistantRunner`/`Executor` with a `MockRobinhoodClient` seeded with a
  `PortfolioSnapshot` and `Quote` (see `tests/conftest.py` fixtures and
  `tests/test_runner.py::test_runner_auto_executes_buy_on_mock`).
- BUY/FLIP-buy rows are rejected as stale unless the alert timestamp is the **same
  US/Eastern day** as "now" (`freshness.py`). When hand-crafting a journal for a live
  dry-run, use a current timestamp. SELL/exit legs are stale-exempt.
- The runner dedups processed rows via `RUNNER_STATE_PATH` (`runner_state.json`).
  Re-running against an unchanged journal is a deliberate no-op; delete that state file
  to reprocess a row.
- Live trading is triple-latched (`TRADING_ENV=live` + `ENABLE_REAL_MCP=true` +
  `ENABLE_REAL_MCP_ORDERS=true` + `AUTO_APPROVE=true` + account/MCP secrets). Never
  enable these in the cloud VM; keep everything in `dry_run` with the mock broker.

### Optional / out of scope for local dev

- The vendored signal engine at `vendor/tqqq-sqqq-alerts` is a git submodule and is
  **empty** in a fresh checkout. It is only needed for the Render worker loop
  (`render_start.sh`) and requires market-data API keys (`KLICKANALYTICS_CLI_API_KEY`).
  The broker-assistant, its tests, and dry-run execution do not need it.
- `LOG_BACKEND=supabase|dual` and the Render/Supabase deployment (`render.yaml`,
  `supabase/audit_events.sql`) require secrets and are not part of local dev; the
  default `LOG_BACKEND=jsonl` writes audit events under `LOG_DIR`.
