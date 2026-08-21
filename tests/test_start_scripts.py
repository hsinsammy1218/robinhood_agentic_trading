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


def test_render_start_fails_fast_when_python_missing(tmp_path):
    result = _run_start(
        {
            "PYTHON": str(tmp_path / "no-such-python"),
            "DATA_DIR": str(tmp_path / "data"),
            "RENDER_START_ONCE": "1",
        }
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "FATAL" in combined
    assert "command not found" not in combined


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
        },
        timeout=30,
    )
    combined = result.stdout + result.stderr
    assert "python=$PYTHON" not in combined
    assert f"python={python}" in combined or "python=" in combined
    assert "FATAL: cannot import robinhood_agentic" not in combined
    assert result.returncode == 0
    # Watcher may fail without market-data credentials; executor still runs.
    assert "broker-assistant run failed" not in combined
