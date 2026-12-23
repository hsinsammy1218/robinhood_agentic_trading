#!/usr/bin/env bash
#
# Render Background Worker entrypoint (Option A: one worker runs BOTH bots).
#
# Each cycle:
#   1. Signal engine (vendored tqqq-sqqq-alerts) runs once and refreshes the
#      shared alerts_journal.csv. It self-skips on weekends / outside the US
#      equity session because of --market-hours-only.
#   2. The broker-assistant processes the latest journal row once: risk checks,
#      sizing, and dry-run preview.
#
# All durable state (journal, position_state, audit logs, runner_state) lives on
# the mounted persistent disk at $DATA_DIR so it survives deploys/restarts.
set -euo pipefail
# Isolate the opt-in process from the existing dry-run applications.
penny_report="${PENNY99_REPORT_KEY:-}"
unset PENNY99_REPORT_KEY
penny_auth="${PENNY99_AUTHORIZATION:-}"
penny_account="${PENNY99_ACCOUNT:-}"
penny_key="${PENNY99_GRANT_KEY:-}"
penny_seed="${PENNY99_GRANT_SEED:-}"
unset PENNY99_AUTHORIZATION PENNY99_ACCOUNT PENNY99_GRANT_KEY PENNY99_GRANT_SEED
export TRADING_ENV=dry_run DRY_RUN=true AUTO_APPROVE=false
export ENABLE_REAL_MCP=false ENABLE_REAL_MCP_ORDERS=false
export POSITION_STATE_BACKEND=file LOG_BACKEND=jsonl
unset ROBINHOOD_MCP_AUTHORIZATION ROBINHOOD_ACCOUNT_NUMBER DISCORD_WEBHOOK_URL

DATA_DIR="${DATA_DIR:-/var/data}"
POLL="${POLL_INTERVAL_SECONDS:-60}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_DIR="$REPO_ROOT/vendor/tqqq-sqqq-alerts"

ROOT="$DATA_DIR/dry_run"
export LOG_DIR="$ROOT/logs" RUNNER_STATE_PATH="$ROOT/logs/runner_state.json"
export JOURNAL_CSV="$ROOT/alerts_journal.csv" ALERTS_JOURNAL_PATH="$ROOT/alerts_journal.csv"
export POSITION_STATE_JSON="$ROOT/strategy_position.json" POSITION_STATE_PATH="$ROOT/confirmed_position.json"
mkdir -p "$LOG_DIR"

echo "[render_start] data_dir=$DATA_DIR poll=${POLL}s trading_env=${TRADING_ENV:-dry_run} auto_approve=${AUTO_APPROVE:-false}"

if [ ! -f "$ENGINE_DIR/main.py" ]; then
  echo "[render_start] FATAL: signal engine missing at $ENGINE_DIR (did the git submodule check out?)" >&2
  exit 1
fi

if [[ -n "${DRY_AUDIT_DSN:-}" ]]; then
  export LOG_BACKEND=dual
  python -m robinhood_agentic.worker_health
elif [[ "${RENDER:-}" == true ]]; then
  echo "[worker] DRY_AUDIT_DSN missing" >&2
  exit 1
fi

renew_penny_grant() {
  [[ -n "$penny_key" ]] || return 0
  PENNY99_GRANT_SEED="$penny_seed" PENNY99_GRANT_KEY="$penny_key" timeout 50 python -m research.penny.renew99
}
if [[ "${PENNY99_MODE:-paper}" == automatic-live && -n "${RENDER_GIT_COMMIT:-}" &&
      "${PENNY99_ARM_COMMIT:-}" == "$RENDER_GIT_COMMIT" ]]; then
  echo "[penny99] automatic execution requested, checking gates each cycle"
  (
    unset DRY_AUDIT_DSN
    export PENNY99_GRANT_KEY="$penny_key" PENNY99_AUTHORIZATION="$penny_auth" PENNY99_ACCOUNT="$penny_account"
    export TRADING_ENV=live DRY_RUN=false
    while true; do
      renew_penny_grant && timeout 120 python -m research.penny.auto99 || echo "[penny99] check broker and journal" >&2
      sleep 60
    done
  ) &
  if [[ -n "$penny_report" ]]; then
    (
      export PENNY99_REPORT_KEY="$penny_report" PENNY99_ACCOUNT="$penny_account"
      export PENNY99_GRANT_KEY="$penny_key"
      while true; do
        timeout 150 python -m research.penny.live_report || echo "[live-report] check failed" >&2
        sleep 300
      done
    ) &
  fi
elif [[ "${PENNY99_MODE:-paper}" == preflight ]]; then
  (
    unset DRY_AUDIT_DSN
    export PENNY99_GRANT_KEY="$penny_key" PENNY99_AUTHORIZATION="$penny_auth" PENNY99_ACCOUNT="$penny_account"
    renew_penny_grant && timeout 90 python -m research.penny.auto99
  ) || echo "[penny99] preflight failed, orders remain disabled" >&2
else
  echo "[penny99] automatic entries and exits on paper only, Robinhood submission disabled"
fi
if [[ "${PENNY99_MODE:-paper}" == preflight && -n "$penny_key" ]]; then
  (
    unset DRY_AUDIT_DSN
    while sleep 3600; do
      renew_penny_grant || exit 1
    done
  ) &
fi
unset penny_report penny_auth penny_account penny_key penny_seed
next_paper_poll=0
while true; do
  if [[ -e "$LOG_DIR/STOP" ]]; then
    echo "[render_start] paused by STOP" >&2
    sleep "$POLL"
    continue
  fi
  if [[ -n "${DRY_AUDIT_DSN:-}" ]] && (( SECONDS >= next_paper_poll )); then
    next_paper_poll=$((SECONDS + 900))
    python -m robinhood_agentic.paper || echo "[paper] cycle failed, retrying in 15 minutes" >&2
    timeout 600 python -m research.penny.paper99 || echo "[penny99] cycle failed, retrying in 15 minutes" >&2
  fi
  # 1) Produce/refresh signals. --market-hours-only makes this a no-op when the
  #    market is closed, so the loop can poll frequently without wasting API quota.
  (
    unset DRY_AUDIT_DSN
    cd "$ENGINE_DIR" && python "$REPO_ROOT/signal_engine/main.py" --dry-run --no-technical --market-hours-only
  ) || {
    echo "[render_start] signal engine failed, skipping broker cycle" >&2
    sleep "$POLL"
    continue
  }

  # A closed session can exit successfully before the first journal exists.
  if [[ ! -e "$ALERTS_JOURNAL_PATH" && ! -e "$RUNNER_STATE_PATH" ]]; then
    echo "[render_start] Waiting for first dry-run signal"
    sleep "$POLL"
    continue
  fi

  # 2) Preview the latest journal row. Deduped via
  #    runner_state.json, so re-runs on an unchanged journal are safe no-ops.
  python -m robinhood_agentic --once \
    || echo "[render_start] broker-assistant run failed (continuing)" >&2

  sleep "$POLL"
done
