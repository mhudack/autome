"""The weekly digest's doors (HUD-43).

* POST /api/internal/digest/run — weekly cron job (scripts/weekly-digest.sh),
  loopback and the cron channel token (email_admin._cron_caller; Caddy 404s
  /api/internal/* from outside). Runs one pass of services/weekly_digest.run
  and returns counts, never who or what.
* POST /api/admin/email/digest/send-now — an operator sends the digest to
  their own account now, for checking it end to end. Own account only: it
  queues the real email to the address the account signed up with, through
  the same outbox, and returns whether it queued, never the numbers.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from ..auth.dependencies import User, require_operator
from ..database import get_db_context
from ..services import db_context

logger = logging.getLogger(__name__)

router = APIRouter(tags=["digest"])

_run_lock = threading.Lock()


def _run() -> dict:
    if not _run_lock.acquire(blocking=False):
        return {"skipped": "already running"}
    try:
        from ..services import weekly_digest
        return {"ran": True, **weekly_digest.run()}
    finally:
        _run_lock.release()


@router.post("/api/internal/digest/run")
async def cron_digest_run(request: Request):
    from .email_admin import _cron_caller
    _cron_caller(request)
    # The pass acts as each person in turn, so it runs detached from any user.
    return await run_in_threadpool(db_context.detached, _run)


def _send_now(user_id: int) -> dict:
    from ..services import weekly_digest
    from ..services.mail import kick_after_commit
    today = datetime.now(timezone.utc)
    with get_db_context() as conn:
        out = weekly_digest.send_one(
            conn, user_id, today.date(),
            dedupe_key=f"weekly_digest:{user_id}:now:{today.strftime('%Y%m%dT%H%M%S%f')}")
        conn.commit()
    if out["queued"]:
        kick_after_commit()
    return out  # {"queued": bool, "reason"/"will_send"}: never the numbers


@router.post("/api/admin/email/digest/send-now")
async def digest_send_now(user: User = Depends(require_operator)):
    out = await run_in_threadpool(_send_now, user.user_id)
    logger.info("digest: send-now by user %s queued=%s", user.user_id, out["queued"])
    return out
