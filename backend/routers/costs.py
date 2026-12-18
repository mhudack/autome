"""Cost per user, for operators (HUD-38).

* GET  /api/admin/costs?month=YYYY-MM — the month's per-person cost, the
  typical free / paid / genome user, a per-feature breakdown, the rate table
  and the non-linear flags (services/cost_model.py). People are user ids.
* POST /api/admin/costs/snapshot — measure storage now, in the background.
* POST /api/internal/costs/snapshot — the same, for the daily cron job
  (scripts/cost-snapshot.sh): loopback and the cron token, the gate the
  email jobs use; Caddy 404s /api/internal/* from outside.
* POST /api/internal/costs/retention — the daily retention pass
  (scripts/cost-retention.sh, services/usage_retention.py), same gate.

Operator-only and private: anyone else, signed in or not, gets a 404
(require_operator_hidden), so the route's existence says nothing.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..services import db_context

from ..auth.dependencies import User, require_operator_hidden

logger = logging.getLogger(__name__)

router = APIRouter(tags=["costs"])

_snapshot_lock = threading.Lock()
_retention_lock = threading.Lock()
# The last snapshot this process ran, for the page: whether one is running,
# when the last finished, and whether it failed. Counts only.
_snapshot_state: dict = {"running": False, "finished_at": None, "error": None, "result": None}


@router.get("/api/admin/costs")
def get_costs(month: Optional[str] = Query(None, description="YYYY-MM; default this month"),
              user: User = Depends(require_operator_hidden)):
    from ..database import get_db_context
    from ..services import cost_model
    m = month or datetime.now(timezone.utc).strftime("%Y-%m")
    try:
        cost_model.month_bounds(m)
    except ValueError:
        raise HTTPException(400, "month must be YYYY-MM")
    with db_context.cross_user("op.costs"), get_db_context() as conn:
        out = cost_model.load_summary(conn, m)
    out["snapshot"] = dict(_snapshot_state)
    return out


def _run_snapshot() -> None:
    if not _snapshot_lock.acquire(blocking=False):
        return
    _snapshot_state.update(running=True, error=None)
    try:
        from ..database import get_db_context
        from ..services import cost_model
        with db_context.cross_user("costs.snapshot"), get_db_context() as conn:
            out = cost_model.snapshot_storage(conn)
        logger.info("cost snapshot: %s", out)
        _snapshot_state["result"] = out
        if out.get("tables_failed") or out.get("files_failed"):
            _snapshot_state["error"] = "partial"
    except Exception as e:  # noqa: BLE001
        logger.exception("cost snapshot failed")
        _snapshot_state["error"] = type(e).__name__
    finally:
        _snapshot_state.update(running=False,
                               finished_at=datetime.now(timezone.utc).isoformat())
        _snapshot_lock.release()


def _start_snapshot() -> dict:
    if _snapshot_lock.locked():
        return {"started": False, "skipped": "already running"}
    # Set before the thread starts, so a page that refetches at once sees it
    # running rather than the previous finish and stops polling.
    _snapshot_state["running"] = True
    db_context.spawn(_run_snapshot, name="cost-snapshot")
    return {"started": True}


@router.post("/api/admin/costs/snapshot")
def start_snapshot(user: User = Depends(require_operator_hidden)):
    return _start_snapshot()


@router.post("/api/internal/costs/retention")
def cron_retention(request: Request):
    """Delete expired and orphaned usage rows (services/usage_retention.py)."""
    from .email_admin import _cron_caller
    _cron_caller(request)
    if not _retention_lock.acquire(blocking=False):
        return {"skipped": "already running"}
    try:
        from ..services import usage_retention
        out = usage_retention.run_sweep()
        logger.info("cost retention: %s", out)
        return out
    finally:
        _retention_lock.release()


@router.post("/api/internal/costs/snapshot")
def cron_snapshot(request: Request):
    from .email_admin import _cron_caller
    _cron_caller(request)
    return _start_snapshot()
