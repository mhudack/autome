"""Invite codes (HUD-18): the person's own codes, the public accept steps,
and operator batches. The logic is in services/invites.py."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from ..auth.dependencies import User, require_auth, require_operator_hidden
from ..database import get_db_context
from ..services import db_context
from ..services import invites as inv
from ..utils import oauth_binding
from . import waitlist as W

router = APIRouter(tags=["invites"])


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


# ─── The person's own codes (Settings → Invite) ───────────────────────


@router.get("/api/invites")
def my_invites(user: User = Depends(require_auth)):
    """Codes this person was given, newest first. For a used code, the first
    name of who joined (never their address)."""
    with get_db_context() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT code, created_at, expires_at, revoked_at, redeemed_at, redeemed_email "
            "FROM invite_codes WHERE inviter_user_id = %s ORDER BY created_at DESC, code",
            (user.user_id,)).fetchall()]
    names = inv.first_names([r["redeemed_email"] for r in rows if r["redeemed_email"]], user.user_id)
    now = datetime.now(timezone.utc)
    codes = []
    for r in rows:
        state = inv.code_state(r, now)
        codes.append({
            "code": r["code"],
            "state": state,                       # unused | joined | expired | revoked
            "created_at": _iso(r["created_at"]),
            "expires_at": _iso(r["expires_at"]),
            "redeemed_at": _iso(r["redeemed_at"]),
            "joined_name": (names.get((r["redeemed_email"] or "").lower()) or None) if state == "joined" else None,
            "share_url": inv.SHARE_BASE + r["code"] if state == "unused" else None,
        })
    return {
        "eligible": bool(rows),     # codes arrive with activation
        "remaining": sum(1 for c in codes if c["state"] == "unused"),
        "codes": codes,
    }


@router.post("/api/invites/{code}/revoke")
def revoke_my_invite(code: str, user: User = Depends(require_auth)):
    c = inv.normalize(code)
    with get_db_context() as conn:
        row = conn.execute(
            "UPDATE invite_codes SET revoked_at = now() WHERE code = %s AND inviter_user_id = %s "
            "AND revoked_at IS NULL AND redeemed_at IS NULL RETURNING code",
            (c, user.user_id)).fetchone() if c else None
        conn.commit()
    if not row:
        raise HTTPException(404, "Not found")
    return {"revoked": row["code"]}


# ─── Public: the accept screen ────────────────────────────────────────


class CodeBody(BaseModel):
    code: str = Field(..., max_length=64)


@router.post("/api/invites/lookup")
def lookup_invite(body: CodeBody):
    """Whether a code is usable, and who sent it (first name; empty for an
    operator's code), for the "You've been invited" screen. Rate-limited;
    a used, expired, revoked or unknown code all answer {valid: false}."""
    name = inv.inviter_first_name(body.code)
    if name is None:
        return {"valid": False}
    return {"valid": True, "inviter_first_name": name or None}


TOKEN_EXPIRED = "token_expired"   # the waitlist route's word for the same refusal


class RedeemBody(BaseModel):
    token: str = Field(..., max_length=4096)     # the waitlist token: an address Google verified
    code: str = Field(..., max_length=64)
    resume: Optional[str] = Field(None, max_length=128)


@router.post("/api/invites/redeem")
def redeem_invite(body: RedeemBody, request: Request, response: Response):
    """Accept a code for someone sign-in turned away (they hold a waitlist
    token, so the address is Google-verified). A typed address can't redeem.
    With `resume` (an OAuth front-door nonce bound to the same address), the
    answer carries where to go to finish connecting the AI.

    The token must be used in the browser it was minted for, and a code that
    is accepted spends it (HUD-105). It's spent before the code is tried, so
    two requests racing with one token can't both redeem, and handed back if
    the code is refused, so the person can still join the waitlist."""
    # A refused token is a sign-in problem, not a bad code: it says so, so
    # the page sends them back through Google with the code still in hand
    # instead of telling them a good invitation is dead.
    payload, _ = W.token_holder(request, body.token)
    if not payload:
        raise HTTPException(400, TOKEN_EXPIRED)
    db_context.bind_auth_for_request(email=payload.email, key=("oauth_states", W._spent_key(payload)),
                                     source="waitlist_token")
    with get_db_context() as conn:
        spent = W.spend_token(conn, payload)
        conn.commit()
    if not spent:
        raise HTTPException(400, TOKEN_EXPIRED)
    def give_back():
        with get_db_context() as conn:
            W.unspend_token(conn, payload)
            conn.commit()
    try:
        result = inv.redeem(body.code, payload.email, path="oauth" if body.resume else "waitlist")
    except Exception:
        give_back()   # nothing was redeemed: the token is still theirs to join with
        raise
    if result.outcome == "invalid":
        give_back()
        raise HTTPException(400, inv.INVALID)
    oauth_binding.clear_waitlist(response)
    out = {"ok": True}
    if body.resume:
        from .auth import resume_url_for
        url = resume_url_for(body.resume, payload.email)
        if url:
            out["resume_url"] = url
    return out


# ─── Operators ────────────────────────────────────────────────────────


class MintBody(BaseModel):
    count: int = Field(..., ge=1, le=500)
    label: Optional[str] = Field(None, max_length=60)
    expires_days: int = Field(inv.DEFAULT_DAYS, ge=1, le=365)


@router.post("/api/admin/invites")
def mint_invites(body: MintBody, user: User = Depends(require_operator_hidden)):
    label = (body.label or "").strip() or None
    with db_context.cross_user("op.invites"):
        codes, expires = inv.mint(body.count, minted_by=user.email, label=label, days=body.expires_days)
    return {"codes": codes, "label": label, "expires_at": expires.isoformat(),
            "share_urls": [inv.SHARE_BASE + c for c in codes]}


@router.get("/api/admin/invites")
def list_invites(user: User = Depends(require_operator_hidden),
                 label: Optional[str] = Query(None, max_length=60),
                 limit: int = Query(1000, ge=1, le=5000)):
    where, params = [], []
    if label:
        where.append("i.label = %s"); params.append(label)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with db_context.cross_user("op.invites"), get_db_context() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT i.code, i.reason, i.label, i.minted_by, i.created_at, i.expires_at, "
            "i.revoked_at, i.redeemed_at, i.redeemed_email, i.inviter_user_id, u.email AS inviter_email "
            f"FROM invite_codes i LEFT JOIN users u ON u.id = i.inviter_user_id {clause} "
            "ORDER BY i.created_at DESC, i.code LIMIT %s", (*params, limit)).fetchall()]
    now = datetime.now(timezone.utc)
    out = [{**{k: _iso(v) for k, v in r.items()}, "state": inv.code_state(r, now)} for r in rows]
    counts: dict[str, int] = {}
    for r in out:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    return {"counts": counts, "rows": out}


class CodesBody(BaseModel):
    codes: list[str] = Field(..., min_length=1, max_length=500)


@router.post("/api/admin/invites/revoke")
def revoke_invites(body: CodesBody, user: User = Depends(require_operator_hidden)):
    codes = [c for c in (inv.normalize(x) for x in body.codes) if c]
    if not codes:
        return {"revoked": []}
    with db_context.cross_user("op.invites"), get_db_context() as conn:
        rows = conn.execute(
            "UPDATE invite_codes SET revoked_at = now() WHERE code = ANY(%s) "
            "AND revoked_at IS NULL AND redeemed_at IS NULL RETURNING code",
            (codes,)).fetchall()
        conn.commit()
    return {"revoked": [r["code"] for r in rows]}
