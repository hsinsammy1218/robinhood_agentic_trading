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
#
# Interpreter: $PYTHON if set, else repo .venv/bin/python, else python3, else python.
# Missing interpreter or an unimportable robinhood_agentic package exits immediately
# (do not loop on "python: command not found").
set -uo pipefail

DATA_DIR="${DATA_DIR:-/var/data}"
POLL="${POLL_INTERVAL_SECONDS:-60}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_DIR="$REPO_ROOT/vendor/tqqq-sqqq-alerts"

# Repo-root and vendored .env files (existing process env wins).
# shellcheck disable=SC1091
source "$REPO_ROOT/scripts/load_env.sh"

resolve_python() {
  if [[ -n "${PYTHON:-}" ]]; then
    printf '%s\n' "$PYTHON"
    return 0
  fi
  if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
    printf '%s\n' "$REPO_ROOT/.venv/bin/python"
    return 0
  fi
  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi
  if command -v python >/dev/null 2>&1; then
    command -v python
    return 0
  fi
  return 1
}

PYTHON="$(resolve_python)" || {
  echo "[render_start] FATAL: no Python interpreter found. Set PYTHON, create .venv, or install python3." >&2
  exit 1
}
if [[ ! -x "$PYTHON" ]] && ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "[render_start] FATAL: cannot execute Python interpreter: $PYTHON" >&2
  exit 1
fi
if ! "$PYTHON" -c "import robinhood_agentic" >/dev/null 2>&1; then
  echo "[render_start] FATAL: cannot import robinhood_agentic with $PYTHON" >&2
  echo "[render_start] Install with: $PYTHON -m pip install -r requirements.txt && $PYTHON -m pip install -e ." >&2
  exit 1
fi

# So subprocesses like the KlickAnalytics `ka` CLI resolve from the same venv.
_py_home="$(cd "$(dirname "$PYTHON")" && pwd)"
export PATH="${_py_home}:$PATH"

# When true, never invoke the vendored signal engine (no `ka` / KlickAnalytics calls).
# Use this to protect monthly CLI quota. Executor-only mode still reads an existing journal.
SKIP_SIGNAL_ENGINE="$(echo "${SKIP_SIGNAL_ENGINE:-false}" | tr '[:upper:]' '[:lower:]')"
case "$SKIP_SIGNAL_ENGINE" in
  1|true|yes|y|on) SKIP_SIGNAL_ENGINE=true ;;
  *) SKIP_SIGNAL_ENGINE=false ;;
esac

if [[ "$SKIP_SIGNAL_ENGINE" != "true" && -z "${KLICKANALYTICS_CLI_API_KEY:-}" ]]; then
  echo "[render_start] FATAL: KLICKANALYTICS_CLI_API_KEY is required for the signal watcher." >&2
  if [[ -f "$REPO_ROOT/.env" ]]; then
    echo "[render_start] Found $REPO_ROOT/.env but that variable is empty." >&2
    echo "[render_start] Fill the KLICKANALYTICS_CLI_API_KEY= line in that file, then re-run." >&2
  else
    echo "[render_start] Create $REPO_ROOT/.env from .env.example and set KLICKANALYTICS_CLI_API_KEY." >&2
  fi
  echo "[render_start] Or set SKIP_SIGNAL_ENGINE=true to run the executor only (no KlickAnalytics usage)." >&2
  exit 1
fi

mkdir -p "$DATA_DIR/logs"

# Shared journal/state so the watcher and executor always read/write the same files.
export JOURNAL_CSV="${JOURNAL_CSV:-$DATA_DIR/alerts_journal.csv}"
export POSITION_STATE_JSON="${POSITION_STATE_JSON:-$DATA_DIR/position_state.json}"
export ALERTS_JOURNAL_PATH="${ALERTS_JOURNAL_PATH:-$JOURNAL_CSV}"
export POSITION_STATE_PATH="${POSITION_STATE_PATH:-$POSITION_STATE_JSON}"
export LOG_DIR="${LOG_DIR:-$DATA_DIR/logs}"
export RUNNER_STATE_PATH="${RUNNER_STATE_PATH:-$DATA_DIR/logs/runner_state.json}"

_klick_status="set"
if [[ "$SKIP_SIGNAL_ENGINE" == "true" ]]; then
  _klick_status="skipped"
elif [[ -z "${KLICKANALYTICS_CLI_API_KEY:-}" ]]; then
  _klick_status="missing"
fi
echo "[render_start] python=$PYTHON data_dir=$DATA_DIR journal=$JOURNAL_CSV poll=${POLL}s trading_env=${TRADING_ENV:-dry_run} auto_approve=${AUTO_APPROVE:-false} skip_signal_engine=$SKIP_SIGNAL_ENGINE klick_api_key=$_klick_status"

if [[ "$SKIP_SIGNAL_ENGINE" != "true" && ! -f "$ENGINE_DIR/main.py" ]]; then
  echo "[render_start] FATAL: signal engine missing at $ENGINE_DIR (did the git submodule check out?)" >&2
  exit 1
fi

run_cycle() {
  # 1) Produce/refresh signals (unless SKIP_SIGNAL_ENGINE=true to protect CLI quota).
  if [[ "$SKIP_SIGNAL_ENGINE" == "true" ]]; then
    echo "[render_start] SKIP_SIGNAL_ENGINE=true — not calling KlickAnalytics / signal engine."
  else
    # --market-hours-only makes this a no-op when the market is closed, so the
    # loop can poll frequently without wasting API quota outside the session.
    local engine_out engine_rc=0
    engine_out="$(
      cd "$ENGINE_DIR" && "$PYTHON" main.py --no-technical --market-hours-only 2>&1
    )" || engine_rc=$?
    printf '%s\n' "$engine_out"
    if [[ "$engine_rc" -ne 0 ]]; then
      if grep -qiE 'monthly_cli_limit_reached|Monthly CLI usage limit reached' <<<"$engine_out"; then
        echo "[render_start] FATAL: KlickAnalytics monthly CLI quota is exhausted." >&2
        echo "[render_start] Set SKIP_SIGNAL_ENGINE=true (or suspend this worker) to stop burning quota." >&2
        exit 1
      fi
      echo "[render_start] signal engine run failed (continuing)" >&2
    fi
  fi

  # 2) Validate + size + (auto)execute the latest journal row. Deduped via
  #    runner_state.json, so re-runs on an unchanged journal are safe no-ops.
  #    Does not call KlickAnalytics.
  "$PYTHON" -m robinhood_agentic --once \
    || echo "[render_start] broker-assistant run failed (continuing)" >&2
}

if [[ "${RENDER_START_ONCE:-}" == "1" ]]; then
  run_cycle
  exit 0
fi

while true; do
  run_cycle
  sleep "$POLL"
done
