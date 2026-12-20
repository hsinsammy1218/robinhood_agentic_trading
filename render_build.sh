#!/usr/bin/env bash
# Render build: vendor the signal engine and install both Python packages.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_DIR="$REPO_ROOT/vendor/tqqq-sqqq-alerts"
cd "$REPO_ROOT"
pin="$(git rev-parse HEAD:vendor/tqqq-sqqq-alerts)"
if [[ -n "${GITHUB_TOKEN:-}" ]]; then
  # Only the submodule command inherits this credential.
  GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraHeader \
    GIT_CONFIG_VALUE_0="Authorization: Basic $(printf 'x-access-token:%s' "$GITHUB_TOKEN" | base64 | tr -d '\n')" \
    git submodule update --init -- vendor/tqqq-sqqq-alerts
else
  git submodule update --init -- vendor/tqqq-sqqq-alerts
fi
unset GITHUB_TOKEN
[[ "$(git -C "$ENGINE_DIR" rev-parse HEAD)" == "$pin" ]] || exit 1

if [[ ! -f "$ENGINE_DIR/requirements.txt" || ! -f "$ENGINE_DIR/main.py" ]]; then
  echo "[render_build] FATAL: signal engine not present at $ENGINE_DIR" >&2
  ls -la "$ENGINE_DIR" 2>/dev/null || ls -la vendor 2>/dev/null || ls -la
  exit 1
fi

echo "[render_build] signal engine OK at $ENGINE_DIR revision=$pin"

pip install --upgrade pip
pip install -r requirements.txt
pip install -e .
# Signal dependencies are installed from the root requirements.

echo "[render_build] done"
