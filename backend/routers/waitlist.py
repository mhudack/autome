"""The waitlist (HUD-17) and its approvals.

Someone Google sign-in turns away used to get "That Google account isn't on
the invitation list" and a dead end. The callback now sends them to /waitlist
with a short-lived signed token carrying the address Google verified; the form
there (or a "Join the waitlist" button on the landing page, with a typed
address) posts a short survey here.

Public by necessity, so: strict validation against fixed keys, a per-IP rate
limit, the same {ok: true} for a new or a repeated address (no enumeration, no
position in line). Anyone, anywhere may join; country is optional.

Operators review and approve from /api/admin/waitlist; approving grants access
through access_grants (HUD-16), which sign-in reads within a minute.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from ..auth.config import auth_config
from ..auth.dependencies import User, require_operator_hidden
from ..auth.token_manager import TokenPayload, token_manager
from ..utils import oauth_binding
from ..database import get_db_context, purge_expired_oauth_states
from ..services.access import grant_access
from ..services import db_context
from ..services import analytics
from ..services import mail

logger = logging.getLogger(__name__)

router = APIRouter(tags=["waitlist"])

TRACK_KEYS = (
    "apple_watch", "apple_health", "oura", "withings", "garmin", "whoop",
    "fitbit", "google_health", "samsung_health", "strava", "strong",
    "myfitnesspal", "cronometer", "macrofactor", "other", "nothing",
)
CHANNEL_KEYS = ("utm_source", "utm_medium", "utm_campaign", "utm_term",
                "utm_content", "ref", "landing_referrer_host")
# ISO 3166-1 alpha-2.
COUNTRIES = frozenset("""
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW
BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI
FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN
IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME
MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF
PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV
SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE
YT ZA ZM ZW
""".split())
INVITE_RE = re.compile(r"^[A-Za-z0-9-]{4,32}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,63}$")

# How many things someone tracks ("Nothing yet" isn't one). The approvals
# page filters on it: "approve 50 people who track two or more things".
TRACKS_COUNT_SQL = """(SELECT count(*) FROM jsonb_array_elements_text(tracks) t
                       WHERE t <> 'nothing')"""

# Fit for an early cohort: the data this product does most with. Computed in
# SQL so the admin list can sort and page on it.
FIT_SQL = """(
    (CASE WHEN jsonb_exists(tracks, 'oura') THEN 2 ELSE 0 END)
  + (CASE WHEN jsonb_exists(tracks, 'withings') THEN 2 ELSE 0 END)
  + (CASE WHEN has_blood_test THEN 2 ELSE 0 END)
  + (CASE WHEN ai IN ('claude', 'both') THEN 1 ELSE 0 END)
  + (CASE WHEN has_dna_file OR has_wgs THEN 1 ELSE 0 END)
  + LEAST(2, (SELECT count(*) FROM jsonb_array_elements_text(tracks) t
              WHERE t NOT IN ('oura', 'withings', 'nothing')))
)"""


class WaitlistJoin(BaseModel):
    email: Optional[str] = Field(None, max_length=254)   # used when token is absent; ignored when token is present
    name: Optional[str] = Field(None, max_length=200)   # accepted, ignored
    token: Optional[str] = Field(None, max_length=4096)
    tracks: list[str] = Field(..., min_length=1, max_length=len(TRACK_KEYS))
    tracks_other: Optional[str] = Field(None, max_length=40)
    ai: Literal["claude", "chatgpt", "both", "neither"]
    has_blood_test: bool = False
    has_dna_file: bool = False
    has_wgs: bool = False
    country: Optional[str] = Field(None, max_length=2)
    channel_first: Optional[dict] = None
    channel_last: Optional[dict] = None
    # The first contract named the first-touch channel `channel`; still read.
    channel: Optional[dict] = None
    invite_code: Optional[str] = Field(None, max_length=64)
    entry: Literal["refused_signin", "landing", "direct"] = "direct"


def _clean_channel(raw: Optional[dict]) -> dict:
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k in CHANNEL_KEYS:
        v = raw.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()[:100]
    return out


def _bucket_fit(score: int) -> str:
    return "high" if score >= 5 else "medium" if score >= 3 else "low"


# ─── The token (HUD-105) ──────────────────────────────────────────────
#
# The waitlist token is the Google-verified address of a refused sign-in. It
# is good only in the browser that came back from Google (a binding cookie;
# utils/oauth_binding.py), for fifteen minutes, and once: joining the
# waitlist or redeeming an invite spends it. A spent token's id is kept in
# oauth_states until the token would have expired anyway, and the sweep there
# removes it. Reading the address back (/api/waitlist/token) doesn't spend it.

SPENT_FLOW = "waitlist_spent"


def _spent_key(payload: TokenPayload) -> str:
    return f"waitlist:{payload.jti}"


def token_holder(request: Request, token: Optional[str]) -> tuple[Optional[TokenPayload], Optional[str]]:
    """(payload, None) if this request may use the waitlist token, else
    (None, why not). Refusals are logged by reason, never with the token or
    the address."""
    payload = token_manager.decode_waitlist_token(token) if token else None
    refusal = None
    if not payload:
        refusal = "invalid_token"   # garbage, another kind of token, or expired
    elif not payload.jti:
        refusal = "unbound_token"   # minted before HUD-105
    else:
        refusal = oauth_binding.waitlist_refusal(request, payload.binding)
    if refusal is None:
        with db_context.auth_bound(key=("oauth_states", _spent_key(payload)), source="waitlist_token"), get_db_context() as conn:
            if conn.execute("SELECT 1 FROM oauth_states WHERE state = %s AND flow = %s",
                            (_spent_key(payload), SPENT_FLOW)).fetchone():
                refusal = "spent"
    if refusal:
        logger.warning("waitlist token refused | reason=%s", refusal)
        return None, refusal
    return payload, None


def spend_token(conn, payload: TokenPayload) -> bool:
    """Mark the token used, in the caller's transaction. False if it already
    was: of two requests racing with one token, one wins."""
    purge_expired_oauth_states(conn)
    return conn.execute(
        "INSERT INTO oauth_states (state, expires_at, flow, params) VALUES (%s, %s, %s, '{}') "
        "ON CONFLICT (state) DO NOTHING RETURNING state",
        (_spent_key(payload), payload.exp, SPENT_FLOW),
    ).fetchone() is not None


def unspend_token(conn, payload: TokenPayload) -> None:
    conn.execute("DELETE FROM oauth_states WHERE state = %s AND flow = %s",
                 (_spent_key(payload), SPENT_FLOW))


# ─── Public ───────────────────────────────────────────────────────────


class TokenBody(BaseModel):
    token: str = Field(..., max_length=4096)


@router.post("/api/waitlist/token")
def waitlist_token(body: TokenBody, request: Request):
    """Who a refused sign-in was, so the form can show the address Google
    verified instead of asking for it. A body, not a query string: the token
    stays out of URLs and logs (the redirect carries it in a #fragment)."""
    payload, _ = token_holder(request, body.token)
    if not payload:
        raise HTTPException(400, "invalid or expired")
    return {"email": payload.email, "name": payload.name}


@router.post("/api/waitlist")
def join_waitlist(body: WaitlistJoin, request: Request, response: Response):
    country = (body.country or "").strip().upper() or None
    if country and country not in COUNTRIES:
        raise HTTPException(422, "invalid_country")

    payload = None
    if body.token:
        payload, _ = token_holder(request, body.token)
        if not payload:
            raise HTTPException(422, "token_expired")
        email, name, verified = payload.email.strip().lower(), (payload.name or None), True
    else:
        email = (body.email or "").strip().lower()
        if not EMAIL_RE.match(email):
            raise HTTPException(422, "invalid_email")
        name, verified = None, False

    tracks = []
    for t in body.tracks:
        if t not in TRACK_KEYS:
            raise HTTPException(422, "invalid_tracks")
        if t not in tracks:
            tracks.append(t)
    if "nothing" in tracks and len(tracks) > 1:
        raise HTTPException(422, "invalid_tracks")
    tracks_other = (body.tracks_other or "").strip()[:40] or None
    if "other" not in tracks:
        tracks_other = None

    invite = (body.invite_code or "").strip()
    invite = invite if INVITE_RE.match(invite) else None
    first = _clean_channel(body.channel_first or body.channel)
    last = _clean_channel(body.channel_last) or None
    if invite:
        first = {**first, "source": "invite"}

    if payload is not None:
        db_context.bind_auth_for_request(email=email, key=("oauth_states", _spent_key(payload)), source="waitlist_token")
    else:
        db_context.bind_auth_for_request(email=email, source="waitlist_email")
    with get_db_context() as conn:
        if payload is not None:
            # Spent in the same transaction as the join (HUD-105): a validation
            # error above leaves the token usable, and a join that fails below
            # rolls the spend back with it.
            if not spend_token(conn, payload):
                logger.warning("waitlist token refused | reason=spent")
                raise HTTPException(422, "token_expired")
        else:
            existing = conn.execute(
                "SELECT email_verified, status FROM waitlist WHERE lower(email) = %s",
                (email,)).fetchone()
            # Without a Google token, a typed address proves nothing: it must not
            # overwrite answers someone signed in with Google gave, or a row
            # that's already been reviewed. Same answer either way.
            if existing and (existing["email_verified"] or existing["status"] != "pending"):
                return {"ok": True}
        # A new row adopts the id its address already has (HUD-125); an
        # existing row keeps its own, which RETURNING gives back.
        new_id = analytics.id_for_new_row(conn, email)
        row = conn.execute(
            """
            INSERT INTO waitlist (email, name, email_verified, tracks, tracks_other, ai,
                                  has_blood_test, has_dna_file, has_wgs, country,
                                  channel_first, channel_last, invite_code, analytics_id)
            VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s)
            ON CONFLICT ((lower(email))) DO UPDATE SET
                name = COALESCE(EXCLUDED.name, waitlist.name),
                email_verified = waitlist.email_verified OR EXCLUDED.email_verified,
                tracks = EXCLUDED.tracks,
                tracks_other = EXCLUDED.tracks_other,
                ai = EXCLUDED.ai,
                has_blood_test = EXCLUDED.has_blood_test,
                has_dna_file = EXCLUDED.has_dna_file,
                has_wgs = EXCLUDED.has_wgs,
                country = COALESCE(EXCLUDED.country, waitlist.country),
                -- first touch stays first; the latest visit is channel_last
                -- first touch stays first, except that an invite always wins
                -- attribution
                channel_first = CASE
                    WHEN waitlist.channel_first = '{}'::jsonb THEN EXCLUDED.channel_first
                    WHEN EXCLUDED.invite_code IS NOT NULL
                         AND COALESCE(waitlist.channel_first->>'source', '') <> 'invite'
                        THEN waitlist.channel_first || '{"source": "invite"}'::jsonb
                    ELSE waitlist.channel_first END,
                channel_last = COALESCE(EXCLUDED.channel_last, EXCLUDED.channel_first),
                invite_code = COALESCE(waitlist.invite_code, EXCLUDED.invite_code),
                updated_at = now()
            RETURNING id, (updated_at = created_at) AS inserted, analytics_id
            """,
            (email, name, verified, json.dumps(tracks), tracks_other, body.ai,
             body.has_blood_test, body.has_dna_file, body.has_wgs, country,
             json.dumps(first), json.dumps(last) if last else None, invite, new_id),
        ).fetchone()
        # The confirmation (HUD-55): on the first join only, in this
        # transaction, keyed to the row so a retried request can't mail twice.
        # Changing your answers later sends nothing.
        if row and row["inserted"]:
            try:
                mail.enqueue(conn, "waitlist_confirmation", email, dedupe_key=f"waitlist:{row['id']}")
            except ValueError:
                # An address our mail check refuses: they're on the list either
                # way; the join mustn't fail over the email.
                logger.warning("waitlist: confirmation not queued for waitlist id %s", row["id"])
        conn.commit()
    mail.kick_after_commit()

    props = {
        "entry": body.entry,
        "country": country,
        "tracks_count": len([t for t in tracks if t != "nothing"]),
        "ai": body.ai,
        "has_blood_test": body.has_blood_test,
        "has_dna_file": body.has_dna_file,
        "has_wgs": body.has_wgs,
        "invite_code_present": bool(invite),
        "first_time": bool(row and row["inserted"]),
        "email_verified": verified,
    }
    # Only an address Google verified is treated as an identified person; a
    # typed one could be anyone's, so it doesn't set person properties.
    if verified:
        props["$set_once"] = {k: v for k, v in {
            "initial_utm_source": first.get("utm_source"),
            "initial_utm_campaign": first.get("utm_campaign"),
        }.items() if v}
    aid = (dict(row).get("analytics_id") if row else None) or new_id
    if aid and analytics.is_safe_id(aid):
        analytics.capture(aid, "waitlist_joined", props)
    if payload is not None:
        oauth_binding.clear_waitlist(response)   # the token is spent; so is its pair
    # Same answer whether new, repeated or already admitted: nothing to learn.
    # analytics_id (HUD-125) is only returned for a Google-verified address so
    # a typed address never links a visitor to another person's analytics id.
    if verified:
        return {"ok": True, "analytics_id": aid}
    return {"ok": True}


# ─── Operators ────────────────────────────────────────────────────────


@router.get("/api/admin/waitlist")
def list_waitlist(
    user: User = Depends(require_operator_hidden),
    status: Optional[Literal["pending", "approved", "declined", "revoked"]] = None,
    tracks: Optional[str] = Query(None, max_length=32),
    tracks_min: Optional[int] = Query(None, ge=0, le=len(TRACK_KEYS)),
    has_blood_test: Optional[bool] = None,
    ai: Optional[Literal["claude", "chatgpt", "both", "neither"]] = None,
    utm_source: Optional[str] = Query(None, max_length=100),
    invite: Optional[bool] = None,
    country: Optional[str] = Query(None, min_length=2, max_length=2),
    email_verified: Optional[bool] = None,
    limit: int = Query(1000, ge=1, le=5000),
):
    where, params = [], []
    if status:
        where.append("status = %s"); params.append(status)
    if tracks:
        if tracks not in TRACK_KEYS:
            raise HTTPException(422, "invalid_tracks")
        where.append("jsonb_exists(tracks, %s)"); params.append(tracks)
    if tracks_min is not None:
        where.append(f"{TRACKS_COUNT_SQL} >= %s"); params.append(tracks_min)
    if has_blood_test is not None:
        where.append("has_blood_test = %s"); params.append(has_blood_test)
    if ai:
        where.append("ai = %s"); params.append(ai)
    if utm_source:
        where.append("channel_first->>'utm_source' = %s"); params.append(utm_source)
    if country:
        where.append("country = %s"); params.append(country.upper())
    if email_verified is not None:
        where.append("email_verified = %s"); params.append(email_verified)
    if invite is not None:
        where.append("invite_code IS NOT NULL" if invite else "invite_code IS NULL")
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with db_context.cross_user("op.waitlist"), get_db_context() as conn:
        rows = conn.execute(
            f"SELECT *, {FIT_SQL} AS fit_score, {TRACKS_COUNT_SQL} AS tracks_count "
            f"FROM waitlist {clause} "
            "ORDER BY fit_score DESC, created_at ASC LIMIT %s",
            (*params, limit)).fetchall()
        counts = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, count(*) AS n FROM waitlist GROUP BY status").fetchall()}

    def iso(v):
        return v.isoformat() if hasattr(v, "isoformat") else v
    return {
        "counts": {s: counts.get(s, 0) for s in ("pending", "approved", "declined", "revoked")},
        "rows": [{**{k: iso(v) for k, v in dict(r).items()}} for r in rows],
    }


class Ids(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=500)


@router.post("/api/admin/waitlist/approve")
def approve_waitlist(body: Ids, user: User = Depends(require_operator_hidden)):
    """Grant access to each row (idempotent: an approved row is skipped) and
    queue a "you're in" email to each, in the same transaction (HUD-19/55;
    keyed `approval:<waitlist id>`, so one per row ever, even across a
    revoke and re-approve).

    `emailed` lists the waitlist ids a message was queued for. `not_emailed`
    is [{id, reason}] for the rest:
      unverified      — Google didn't verify the address (typed, from before
                        HUD-54; it could be anyone's)
      emailed_before  — this row was emailed on an earlier approval
      suppressed      — the address bounced, complained, or is one the
                        outbox refuses outright
    `emails` lists every approved address, in the same order as `approved`."""
    approved, emailed, skipped = [], [], {}
    with db_context.cross_user("op.waitlist"), get_db_context() as conn:
        rows = conn.execute(
            f"SELECT id, email, email_verified, created_at, status, {FIT_SQL} AS fit_score "
            "FROM waitlist WHERE id = ANY(%s) AND status <> 'approved'",
            (list(body.ids),)).fetchall()
        for r in rows:
            # The one grant path for approvals (services/access.py), which also
            # fires access_granted. Invite redemption keeps its own insert: it
            # records the inviter and must be safe under concurrent redeems.
            granted = grant_access(conn, r["email"], user.email, "waitlist")
            conn.execute(
                "UPDATE waitlist SET status = 'approved', approved_at = now(), approved_by = %s, "
                "declined_at = NULL, declined_by = NULL, revoked_at = NULL, revoked_by = NULL, "
                "updated_at = now() WHERE id = %s",
                (user.email, r["id"]))
            try:
                q = mail.enqueue(conn, "waitlist_approved", r["email"], {"email": r["email"].lower()},
                                 dedupe_key=f"approval:{r['id']}")
                if q is None:
                    skipped[r["id"]] = "emailed_before"
                elif q.will_send:
                    emailed.append(r["id"])
                else:
                    skipped[r["id"]] = "suppressed"
            except ValueError:
                logger.warning("waitlist: approval email not queued for waitlist id %s", r["id"])
                skipped[r["id"]] = "suppressed"
            approved.append({**dict(r), "new_grant": bool(granted)})
        conn.commit()
    mail.kick_after_commit()
    auth_config.forget_grants()
    now = datetime.now(timezone.utc)
    for r in approved:
        created = r["created_at"]
        if created and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        analytics.capture_email(r["email"], "waitlist_approved", {
            "days_waited": (now - created).days if created else None,
            "fit_score_bucket": _bucket_fit(int(r["fit_score"] or 0)),
            "source": "waitlist",
        })
    return {"approved": [r["id"] for r in approved],
            "emails": [r["email"].lower() for r in approved],
            "emailed": emailed,
            "not_emailed": [{"id": r["id"], "reason": skipped[r["id"]]}
                            for r in approved if r["id"] in skipped]}


@router.post("/api/admin/waitlist/decline")
def decline_waitlist(body: Ids, user: User = Depends(require_operator_hidden)):
    """Quietly decline (no email). Doesn't revoke an existing grant."""
    with db_context.cross_user("op.waitlist"), get_db_context() as conn:
        rows = conn.execute(
            "UPDATE waitlist SET status = 'declined', declined_at = now(), declined_by = %s, "
            "updated_at = now() WHERE id = ANY(%s) AND status = 'pending' RETURNING id",
            (user.email, list(body.ids))).fetchall()
        conn.commit()
    return {"declined": [r["id"] for r in rows]}


@router.post("/api/admin/waitlist/revoke")
def revoke_waitlist(body: Ids, user: User = Depends(require_operator_hidden)):
    """Withdraw approvals: the row goes to 'revoked' and its grant is revoked,
    so sign-in refuses the address within the cache window (at once in this
    process). An operator's own address can't be locked out from here."""
    revoked = []
    with db_context.cross_user("op.waitlist"), get_db_context() as conn:
        rows = conn.execute(
            "SELECT id, email FROM waitlist WHERE id = ANY(%s) AND status = 'approved'",
            (list(body.ids),)).fetchall()
        for r in rows:
            if auth_config.is_operator(r["email"]):
                continue
            conn.execute(
                "UPDATE access_grants SET revoked_at = now() "
                "WHERE lower(email) = lower(%s) AND revoked_at IS NULL", (r["email"],))
            conn.execute(
                "UPDATE waitlist SET status = 'revoked', revoked_at = now(), revoked_by = %s, "
                "updated_at = now() WHERE id = %s", (user.email, r["id"]))
            revoked.append(r["id"])
        conn.commit()
    auth_config.forget_grants()
    return {"revoked": revoked}


# ─── Every grant (admin, waitlist, invite) ────────────────────────────


@router.get("/api/admin/access")
def list_access(user: User = Depends(require_operator_hidden),
                include_revoked: bool = False,
                source: Optional[Literal["admin", "invite", "waitlist"]] = None,
                limit: int = Query(1000, ge=1, le=5000)):
    """Who can sign in and why: source, who granted it, the inviter and code
    for an invite grant, first sign-in."""
    where, params = [], []
    if not include_revoked:
        where.append("g.revoked_at IS NULL")
    if source:
        where.append("g.source = %s"); params.append(source)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with db_context.cross_user("op.waitlist"), get_db_context() as conn:
        rows = conn.execute(
            "SELECT g.id, g.email, g.source, g.granted_by, g.created_at, g.revoked_at, "
            "g.first_sign_in_at, g.inviter_user_id, g.invite_code, u.email AS inviter_email "
            f"FROM access_grants g LEFT JOIN users u ON u.id = g.inviter_user_id {clause} "
            "ORDER BY g.created_at DESC LIMIT %s", (*params, limit)).fetchall()

    def iso(v):
        return v.isoformat() if hasattr(v, "isoformat") else v
    return {"rows": [{**{k: iso(v) for k, v in dict(r).items()},
                      "operator": auth_config.is_operator(r["email"])} for r in rows]}


@router.post("/api/admin/access/revoke")
def revoke_access(body: Ids, user: User = Depends(require_operator_hidden)):
    """Revoke grants by id. Operators' addresses are skipped: revoking your own
    access from your own admin page would lock you out of it."""
    revoked = []
    with db_context.cross_user("op.waitlist"), get_db_context() as conn:
        rows = conn.execute(
            "SELECT id, email FROM access_grants WHERE id = ANY(%s) AND revoked_at IS NULL",
            (list(body.ids),)).fetchall()
        for r in rows:
            if auth_config.is_operator(r["email"]):
                continue
            conn.execute("UPDATE access_grants SET revoked_at = now() WHERE id = %s", (r["id"],))
            conn.execute(
                "UPDATE waitlist SET status = 'revoked', revoked_at = now(), revoked_by = %s, "
                "updated_at = now() WHERE lower(email) = lower(%s) AND status = 'approved'",
                (user.email, r["email"]))
            revoked.append(r["id"])
        conn.commit()
    auth_config.forget_grants()
    return {"revoked": revoked}


class RevokeEmailBody(BaseModel):
    email: str = Field(..., max_length=254)


@router.post("/api/admin/access/revoke-email")
def revoke_access_email(body: RevokeEmailBody, user: User = Depends(require_operator_hidden)):
    """Revoke any address — including an OPEN_SIGNUPS account that never had a
    row in access_grants. Refuses operators so an admin cannot lock themselves
    out."""
    addr = (body.email or "").strip().lower()
    if not EMAIL_RE.match(addr):
        raise HTTPException(422, "invalid_email")
    if auth_config.is_operator(addr):
        raise HTTPException(400, "cannot_revoke_operator")
    actor = user.email
    with db_context.cross_user("op.waitlist"), get_db_context() as conn:
        live = conn.execute(
            "SELECT id FROM access_grants WHERE lower(email) = %s AND revoked_at IS NULL",
            (addr,)).fetchall()
        if not live:
            # Ensure a grant row exists so we can mark it revoked_at = now()
            # using only op.waitlist's existing INSERT + UPDATE grants.
            grant_access(conn, addr, actor, "admin")
        conn.execute(
            "UPDATE access_grants SET revoked_at = now() "
            "WHERE lower(email) = %s AND revoked_at IS NULL", (addr,))
        conn.execute(
            "UPDATE waitlist SET status = 'revoked', revoked_at = now(), revoked_by = %s, "
            "updated_at = now() WHERE lower(email) = %s AND status = 'approved'",
            (actor, addr))
        conn.commit()
    auth_config.forget_grants()
    return {"revoked": addr}


# ─── First sign-in of a granted address ───────────────────────────────


def note_sign_in(email: str) -> None:
    """Fire first_sign_in once per grant: the first successful sign-in of an
    address someone was granted. Called from the sign-in paths; never raises."""
    try:
        with get_db_context() as conn:
            row = conn.execute(
                "UPDATE access_grants SET first_sign_in_at = now() "
                "WHERE lower(email) = lower(%s) AND revoked_at IS NULL AND first_sign_in_at IS NULL "
                "RETURNING created_at, source",
                (email,)).fetchone()
            conn.commit()
        if row:
            created = row["created_at"]
            if created and created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            analytics.capture_email(email, "first_sign_in", {
                "days_since_approved": (datetime.now(timezone.utc) - created).days if created else None,
                "grant_source": row["source"],
            })
    except Exception as e:
        logger.error("waitlist: first sign-in bookkeeping failed | type=%s", type(e).__name__)   # the type only: a unique-key error's text carries the address (HUD-105)
