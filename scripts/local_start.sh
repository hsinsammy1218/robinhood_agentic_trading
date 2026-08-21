#!/usr/bin/env bash
#
# Local watcher + executor loop (same shape as Render's render_start.sh).
#
#   git submodule update --init --recursive
#   DATA_DIR=./runtime bash scripts/local_start.sh
#
# The vendored signal engine writes alerts_journal.csv; robinhood_agentic
# reads that file and places (or dry-runs) Robinhood orders.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ ! -f vendor/tqqq-sqqq-alerts/main.py ]]; then
  echo "[local_start] signal engine missing; run: git submodule update --init --recursive" >&2
  exit 1
fi

export DATA_DIR="${DATA_DIR:-$REPO_ROOT/runtime}"
export TRADING_ENV="${TRADING_ENV:-dry_run}"
export AUTO_APPROVE="${AUTO_APPROVE:-true}"
export ENABLE_REAL_MCP="${ENABLE_REAL_MCP:-false}"
export ENABLE_REAL_MCP_ORDERS="${ENABLE_REAL_MCP_ORDERS:-false}"
export POLL_INTERVAL_SECONDS="${POLL_INTERVAL_SECONDS:-60}"

exec bash "$REPO_ROOT/render_start.sh"
