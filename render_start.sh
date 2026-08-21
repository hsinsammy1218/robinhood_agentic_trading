#!/usr/bin/env bash
#
# Render Background Worker entrypoint (Option A: one worker runs BOTH bots).
#
# Each cycle:
#   1. Signal engine (vendored tqqq-sqqq-alerts) runs once and refreshes the
#      shared alerts_journal.csv. It self-skips on weekends / outside the US
#      equity session because of --market-hours-only.
#   2. The broker-assistant processes the latest journal row once: risk checks,
#      sizing, and (when AUTO_APPROVE=true + live latches) order submission.
#
# All durable state (journal, position_state, audit logs, runner_state) lives on
# the mounted persistent disk at $DATA_DIR so it survives deploys/restarts.
set -uo pipefail

DATA_DIR="${DATA_DIR:-/var/data}"
POLL="${POLL_INTERVAL_SECONDS:-60}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_DIR="$REPO_ROOT/vendor/tqqq-sqqq-alerts"

mkdir -p "$DATA_DIR/logs"

# Shared journal/state so the watcher and executor always read/write the same files.
export JOURNAL_CSV="${JOURNAL_CSV:-$DATA_DIR/alerts_journal.csv}"
export POSITION_STATE_JSON="${POSITION_STATE_JSON:-$DATA_DIR/position_state.json}"
export ALERTS_JOURNAL_PATH="${ALERTS_JOURNAL_PATH:-$JOURNAL_CSV}"
export POSITION_STATE_PATH="${POSITION_STATE_PATH:-$POSITION_STATE_JSON}"
export LOG_DIR="${LOG_DIR:-$DATA_DIR/logs}"
export RUNNER_STATE_PATH="${RUNNER_STATE_PATH:-$DATA_DIR/logs/runner_state.json}"

echo "[render_start] data_dir=$DATA_DIR journal=$JOURNAL_CSV poll=${POLL}s trading_env=${TRADING_ENV:-dry_run} auto_approve=${AUTO_APPROVE:-false}"

if [ ! -f "$ENGINE_DIR/main.py" ]; then
  echo "[render_start] FATAL: signal engine missing at $ENGINE_DIR (did the git submodule check out?)" >&2
  exit 1
fi

while true; do
  # 1) Produce/refresh signals. --market-hours-only makes this a no-op when the
  #    market is closed, so the loop can poll frequently without wasting API quota.
  (
    cd "$ENGINE_DIR" && python main.py --no-technical --market-hours-only
  ) || echo "[render_start] signal engine run failed (continuing)" >&2

  # 2) Validate + size + (auto)execute the latest journal row. Deduped via
  #    runner_state.json, so re-runs on an unchanged journal are safe no-ops.
  python -m robinhood_agentic --once \
    || echo "[render_start] broker-assistant run failed (continuing)" >&2

  sleep "$POLL"
done
