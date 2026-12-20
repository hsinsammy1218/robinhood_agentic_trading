"""Run the actual startup loop with offline substitutes for Python and sleep."""
from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize("mode", ["ok", "failed", "stopped", "closed"])
def test_worker_forces_preview_and_skips_failed_signals(tmp_path, mode):
    root = tmp_path / "dry_run"
    (root / "logs").mkdir(parents=True)
    if mode == "ok":
        (root / "alerts_journal.csv").write_text("timestamp_utc\n")
    if mode == "stopped":
        (root / "logs/STOP").touch()
    for name, script in {
        "sleep": "exit 17",
        "python": """
set -eu
test "$TRADING_ENV:$DRY_RUN:$AUTO_APPROVE" = dry_run:true:false
test "$ENABLE_REAL_MCP:$ENABLE_REAL_MCP_ORDERS" = false:false
test "$POSITION_STATE_PATH" != "$POSITION_STATE_JSON"
test "$ALERTS_JOURNAL_PATH" = "$JOURNAL_CSV"
test -z "${ROBINHOOD_MCP_AUTHORIZATION:-}"
echo "$1" >> "$DATA_DIR/calls"
test "$MODE" != failed
""",
    }.items():
        path = tmp_path / name
        path.write_text("#!/bin/bash\n" + script)
        path.chmod(0o700)
    calls = tmp_path / "calls"
    calls.touch()
    repo = Path(__file__).resolve().parents[1]
    # Use an empty engine stub so this also exercises CI without submodules.
    (tmp_path / "render_start.sh").write_bytes((repo / "render_start.sh").read_bytes())
    engine = tmp_path / "vendor/tqqq-sqqq-alerts"
    engine.mkdir(parents=True)
    (engine / "main.py").touch()
    result = subprocess.run(["bash", "render_start.sh"], cwd=tmp_path, timeout=5, env={
        "PATH": f"{tmp_path}:/usr/bin:/bin", "DATA_DIR": str(tmp_path), "MODE": mode,
        "TRADING_ENV": "live", "ENABLE_REAL_MCP": "true", "DRY_RUN": "false",
        "AUTO_APPROVE": "true", "ENABLE_REAL_MCP_ORDERS": "true",
        "ROBINHOOD_MCP_AUTHORIZATION": "dummy",
    })
    assert result.returncode == 17
    assert calls.read_text().splitlines() == {
        "closed": [str(tmp_path / "signal_engine/main.py")],
        "stopped": [], "failed": [str(tmp_path / "signal_engine/main.py")],
        "ok": [str(tmp_path / "signal_engine/main.py"), "-m"],
    }[mode]


@pytest.mark.parametrize("failure", ["append", "sync"])
def test_journal_failure_does_not_advance_strategy(tmp_path, monkeypatch, failure):
    from unittest.mock import Mock
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from signal_engine import persistence

    store = Mock()

    def fail(*args):
        raise OSError("full disk")

    def write(path, alert):
        path.write_text(alert)

    if failure == "sync":
        monkeypatch.setattr(persistence.os, "fsync", fail)
    with pytest.raises(OSError, match="full disk"):
        persistence.persist_signal(tmp_path / "alerts.csv", fail if failure == "append" else write,
                                   "BUY", store, "TQQQ")
    store.save.assert_not_called()


def test_offline_restart_preserves_cursor_and_audit(tmp_path):
    """Two independent worker processes must share only disk state."""
    import csv
    import json
    import sys

    repo = Path(__file__).resolve().parents[1]
    rows = json.loads((repo / "fixtures/journal_rows.json").read_text())
    row = rows["cash_holding"]
    journal = tmp_path / "alerts.csv"
    with journal.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=row)
        writer.writeheader()
        writer.writerow(row)

    state = tmp_path / "logs/runner_state.json"
    env = {
        "HOME": str(tmp_path), "PYTHONPATH": str(repo / "src"),
        "TRADING_ENV": "dry_run", "DRY_RUN": "true", "AUTO_APPROVE": "false",
        "ENABLE_REAL_MCP": "false", "ENABLE_REAL_MCP_ORDERS": "false",
        "LOG_BACKEND": "jsonl", "LOG_DIR": str(state.parent),
        "RUNNER_STATE_PATH": str(state), "ALERTS_JOURNAL_PATH": str(journal),
        "POSITION_STATE_PATH": str(tmp_path / "confirmed_position.json"),
    }

    def poll():
        return subprocess.run(
            [sys.executable, "-m", "robinhood_agentic", "--once"],
            env=env, cwd=tmp_path, capture_output=True, timeout=15,
        )

    assert poll().returncode == 0
    saved = state.read_bytes()
    assert json.loads(saved)["last_processed_count"] == 1
    signals = state.parent / "signals.jsonl"
    audit = signals.read_bytes()
    assert len(audit.splitlines()) == 1
    assert json.loads(audit)["signal_id"]
    assert poll().returncode == 0
    assert state.read_bytes() == saved
    assert signals.read_bytes() == audit
    assert not (state.parent / "orders.jsonl").exists()

    # A torn checkpoint must fail closed, never silently start over.
    state.write_bytes(saved[:10])
    assert poll().returncode != 0
    assert signals.read_bytes() == audit
    assert state.read_bytes() == saved[:10]


def test_hosted_startup_records_both_sinks(tmp_path, monkeypatch):
    import psycopg
    from unittest.mock import MagicMock
    from robinhood_agentic.worker_health import main

    connect = MagicMock()
    monkeypatch.setattr(psycopg, "connect", connect)
    for key, value in {"DRY_AUDIT_DSN": "private", "LOG_BACKEND": "dual",
                       "LOG_DIR": str(tmp_path), "TRADING_ENV": "dry_run",
                       "AUTO_APPROVE": "false", "ENABLE_REAL_MCP": "false",
                       "ENABLE_REAL_MCP_ORDERS": "false"}.items():
        monkeypatch.setenv(key, value)
    main()
    assert "worker_started" in (tmp_path / "health.jsonl").read_text()
    assert connect.call_args.kwargs["sslmode"] == "verify-full"
    import ssl
    ca = ssl.create_default_context(cafile=connect.call_args.kwargs["sslrootcert"])
    assert ca.cert_store_stats()["x509_ca"] == 1
    sql, row = connect.return_value.__enter__.return_value.execute.call_args.args
    assert "INSERT INTO public.audit_events" in sql and "RETURNING" not in sql
    assert row["environment"] == "dry_run"
    monkeypatch.setenv("ENABLE_REAL_MCP_ORDERS", "true")
    with pytest.raises(RuntimeError):
        main()
    connect.assert_called_once()


def test_dry_writer_rejects_live_and_redacts_failure(monkeypatch):
    import psycopg
    from unittest.mock import Mock
    from robinhood_agentic.log_backend import DryAuditWriter, LogBackendError

    connect = Mock(side_effect=RuntimeError("private-uri"))
    monkeypatch.setattr(psycopg, "connect", connect)
    writer = DryAuditWriter("private-uri")
    with pytest.raises(LogBackendError):
        writer.append("health", {"environment": "live"})
    connect.assert_not_called()
    with pytest.raises(LogBackendError) as exc:
        writer.append("health", {"environment": "dry_run"})
    assert "private-uri" not in str(exc.value)
