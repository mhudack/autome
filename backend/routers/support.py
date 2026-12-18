"""Support and feedback routes (HUD-68). The API is documented for the app in
docs/plans/hud-68-support-api.md; the rules are in services/support.py and
docs/plans/hud-68-support.security.md.

Two routers:

* /api/support — the person's own requests. Every route scopes to the
  session's user id; anything of anyone else's is 404. Reads take any of the
  person's credentials. Sending, replying, attaching and granting take only
  the person's own app session — the web cookie or the iOS app's token
  (`require_account_owner`, HUD-34) — so an AI connector's token can't send
  around the draft step (S12) or grant access on the person's behalf (S3).
* /api/operator/support — the inbox. `require_operator_hidden` answers 404
  to everyone who isn't an operator, signed out included (S7). The record a
  request references is readable only through `GET .../{id}/granted`, which
  takes no table or id from the caller.

Bodies are read as plain JSON objects and checked in the service, not by
pydantic models: a validation error would echo the person's message back in
its `input` field, and a fixed code is all a refusal needs to say (S11).
"""

from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Cookie, Depends, File, Request, Response, UploadFile
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from ..auth.dependencies import (User, bearer_scheme, require_auth, require_cookie_session,
                                 require_operator_hidden)
from ..database import get_db_context
from ..errors import CodedHTTPException
from ..services import db_context
from ..services import support as S
from ..services.support_images import MAX_BYTES
from .account import OWNER_REFUSED, owner_credential, require_account_owner

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/support", tags=["support"])
operator_router = APIRouter(prefix="/api/operator/support", tags=["support"])

# The text that goes with each code. Fixed: none of it repeats what was sent.
DETAIL = {
    "not_found": "Not found.",
    "message_empty": "Write a message first.",
    "message_too_long": "Messages can be up to 5,000 characters.",
    "bad_kind": "Choose what kind of message this is.",
    "bad_entry": "Unknown entry point.",
    "bad_status": "Unknown status.",
    "bad_scope": "Unknown access scope.",
    "bad_metadata": "The app details sent with this message weren't in the expected form.",
    "no_reference": "This request isn't about a record.",
    "no_import": "This record didn't come from an import.",
    "rate_limited": "You can send 10 requests in 24 hours. Try again later.",
    "no_grant": "No live access grant for this request.",
    "read_limit": "This grant has been read the maximum number of times.",
    "draft_expired": "This draft has expired. Ask your assistant to write it again.",
    "draft_changed": "This draft doesn't match what was shown. Reload it and try again.",
    "draft_used": "This draft has already been sent or discarded.",
    "too_many_attachments": "A request can have up to 5 screenshots.",
    "resolved": "This request is resolved.",
    "too_large": "Screenshots can be up to 10 MB.",
    "unsupported_type": "Screenshots must be PNG or JPEG.",
    "unreadable": "That file couldn't be read as an image.",
    "too_many_pixels": "That image is too large.",
    "csrf": "Send this from the Autome page.",
    "bad_body": "Expected a JSON object.",
}


# rate_limited, by which limit (PM review: say the limit, plainly).
LIMIT_DETAIL = {
    "requests": f"You can send {S.REQUESTS_PER_DAY} requests in 24 hours. Try again later.",
    "messages": f"You can send {S.MESSAGES_PER_DAY} messages in 24 hours. Try again later.",
    "drafts": f"Your AI can draft {S.DRAFTS_PER_DAY} messages in 24 hours. Try again later.",
}


def _refuse(e: S.SupportError):
    detail = LIMIT_DETAIL.get(e.limit) if e.code == "rate_limited" else None
    raise CodedHTTPException(e.status, e.code, detail or DETAIL.get(e.code, "Refused."))


def _run(fn, *args, **kw):
    """Run a service call on a pooled connection; SupportError -> its code."""
    with get_db_context() as conn:
        try:
            return fn(conn, *args, **kw)
        except S.SupportError as e:
            _refuse(e)


async def _call(fn, *args, **kw):
    return await run_in_threadpool(_run, fn, *args, **kw)


def _obj(payload) -> dict:
    if not isinstance(payload, dict):
        raise CodedHTTPException(400, "bad_body", DETAIL["bad_body"])
    return payload


def _ref(payload: dict):
    rec = payload.get("record")
    if rec is None:
        return None, None
    if not isinstance(rec, dict):
        raise CodedHTTPException(404, "not_found", DETAIL["not_found"])
    return rec.get("table"), rec.get("id")


# ─── The person ───────────────────────────────────────────────────────


@router.post("/requests")
async def create_request(payload: dict = Body(...), user: User = Depends(require_account_owner)):
    p = _obj(payload)
    table, rid = _ref(p)
    created = await _call(S.create_request, user.user_id, p.get("kind"), p.get("message"),
                          p.get("entry"), p.get("metadata"), table, rid)
    return {"id": created.id, "kind": created.kind, "entry": created.entry, "status": "open"}


@router.get("/requests")
async def list_requests(user: User = Depends(require_auth)):
    return {"requests": await _call(S.list_requests, user.user_id)}


@router.get("/unread")
async def unread(user: User = Depends(require_auth)):
    return {"count": await _call(S.unread_count, user.user_id)}


@router.post("/reference")
async def reference(payload: dict = Body(...), user: User = Depends(require_auth)):
    """Validate a record reference and get the labels the send and grant
    screens show. 404 for anything that can't be referenced."""
    p = _obj(payload)
    return await _call(S.reference_preview, user.user_id, p.get("table"), p.get("id"))


@router.get("/requests/{request_id}")
async def thread(request_id: str, user: User = Depends(require_auth)):
    return await _call(S.get_thread, user.user_id, request_id)


@router.post("/requests/{request_id}/messages")
async def reply(request_id: str, payload: dict = Body(...), user: User = Depends(require_account_owner)):
    p = _obj(payload)
    return await _call(S.add_person_message, user.user_id, request_id, p.get("message"))


@router.post("/requests/{request_id}/grant")
async def grant(request_id: str, payload: dict = Body(...),
                user: User = Depends(require_account_owner)):
    p = _obj(payload)
    return await _call(S.grant, user.user_id, request_id, p.get("scope"))


@router.post("/requests/{request_id}/close")
async def close(request_id: str, user: User = Depends(require_account_owner)):
    """The person closes their request: resolved, any grant revoked."""
    return await _call(S.close_request, user.user_id, request_id)


@router.delete("/requests/{request_id}/grant")
async def revoke(request_id: str, user: User = Depends(require_auth)):
    return {"revoked": await _call(S.revoke, user.user_id, request_id)}


async def _read_capped(file: UploadFile) -> bytes:
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise CodedHTTPException(413, "too_large", DETAIL["too_large"])
    return data


@router.post("/requests/{request_id}/attachments")
async def attach(request_id: str, file: UploadFile = File(...),
                 user: User = Depends(require_account_owner)):
    data = await _read_capped(file)
    return await _call(S.add_attachment, user.user_id, request_id, data)


def _image_response(path, ctype):
    from ..services import blob_store
    from ..services.account_data import upload_root
    resp = blob_store.upload_http_response(
        path,
        media_type=ctype,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": "default-src 'none'; img-src 'self'; sandbox",
        },
        root=upload_root(),
    )
    if resp is None:
        raise CodedHTTPException(404, "not_found", DETAIL["not_found"])
    return resp


@router.get("/requests/{request_id}/attachments/{attachment_id}")
async def attachment(request_id: str, attachment_id: str, user: User = Depends(require_auth)):
    path, ctype = await _call(S.attachment_file, request_id, attachment_id, user.user_id)
    return _image_response(path, ctype)


# Drafts the person's AI saved with send_feedback (S12).


@router.get("/drafts/{draft_id}")
async def draft(draft_id: str, user: User = Depends(require_auth)):
    return await _call(S.get_draft, user.user_id, draft_id)


def _allowed_origins(request: Request) -> set:
    from ..auth.config import auth_config
    out = set()
    for u in (auth_config.frontend_url, str(request.base_url)):
        parts = urlsplit(u or "")
        if parts.scheme in ("https", "http") and parts.netloc:
            out.add(f"{parts.scheme}://{parts.netloc}".lower())
    return out


def csrf_ok(request: Request) -> bool:
    """A same-site POST from our own page: an Origin we serve (a missing
    Origin is refused), Sec-Fetch-Site not cross-site when the browser sends
    it, and the custom header, which a cross-site form can't set without a
    CORS preflight our CORS policy refuses."""
    origin = (request.headers.get("origin") or "").rstrip("/").lower()
    if not origin or origin not in _allowed_origins(request):
        return False
    site = (request.headers.get("sec-fetch-site") or "").lower()
    if site and site not in ("same-origin", "same-site"):
        return False
    return request.headers.get("x-hh-confirm") == "send"


@router.post("/drafts/{draft_id}/send")
async def send_draft(draft_id: str, request: Request, payload: dict = Body(...),
                     user: User = Depends(require_cookie_session)):
    """The person's own click. A cookie session only (no bearer token of any
    kind), the CSRF check, and the content hash the page was shown."""
    if not csrf_ok(request):
        raise CodedHTTPException(403, "csrf", DETAIL["csrf"])
    p = _obj(payload)
    created = await _call(S.send_draft, user.user_id, draft_id, p.get("content_hash"), p.get("metadata"))
    return {"id": created.id, "kind": created.kind, "entry": created.entry, "status": "open"}


@router.delete("/drafts/{draft_id}")
async def discard_draft(draft_id: str, user: User = Depends(require_auth)):
    await _call(S.discard_draft, user.user_id, draft_id)
    return {"discarded": True}


# ─── Replies by email in full (HUD-118) ──────────────────────────────


@router.get("/email-preference")
async def email_preference(user: User = Depends(require_auth)):
    """{enabled, consented_at, version, wording}. The page shows `wording`
    verbatim and sends `version` back when the person turns it on."""
    from ..services import support_email as SE
    return await run_in_threadpool(_with_conn, SE.status, user.user_id)


@router.put("/email-preference")
async def set_email_preference(request: Request, payload: dict = Body(...), user: User = Depends(require_auth),
                               session_token: Optional[str] = Cookie(None, alias="fulldna_session"),
                               credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme)):
    """Turn replies in full on or off. On is consent, so it takes the
    person's own app session (web cookie or the iOS app's token), never an
    AI connector's, and the wording version they were shown. From the web
    cookie it also takes the CSRF check sending a draft takes (S12), so a
    cross-site request riding the cookie can't consent. Off takes any of
    their credentials."""
    from ..services import support_email as SE
    p = _obj(payload)
    on = p.get("enabled")
    if not isinstance(on, bool):
        raise CodedHTTPException(400, "bad_body", DETAIL["bad_body"])
    if on:
        via = await owner_credential(user, session_token, credentials)
        if not via:
            raise CodedHTTPException(403, "not_owner", OWNER_REFUSED)
        if via == "web" and not csrf_ok(request):
            raise CodedHTTPException(403, "csrf", DETAIL["csrf"])
    try:
        return await run_in_threadpool(_with_conn, SE.set_enabled, user.user_id, on, p.get("version"))
    except ValueError:
        raise CodedHTTPException(409, "stale_wording", "The wording changed. Reload the page and try again.")


def _with_conn(fn, *args):
    with get_db_context() as conn:
        return fn(conn, *args)


# ─── Operators ────────────────────────────────────────────────────────


@operator_router.get("")
async def inbox(status: Optional[str] = None, user: User = Depends(require_operator_hidden)):
    with db_context.cross_user("op.support"):
        return {"requests": await _call(S.inbox, status)}


@operator_router.get("/{request_id}")
async def operator_thread(request_id: str, user: User = Depends(require_operator_hidden)):
    with db_context.cross_user("op.support"):
        return await _call(S.operator_thread, request_id)


@operator_router.post("/{request_id}/messages")
async def operator_reply(request_id: str, payload: dict = Body(...),
                         user: User = Depends(require_operator_hidden)):
    p = _obj(payload)
    with db_context.cross_user("op.support"):
        return await _call(S.add_operator_message, user.user_id, request_id, p.get("message"),
                           p.get("status"))


@operator_router.patch("/{request_id}")
async def operator_update(request_id: str, payload: dict = Body(...),
                          user: User = Depends(require_operator_hidden)):
    p = _obj(payload)
    with db_context.cross_user("op.support"):
        return await _call(S.operator_update, request_id, p.get("status"), p.get("kind"))


@operator_router.get("/{request_id}/granted")
async def granted(request_id: str, response: Response, user: User = Depends(require_operator_hidden)):
    """The referenced record (or its import) under the person's live grant.
    Takes the request id and nothing else. Every call is logged, and the
    person sees the log in their thread."""
    response.headers["Cache-Control"] = "private, no-store"
    with db_context.cross_user("op.support"):
        owner = await _call(S.request_owner, request_id)
    # Everything the read touches is held to the person who granted it.
    with db_context.cross_user("op.support_granted", subject=owner):
        return await _call(S.granted_read, user.user_id, request_id)


@operator_router.get("/{request_id}/attachments/{attachment_id}")
async def operator_attachment(request_id: str, attachment_id: str,
                              user: User = Depends(require_operator_hidden)):
    with db_context.cross_user("op.support"):
        path, ctype = await _call(S.attachment_file, request_id, attachment_id, None)
    return _image_response(path, ctype)
