"""Check both audit sinks before processing a hosted dry-run journal."""
import os

from .config import load_settings
from .log_backend import create_log_backend
from .run_context import new_run_id, utc_now_iso


def main() -> None:
    settings = load_settings()
    if (settings.environment != "dry_run" or settings.auto_approve
            or settings.enable_real_mcp or settings.enable_real_mcp_orders
            or not settings.dry_audit_dsn or settings.log_backend != "dual"):
        raise RuntimeError("Unsafe or incomplete worker configuration")
    create_log_backend(settings).append("health", {
        "timestamp_utc": utc_now_iso(), "run_id": new_run_id(),
        "environment": "dry_run", "source": "render_worker",
        "event_type": "worker_started", "revision": os.getenv("RENDER_GIT_COMMIT"),
    })
    print("[worker] Dry-run startup recorded in JSONL and Supabase")


if __name__ == "__main__":
    main()
