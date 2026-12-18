"""Running a device sync (Oura, Withings) and reporting it — shared by both
routers, the periodic loop, and the first sync a connect starts.

A caller claims the person's SyncTracker first (utils/sync_status.py) and
then runs `run_claimed_sync`, which:

* confirms the device account belongs to this person before writing any
  data (ensure_account), so a connect that couldn't learn the account id
  can't sync someone else's ring;
* hands the client a progress reporter and, on a first sync, an on_phase
  hook that sends `device_first_sync_completed` per phase;
* turns failures into one readable error, `device_first_sync_failed` on a
  first sync, and `device_token_refresh_failed` when the provider refused
  to renew the sign-in.

`sync_state` gives the page a durable answer about the history, because
the in-memory status forgets everything on a reload: running | complete |
interrupted | failed | idle.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable, Optional

from ..utils.sync_status import SyncTracker, progress_reporter
from . import device_connect as dc

logger = logging.getLogger(__name__)


def run_claimed_sync(
    device: str,
    tracker: SyncTracker,
    user_id: int,
    sync_fn: Callable,
    history_complete_fn: Callable[[int], bool],
    *,
    days: Optional[int] = None,
    full_sync: bool = False,
    ensure_account: Optional[Callable[[int], Optional[str]]] = None,
    refresh_error_types: tuple = (),
    connecting: str = "Connecting…",
) -> None:
    """Run a sync this caller has already claimed. Never raises."""
    first = False
    try:
        tracker.update(user_id, running=True, progress=connecting, error=None)
        first = not days and not history_complete_fn(user_id)
        tracker.update(user_id, first_sync=first)
        if ensure_account:
            problem = ensure_account(user_id)
            if problem:
                tracker.set(user_id, running=False, progress="Failed", error=problem,
                            last_sync=None, first_sync=first)
                return

        def on_phase(phase: str, seconds: int, r: dict) -> None:
            dc.track(user_id, "device_first_sync_completed", device=device, phase=phase,
                     duration_s=int(seconds), collections_ok=int(r.get("collections_ok", 0)),
                     records_bucket=dc.records_bucket(int(r.get("records", 0))), outcome="ok")

        results = sync_fn(days=days, full_sync=full_sync, user_id=user_id,
                          progress=progress_reporter(tracker, user_id),
                          on_phase=on_phase if first else None)
        tracker.set(user_id, running=False, progress="Complete", error=None,
                    last_sync=datetime.now().isoformat(), results=results, first_sync=first)
        try:
            from . import funnel
            funnel.note_active(user_id, "sync")
        except Exception:
            pass
    except Exception as e:
        cause = getattr(e, "cause", e)
        step = getattr(e, "step", "connect")
        if isinstance(cause, refresh_error_types) or isinstance(e, refresh_error_types):
            dc.track(user_id, "device_token_refresh_failed", device=device)
        if first:
            dc.track(user_id, "device_first_sync_failed", device=device, step=step,
                     error_class=type(cause).__name__)
        logger.warning("%s: sync failed for user %s at %s: %s", device, user_id, step, e)
        tracker.set(user_id, running=False, progress="Failed", error=_readable(device, e),
                    last_sync=None, first_sync=first)


def _readable(device: str, e: Exception) -> str:
    """One sentence for the page. A sign-in problem says to reconnect (the
    clients phrase those); anything else says where it stopped and that a
    re-sync resumes — the history is recorded per collection."""
    name = {"oura": "Oura", "withings": "Withings"}[device]
    cause = getattr(e, "cause", e)
    if "Reconnect" in str(cause) or "refresh" in str(cause).lower():
        return str(cause) if "Reconnect" in str(cause) else \
            f"{name} wouldn't renew the sign-in. Reconnect {name}."
    step = getattr(e, "step", None)
    where = f" while importing {step}" if step else ""
    return f"{name} stopped responding{where}. Sync again to pick up where it left off."


def sync_state(tracker_status: dict, connected: bool, history_done: bool) -> str:
    if tracker_status.get("running"):
        return "running"
    if tracker_status.get("error"):
        return "failed"
    if not connected:
        return "idle"
    return "complete" if history_done else "interrupted"
