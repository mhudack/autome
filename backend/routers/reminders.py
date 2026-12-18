"""Scheduled reminders (HUD-320): the doors cron uses.

* POST /api/internal/gratitude/prompts — every minute
  (scripts/gratitude-prompts.sh). Loopback and the cron channel token, the
  gate the email jobs use (email_admin._cron_caller); Caddy also 404s
  /api/internal/* from outside. Takes no input; runs one pass of
  services/gratitude_prompts.run and returns counts, never who.

A plain `def`: FastAPI runs it in its thread pool, so the pushes it sends
don't block the event loop. One pass at a time; a call that lands while one
runs is skipped (the ledger would make it harmless anyway).
"""

from __future__ import annotations

import threading

from fastapi import APIRouter, Request

router = APIRouter(tags=["reminders"])

_gratitude_lock = threading.Lock()


@router.post("/api/internal/gratitude/prompts")
def cron_gratitude_prompts(request: Request):
    from .email_admin import _cron_caller
    _cron_caller(request)
    if not _gratitude_lock.acquire(blocking=False):
        return {"skipped": "already running"}
    try:
        from ..services import gratitude_prompts
        return {"ran": True, **gratitude_prompts.run()}
    finally:
        _gratitude_lock.release()
