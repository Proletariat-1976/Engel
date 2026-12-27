"""Small append-only diagnostics for desktop startup timing."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import threading
import time

from app import paths

_lock = threading.Lock()
_started = time.monotonic()


def record_startup(stage: str, detail: str = "") -> None:
    """Record successful startup milestones without exposing profile contents."""
    try:
        user_data_dir = paths.USER_DATA_DIR
        user_data_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        elapsed = time.monotonic() - _started
        suffix = f" | {detail}" if detail else ""
        line = f"{timestamp} +{elapsed:.3f}s | {stage}{suffix}\n"
        with _lock:
            with (user_data_dir / "startup_timing.log").open("a", encoding="utf-8") as stream:
                stream.write(line)
    except OSError:
        # Diagnostics must never prevent Engel from starting.
        pass
