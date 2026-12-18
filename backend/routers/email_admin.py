"""Email: the operator preview, and the two doors cron uses (HUD-55).

* GET /api/admin/email/preview[/{kind}] — operators only. Renders each
  template with its sample context, as HTML or plain text, so copy can be
  read before anyone receives it. Nothing is queued or sent.
* POST /api/internal/email/dispatch, /events and /retention — the
  every-minute, every-five-minutes and daily cron jobs
  (scripts/email-dispatch.sh, email-events.sh, email-retention.sh). Cron has none of the app's environment (no
  DATABASE_URL, no Cloudflare token: the life-insights job died on exactly
  that from Sep 20 to Oct 9 2026), so the scripts ask the app. Loopback
  only, and the cron channel token, the same gate as
  /api/insights/life/daily; Caddy also 404s /api/internal/* from outside. Each can do one thing: run the pass it would
  run anyway. Unknown callers get a 404.
* GET and POST /api/mail/unsubscribe (HUD-320) — public by necessity: the
  link in a reminder and the target of the one-click List-Unsubscribe-Post.
  The credential is the HMAC token in the link (services/mail/unsubscribe.py).
  GET changes nothing (scanners prefetch links) and shows one button; POST
  records the opt-out in email_preferences.
"""

from __future__ import annotations

import hmac
import logging
import os
import threading
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from ..auth.dependencies import User, require_operator
from ..services.mail import kick_after_commit
from ..services.mail.kinds import KINDS
from ..services.mail.render import from_address, render, reply_to_address

logger = logging.getLogger(__name__)

router = APIRouter(tags=["email"])

CRON_TOKEN_FILE = Path(os.environ.get("CRON_CHANNEL_TOKEN_FILE", "/data/cron/channel-token"))
_events_lock = threading.Lock()
_retention_lock = threading.Lock()


@router.get("/api/admin/email/preview")
def list_previews(user: User = Depends(require_operator)):
    return {"kinds": [{"kind": k.name, "category": k.category, "retry_unknown": k.retry_unknown}
                      for k in KINDS.values()],
            "from": from_address(), "reply_to": reply_to_address()}


@router.get("/api/admin/email/preview/{kind}")
def preview(kind: str, format: Literal["html", "text"] = "html",
            user: User = Depends(require_operator)):
    k = KINDS.get(kind)
    if k is None:
        raise HTTPException(404, "unknown kind")
    r = render(kind, k.sample)
    if format == "text":
        return PlainTextResponse(f"Subject: {r.subject}\n\n{r.text}")
    # Our own markup with escaped values; still, the page may load nothing.
    return HTMLResponse(r.html, headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"})


def _cron_caller(request: Request) -> None:
    if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(404, "Not found")
    try:
        expected = CRON_TOKEN_FILE.read_text().strip()
    except OSError:
        raise HTTPException(503, "cron token missing")
    given = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
    if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(404, "Not found")


@router.post("/api/internal/email/dispatch")
def cron_dispatch(request: Request):
    """Wake the dispatcher (the same background pass a commit kicks)."""
    _cron_caller(request)
    kick_after_commit()
    return {"kicked": True}


@router.post("/api/internal/email/events")
def cron_events(request: Request):
    """Pull delivery events from the Cloudflare queue, once."""
    _cron_caller(request)
    if (os.environ.get("EMAIL_PROVIDER") or "").lower() != "cloudflare":
        return {"skipped": "EMAIL_PROVIDER is not cloudflare"}
    if not _events_lock.acquire(blocking=False):
        return {"skipped": "already running"}
    try:
        from ..services.mail.events import default_queue, pull_once
        totals = pull_once(default_queue())
        logger.info("email events: %s", totals)
        return totals
    finally:
        _events_lock.release()


@router.post("/api/internal/email/retention")
def cron_retention(request: Request):
    """Clear old bodies, delete old rows, reduce old event payloads, drop
    expired suppressions (services/mail/retention.py); then support's own
    retention (services/support.prune)."""
    _cron_caller(request)
    if not _retention_lock.acquire(blocking=False):
        return {"skipped": "already running"}
    try:
        from ..services.mail import retention
        out = retention.run_sweep()
        # Support drafts (24 hours) and requests resolved over 2 years ago
        # (HUD-68 S18) ride the same daily door. Its own try: one failing
        # must not hide the other's result.
        try:
            from ..services import support
            out["support"] = support.prune_sweep()
        except Exception as e:  # noqa: BLE001
            logger.error("support retention failed: %s", type(e).__name__)
            out["support"] = {"error": type(e).__name__}
        return out
    finally:
        _retention_lock.release()


# ─── Unsubscribe (HUD-320) ─────────────────────────────────────────────

_PAGE_CSP = ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
             "base-uri 'none'; frame-ancestors 'none'")


def _page(title: str, body_html: str, status: int = 200) -> HTMLResponse:
    import html as _html
    doc = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
           "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
           "<meta name=\"robots\" content=\"noindex\">"
           f"<title>{_html.escape(title)}</title></head>"
           "<body style=\"margin:0;padding:32px 16px;background:#fafafa;color:#171717;"
           "font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:14px;line-height:1.75;\">"
           "<div style=\"max-width:560px;margin:0 auto;background:#fff;border:1px solid #e5e5e5;padding:28px;\">"
           "<p style=\"margin:0 0 16px 0;font-weight:600;\">Autome</p>"
           f"{body_html}</div></body></html>")
    return HTMLResponse(doc, status_code=status, headers={
        "Content-Security-Policy": _PAGE_CSP, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


_INVALID = ("This unsubscribe link isn't valid", "<p style=\"margin:0;\">This unsubscribe link isn't valid. "
            "Change your email settings in Settings, or reply to the email.</p>")
# Per category: (the question on the GET page, what the POST answers).
_COPY = {
    "reminders": ("Stop sending reminder emails to this address?",
                  "You won't get reminder emails from Autome. The gratitude journal stays on "
                  "until you turn it off in Settings."),
    "digest": ("Stop sending the weekly digest to this address?",
               "You won't get the weekly digest, by email or push. Turn it back on in Settings, under Dashboard, Weekly digest."),
}


@router.get("/api/mail/unsubscribe")
def unsubscribe_page(request: Request, a: str = "", c: str = "", t: str = ""):
    """A page with one button. Changes nothing: link scanners fetch every
    link in a message, and must not unsubscribe anyone by doing so."""
    import html as _html
    from urllib.parse import urlencode
    from ..services.mail import unsubscribe as U
    if U.verify(a, c, t) is None:
        return _page(*_INVALID, status=400)
    question, _done = _COPY[c]
    action = _html.escape(f"{U.PATH}?{urlencode({'a': a, 'c': c, 't': t})}", quote=True)
    return _page("Unsubscribe",
                 f"<p style=\"margin:0 0 16px 0;\">{_html.escape(question)}</p>"
                 f"<form method=\"post\" action=\"{action}\" style=\"margin:0;\">"
                 "<button type=\"submit\" style=\"padding:8px 16px;border:1px solid #171717;background:#fff;"
                 "color:#171717;font:inherit;cursor:pointer;\">Unsubscribe</button></form>")


@router.post("/api/mail/unsubscribe")
def unsubscribe(request: Request, a: str = "", c: str = "", t: str = ""):
    """Record the opt-out. The one-click POST from a mail client (RFC 8058,
    body List-Unsubscribe=One-Click) and the button on the page both land
    here; either way the token in the URL is the credential."""
    from ..database import get_db_context
    from ..services.mail import unsubscribe as U
    address = U.verify(a, c, t)
    if address is None:
        return _page(*_INVALID, status=400)
    try:
        with get_db_context() as conn:
            U.record(conn, address, c)
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.error("email: unsubscribe failed: %s", type(e).__name__)
        return _page("Something went wrong", "<p style=\"margin:0;\">Something went wrong. Try again in a minute.</p>",
                     status=503)
    logger.info("email: unsubscribed an address from %s", c)
    import html as _html
    return _page("Unsubscribed", f"<p style=\"margin:0;\">{_html.escape(_COPY[c][1])}</p>")
