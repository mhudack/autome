"""Export everything, or delete everything (HUD-34).

  POST /api/account/export                 start an export (one at a time)
  GET  /api/account/export                 the latest export's state
  GET  /api/account/export/{id}            one export's state
  GET  /api/account/export/{id}/download   the archive, once; then it's gone
  POST /api/account/delete                 delete the account and everything in it

The work is in services/account_data.py. What's here is who may ask.

Both are for the person, in the app — not for an AI client acting for them.
A Claude connector holds a bearer token that can read the person's data
already, but "download the whole database as one file" and "erase the
account" are not things a model should be able to do because a document it
read asked it to. So these accept the web session cookie, or the bearer
token the iOS app signs in with (its `mcp_tokens` row carries `native_app`,
which only the native sign-in routes set), and refuse every other
credential with 403.

Deletion also needs the person to type their address, so a stray tap or a
forged request can't do it.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel

from ..auth.config import auth_config
from ..auth.dependencies import User, bearer_scheme, require_auth
from ..auth.token_manager import token_manager
from ..database import get_db_context
from ..services import account_data as A

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/account", tags=["account"])


def _app_bearer(token: str, user_id: int) -> bool:
    payload = token_manager.decode_token(token)
    if not payload or payload.token_type != "mcp" or not payload.jti:
        return False   # OAuth client access tokens carry no jti and no row
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT native_app, user_id, revoked_at FROM mcp_tokens WHERE id = %s",
            (payload.jti,)).fetchone()
    # `native_app` is set only by the two native sign-in routes (m174). The
    # client name is a label any token holder could once choose.
    return bool(row and not row["revoked_at"] and row["user_id"] == user_id
                and row["native_app"] is True)


async def owner_credential(user: User, session_token: Optional[str],
                           credentials: Optional[HTTPAuthorizationCredentials]) -> Optional[Literal["web", "ios"]]:
    """Which of the person's own app credentials this request carries: the
    web session cookie ('web'), the iOS app's bearer token ('ios'), or
    neither (None). The cookie is checked first; a stale or someone else's
    cookie doesn't count, and the bearer is then tried."""
    from starlette.concurrency import run_in_threadpool
    if session_token:
        payload = token_manager.decode_token(session_token)
        if payload and payload.token_type == "session" \
                and (payload.email or "").lower() in {(user.email or "").lower(),
                                                       (user.login_email or "").lower()}:
            try:
                revoked = await run_in_threadpool(token_manager.session_is_revoked, payload.jti)
            except Exception:  # noqa: BLE001 — unknown is not "web"
                revoked = True
            if not revoked:
                return "web"
    if credentials:
        if await run_in_threadpool(_app_bearer, credentials.credentials, user.user_id):
            return "ios"
    return None


OWNER_REFUSED = "Open Autome and sign in to do this."


async def require_account_owner(
    user: User = Depends(require_auth),
    session_token: Optional[str] = Cookie(None, alias="fulldna_session"),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> User:
    """require_auth, and the credential is the person's own app session."""
    if await owner_credential(user, session_token, credentials):
        return user
    raise HTTPException(status_code=403, detail=OWNER_REFUSED)


async def require_account_owner_via(
    user: User = Depends(require_auth),
    session_token: Optional[str] = Cookie(None, alias="fulldna_session"),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> tuple[User, Literal["web", "ios"]]:
    """require_account_owner, and which credential it accepted."""
    via = await owner_credential(user, session_token, credentials)
    if not via:
        raise HTTPException(status_code=403, detail=OWNER_REFUSED)
    return user, via


# ─── Export ───────────────────────────────────────────────────────────


@router.post("/export", status_code=202)
def start_export(user: User = Depends(require_account_owner)) -> dict:
    from ..middleware.rate_limit import hit_user
    ok, retry = hit_user(user.user_id, "POST", "/api/account/export")
    if not ok:
        raise HTTPException(status_code=429, detail="Too many exports in the last hour. Try again later.",
                            headers={"Retry-After": str(retry)})
    with get_db_context() as conn:
        A.sweep_exports(conn)
        export_id = A.start_export(conn, user.user_id)
        status = A.export_status(conn, user.user_id, export_id)
    if status and status["status"] == "pending":
        A.in_background(A.run_export, get_db_context, export_id, as_user_id=user.user_id)
    return status or {"id": export_id, "status": "pending"}


@router.get("/export")
def latest_export(user: User = Depends(require_account_owner)) -> dict:
    with get_db_context() as conn:
        A.sweep_exports(conn)
        return {"export": A.export_status(conn, user.user_id)}


@router.get("/export/{export_id}")
def get_export(export_id: str, user: User = Depends(require_account_owner)) -> dict:
    with get_db_context() as conn:
        s = A.export_status(conn, user.user_id, export_id)
    if not s:
        raise HTTPException(status_code=404, detail="No such export.")
    return s


@router.get("/export/{export_id}/download")
def download_export(export_id: str, user: User = Depends(require_account_owner)):
    with get_db_context() as conn:
        path = A.claim_download(conn, user.user_id, export_id)
    if path is None:
        raise HTTPException(status_code=404, detail="This export has already been downloaded or has expired.")

    from ..services import blob_store
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    resp = blob_store.upload_http_response(
        path,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="autome-export-{day}.zip"',
            "Cache-Control": "no-store",
        },
        root=A.upload_root(),
        delete_after=True,
    )
    if resp is None:
        raise HTTPException(status_code=404, detail="This export has already been downloaded or has expired.")
    return resp


# ─── Delete ───────────────────────────────────────────────────────────


class DeleteRequest(BaseModel):
    confirm: str


@router.post("/delete", status_code=202)
def delete_account(body: DeleteRequest, request: Request, response: Response,
                   user: User = Depends(require_account_owner)) -> dict:
    typed = (body.confirm or "").strip().lower()
    if not typed or typed not in {(user.email or "").lower(), (user.login_email or "").lower()} - {""}:
        raise HTTPException(status_code=400, detail="Type your email address exactly to confirm.")
    deletion_id = A.request_own_deletion(get_db_context, user.user_id)

    # End this session too. Its jti is kept with no owner, so the cookie
    # can't come back to life if the address signs up again.
    session = request.cookies.get(auth_config.cookie_name)
    if session:
        payload = token_manager.decode_token(session)
        if payload and payload.token_type == "session":
            try:
                token_manager.revoke_session(payload, None)
            except Exception:  # noqa: BLE001
                logger.exception("account: could not revoke the current session")
    response.delete_cookie(
        key=auth_config.cookie_name,
        httponly=auth_config.cookie_httponly,
        secure=auth_config.cookie_secure,
        samesite=auth_config.cookie_samesite,
        domain=auth_config.cookie_domain,
    )
    logger.info("account: deletion %s requested by user %s", deletion_id, user.user_id)
    A.in_background(A.run_deletion, get_db_context, deletion_id)
    return {"status": "deleting"}
