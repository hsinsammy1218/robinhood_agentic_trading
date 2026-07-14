#!/usr/bin/env bash
# Render build: vendor the signal engine and install both Python packages.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_DIR="$REPO_ROOT/vendor/tqqq-sqqq-alerts"
ENGINE_REPO="${SIGNAL_ENGINE_REPO:-https://github.com/hsinsammy1218/tqqq_sqqq_alerts.git}"

cd "$REPO_ROOT"

echo "[render_build] repo=$REPO_ROOT"

if [[ ! -f "$ENGINE_DIR/requirements.txt" ]]; then
  echo "[render_build] signal engine missing; initializing submodule..."
  git submodule sync --recursive || true
  if ! git submodule update --init --recursive; then
    echo "[render_build] submodule update failed; falling back to git clone" >&2
  fi
fi

if [[ ! -f "$ENGINE_DIR/requirements.txt" ]]; then
  echo "[render_build] cloning signal engine from $ENGINE_REPO"
  rm -rf "$ENGINE_DIR"
  mkdir -p "$(dirname "$ENGINE_DIR")"
  git clone --depth 1 "$ENGINE_REPO" "$ENGINE_DIR"
  if commit="$(git ls-tree HEAD vendor/tqqq-sqqq-alerts 2>/dev/null | awk '{print $3}')"; then
    if [[ -n "$commit" && "$commit" != "commit" ]]; then
      echo "[render_build] checking out pinned submodule commit $commit"
      (
        cd "$ENGINE_DIR"
        git fetch --depth 1 origin "$commit" || true
        git checkout "$commit" || true
      )
    fi
  fi
fi

if [[ ! -f "$ENGINE_DIR/requirements.txt" || ! -f "$ENGINE_DIR/main.py" ]]; then
  echo "[render_build] FATAL: signal engine not present at $ENGINE_DIR" >&2
  ls -la "$ENGINE_DIR" 2>/dev/null || ls -la vendor 2>/dev/null || ls -la
  exit 1
fi

echo "[render_build] signal engine OK at $ENGINE_DIR"

pip install --upgrade pip
pip install -r requirements.txt
pip install -e .
pip install -r "$ENGINE_DIR/requirements.txt"

echo "[render_build] done"
