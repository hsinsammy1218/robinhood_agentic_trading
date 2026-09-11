"""Start scripts must fail fast when Python is missing, not loop on command-not-found."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _run_start(env: dict[str, str], *, timeout: float = 15) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    merged.update(env)
    return subprocess.run(
        ["bash", str(REPO / "render_start.sh")],
        cwd=REPO,
        env=merged,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_load_env_file_does_not_override_existing(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "KLICKANALYTICS_CLI_API_KEY=from-file\nOTHER_TEST_VAR=hello\n",
        encoding="utf-8",
    )
    script = f"""
    set -uo pipefail
    REPO_ROOT="{tmp_path}"
    export KLICKANALYTICS_CLI_API_KEY=already-set
    source "{REPO / "scripts/load_env.sh"}"
    printf '%s %s\\n' "$KLICKANALYTICS_CLI_API_KEY" "${{OTHER_TEST_VAR:-}}"
    """
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "already-set hello"


def test_render_start_fails_fast_when_python_missing(tmp_path):
    result = _run_start(
        {
            "PYTHON": str(tmp_path / "no-such-python"),
            "DATA_DIR": str(tmp_path / "data"),
            "RENDER_START_ONCE": "1",
            "KLICKANALYTICS_CLI_API_KEY": "",
        }
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "FATAL" in combined
    assert "command not found" not in combined


def test_render_start_fails_fast_when_klick_key_missing(tmp_path):
    python = REPO / ".venv" / "bin" / "python"
    if not python.is_file():
        python = Path(os.environ.get("PYTHON", "python3"))
    result = _run_start(
        {
            "PYTHON": str(python),
            "DATA_DIR": str(tmp_path / "data"),
            "RENDER_START_ONCE": "1",
            "KLICKANALYTICS_CLI_API_KEY": "",
        }
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "KLICKANALYTICS_CLI_API_KEY is required" in combined
    assert combined.count("signal engine run failed") == 0


def test_render_start_once_uses_venv_python_and_runs_executor(tmp_path):
    python = REPO / ".venv" / "bin" / "python"
    if not python.is_file():
        python = Path(os.environ.get("PYTHON", "python3"))
    result = _run_start(
        {
            "PYTHON": str(python),
            "DATA_DIR": str(tmp_path / "data"),
            "RENDER_START_ONCE": "1",
            "TRADING_ENV": "dry_run",
            "AUTO_APPROVE": "true",
            "POLL_INTERVAL_SECONDS": "1",
            "DRY_RUN": "true",
            # Skip watcher so this test never spends KlickAnalytics quota.
            "SKIP_SIGNAL_ENGINE": "true",
        },
        timeout=30,
    )
    combined = result.stdout + result.stderr
    assert "python=$PYTHON" not in combined
    assert f"python={python}" in combined or "python=" in combined
    assert "FATAL: cannot import robinhood_agentic" not in combined
    assert "FATAL: KLICKANALYTICS_CLI_API_KEY is required" not in combined
    assert "SKIP_SIGNAL_ENGINE=true" in combined
    assert "not calling KlickAnalytics" in combined
    assert result.returncode == 0
    assert "broker-assistant run failed" not in combined


def test_render_start_skip_signal_engine_does_not_require_klick_key(tmp_path):
    python = REPO / ".venv" / "bin" / "python"
    if not python.is_file():
        python = Path(os.environ.get("PYTHON", "python3"))
    result = _run_start(
        {
            "PYTHON": str(python),
            "DATA_DIR": str(tmp_path / "data"),
            "RENDER_START_ONCE": "1",
            "SKIP_SIGNAL_ENGINE": "true",
            "KLICKANALYTICS_CLI_API_KEY": "",
            "TRADING_ENV": "dry_run",
            "AUTO_APPROVE": "true",
        },
        timeout=30,
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0
    assert "FATAL: KLICKANALYTICS_CLI_API_KEY is required" not in combined
    assert "not calling KlickAnalytics" in combined
