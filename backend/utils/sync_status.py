"""Per-person sync status for a device (Oura, Withings), in memory.

Shared by the routers and the periodic sync loop in main.py. Three things the
plain dicts each router kept didn't do:

* **Claiming is atomic.** Three callers start syncs — the OAuth callback's
  first sync, the dashboard's /sync/auto, and the periodic loop — and each
  used to read `running` and then set it, so two could start at once and run
  the same import side by side.
* **A wedged sync stops looking alive.** A sync that hangs (a request with no
  timeout, a dead thread) left `running: true` forever, and with it a page
  saying "Connecting…" and every new sync refused. A status that hasn't moved
  for STALE_AFTER is reported as not running, with an error saying so, and
  can be claimed again.
* **Progress is structured.** `step`/`steps` alongside the sentence, so the
  page can draw a bar rather than parse "(3 of 9)".

The status is per worker process and resets on a reload — which is fine: a
reload also ends the sync that was running.
"""

from __future__ import annotations

import threading
import time
from typing import Optional

STALE_AFTER_S = 15 * 60


class SyncTracker:
    def __init__(self, name: str):
        self.name = name
        self._status: dict[int, dict] = {}
        self._lock = threading.Lock()

    def get(self, user_id: int) -> dict:
        with self._lock:
            st = dict(self._status.get(user_id) or {})
        if not st:
            return {"running": False, "progress": "", "error": None, "last_sync": None}
        if st.get("running") and time.time() - st.get("_touched", 0) > STALE_AFTER_S:
            return {**self._public(st), "running": False,
                    "error": f"The {self.name} sync stopped responding. Sync again to retry.",
                    "progress": "Stalled"}
        return self._public(st)

    def set(self, user_id: int, **fields) -> None:
        """Replace this person's status (the shape the routers always used)."""
        with self._lock:
            self._status[user_id] = {**fields, "_touched": time.time()}

    def update(self, user_id: int, **fields) -> None:
        """Change some fields, keeping the rest (progress ticks)."""
        with self._lock:
            cur = self._status.get(user_id) or {}
            self._status[user_id] = {**cur, **fields, "_touched": time.time()}

    def claim(self, user_id: int, *, first_sync: bool = False,
              progress: str = "Starting…") -> bool:
        """Mark a sync as running unless one already is. True if this caller
        now owns the sync and must run it."""
        with self._lock:
            cur = self._status.get(user_id) or {}
            alive = cur.get("running") and time.time() - cur.get("_touched", 0) <= STALE_AFTER_S
            if alive:
                return False
            self._status[user_id] = {
                "running": True, "progress": progress, "error": None, "last_sync": None,
                "first_sync": first_sync, "step": 0, "steps": None,
                "started_at": time.time(), "_touched": time.time(),
            }
            return True

    @staticmethod
    def _public(st: dict) -> dict:
        return {k: v for k, v in st.items() if not k.startswith("_")}

    # For tests.
    def _age(self, user_id: int, seconds: float) -> None:
        with self._lock:
            if user_id in self._status:
                self._status[user_id]["_touched"] -= seconds


def progress_reporter(tracker: SyncTracker, user_id: int):
    """The callable a device client calls with (line, step, steps)."""
    def report(line: str, step: Optional[int] = None, steps: Optional[int] = None) -> None:
        fields = {"running": True, "progress": line, "error": None}
        if step is not None:
            fields["step"] = step
        if steps is not None:
            fields["steps"] = steps
        tracker.update(user_id, **fields)
    return report
