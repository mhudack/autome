"""Invite codes (HUD-18): issue, mint, redeem, revoke.

A person gets three single-use codes when they activate (their first AI answer
that draws on two of their own sources — stream A's activation calls
`issue_for_activation`). Operators mint batches for launch. Redeeming a code
grants access at once: one transaction locks the code, writes the
access_grants row (source 'invite', traceable to the inviter and the code) and
marks the code used.

Codes are 8 characters from an alphabet without look-alikes (no 0/O, 1/I/L,
U), so a code read aloud or typed from a screenshot still works.

Every failure answers the same: a code that doesn't exist, was used, expired
or was revoked all say INVALID, so trying codes teaches nothing beyond
"this one doesn't work" (and the public routes are rate-limited).
"""

from __future__ import annotations

import logging
import re
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from ..auth.config import auth_config
from ..database import get_db_context
from . import analytics, db_context

logger = logging.getLogger(__name__)

ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LEN = 8
CODE_RE = re.compile(rf"^[{ALPHABET}]{{{CODE_LEN}}}$")
DEFAULT_DAYS = 30
PER_ACTIVATION = 3
INVALID = "This invitation isn't valid. It may have been used or expired."
SHARE_BASE = os.getenv("FRONTEND_URL", "https://example.com").rstrip("/") + "/?invite="


def new_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))


def normalize(code: Optional[str]) -> Optional[str]:
    """Upper-case, strip spaces and dashes; None unless it can be a code."""
    if not code:
        return None
    c = re.sub(r"[\s-]", "", str(code)).upper()
    return c if CODE_RE.match(c) else None


def code_state(row: dict, now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    if row.get("redeemed_at"):
        return "joined"
    if row.get("revoked_at"):
        return "revoked"
    exp = row.get("expires_at")
    if exp is not None:
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= now:
            return "expired"
    return "unused"


def _insert_codes(conn, n: int, *, inviter_user_id=None, minted_by=None,
                  reason: str, label=None, days: int = DEFAULT_DAYS) -> list[str]:
    expires = datetime.now(timezone.utc) + timedelta(days=days)
    out: list[str] = []
    while len(out) < n:
        code = new_code()
        row = conn.execute(
            "INSERT INTO invite_codes (code, inviter_user_id, minted_by, reason, label, expires_at) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (code) DO NOTHING RETURNING code",
            (code, inviter_user_id, minted_by, reason, label, expires)).fetchone()
        if row:   # a collision (one in ~10^11) just draws again
            out.append(code)
    return out


def issue_for_activation(user_id: int) -> list[str]:
    """Three codes for someone who just activated. Idempotent: a person who
    already has activation codes gets none (returns []). Never raises — it runs
    inside activation, which must not fail because of invites."""
    try:
        with db_context.maybe_as_user(user_id), get_db_context() as conn:
            # Serialize per person, so two activations racing can't both pass
            # the "has none yet" check.
            conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (5418, int(user_id)))
            have = conn.execute(
                "SELECT 1 FROM invite_codes WHERE inviter_user_id = %s AND reason = 'activation' LIMIT 1",
                (user_id,)).fetchone()
            if have:
                conn.commit()
                return []
            codes = _insert_codes(conn, PER_ACTIVATION, inviter_user_id=user_id, reason="activation")
            conn.commit()
        analytics.capture_user(user_id, "invite_issued",
                               {"count": len(codes), "reason": "activation", "label_present": False})
        return codes
    except Exception:
        logger.exception("invites: could not issue activation codes for user %s", user_id)
        return []


def mint(count: int, *, minted_by: str, label: Optional[str] = None,
         days: int = DEFAULT_DAYS) -> tuple[list[str], datetime]:
    """Operator batch: `count` codes, optionally labeled (e.g. 'launch-hn')."""
    with get_db_context() as conn:
        codes = _insert_codes(conn, count, minted_by=minted_by, reason="operator",
                              label=label, days=days)
        conn.commit()
    analytics.capture_email(minted_by, "invite_issued",
                      {"count": len(codes), "reason": "operator", "label_present": bool(label)})
    return codes, datetime.now(timezone.utc) + timedelta(days=days)


def record_grant(email: str, *, source: str, has_inviter: bool) -> None:
    """The access_granted funnel event, from every place a grant is written
    in this stream (redeem, waitlist approval)."""
    analytics.capture_email(email, "access_granted",
                      {"source": source, "has_inviter": has_inviter})


@dataclass
class Redeemed:
    outcome: str                  # 'granted' | 'already_admitted' | 'invalid'
    inviter_user_id: Optional[int] = None


def redeem(code: Optional[str], email: str, *, path: str) -> Redeemed:
    """Grant `email` access with `code`. One transaction: lock the code row,
    check it's live, write the grant, mark the code used. An address that can
    already sign in doesn't spend a code. `email` must be one Google verified
    (the sign-in callback, or a waitlist token) — never a typed address."""
    email = (email or "").strip().lower()
    c = normalize(code)
    if not c or not email:
        return Redeemed("invalid")
    # Under OPEN_SIGNUPS, anyone not revoked is already admitted; an invite
    # code must never un-revoke a revoked address.
    if auth_config.open_signups:
        return Redeemed("already_admitted") if auth_config.is_email_allowed(email) else Redeemed("invalid")
    if auth_config.is_email_allowed(email):
        return Redeemed("already_admitted")

    now = datetime.now(timezone.utc)
    with db_context.auth_bound(key=("invite_codes", c), source="presented"), get_db_context() as conn:
        row = conn.execute(
            "SELECT code, inviter_user_id, reason, created_at, expires_at, revoked_at, redeemed_at "
            "FROM invite_codes WHERE code = %s FOR UPDATE", (c,)).fetchone()
        if not row or code_state(dict(row), now) != "unused":
            conn.commit()
            return Redeemed("invalid")
        # The cache may be a minute old: check the table itself under the lock.
        live = conn.execute(
            "SELECT 1 FROM access_grants WHERE lower(email) = %s AND revoked_at IS NULL",
            (email,)).fetchone()
        if live:
            conn.commit()
            return Redeemed("already_admitted")
        # Another code for the same address may be redeeming at this moment;
        # the live-email unique index decides, and the loser spends nothing.
        grant = conn.execute(
            "INSERT INTO access_grants (email, granted_by, source, inviter_user_id, invite_code, analytics_id) "
            "VALUES (%s, %s, 'invite', %s, %s, %s) "
            "ON CONFLICT (lower(email)) WHERE revoked_at IS NULL DO NOTHING RETURNING id",
            (email, f"invite:{c}", row["inviter_user_id"], c,
             analytics.id_for_new_row(conn, email))).fetchone()
        if not grant:
            conn.commit()
            return Redeemed("already_admitted")
        conn.execute(
            "UPDATE invite_codes SET redeemed_at = now(), redeemed_email = %s, grant_id = %s "
            "WHERE code = %s", (email, grant["id"], c))
        # A waitlist entry for this address is settled by the invite, and
        # counts as an approval in the funnel like one an operator makes
        # (HUD-56): without the event, people who waited and then got an
        # invite vanished between waitlist_joined and access_granted.
        from ..routers.waitlist import FIT_SQL
        waited = conn.execute(
            "UPDATE waitlist SET status = 'approved', approved_at = now(), approved_by = %s, "
            "declined_at = NULL, declined_by = NULL, revoked_at = NULL, revoked_by = NULL, "
            "updated_at = now() WHERE lower(email) = %s AND status IN ('pending', 'declined', 'revoked') "
            f"RETURNING created_at, {FIT_SQL} AS fit_score",
            (f"invite:{c}", email)).fetchone()
        conn.commit()
    auth_config.forget_grants()

    created = row["created_at"]
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    analytics.capture_email(email, "invite_accepted", {
        "path": path,
        "days_since_issued": (now - created).days if created else None,
        # Activation codes exist only because their sender activated.
        "inviter_activated": row["reason"] == "activation",
    })
    record_grant(email, source="invite", has_inviter=row["inviter_user_id"] is not None)
    if waited:
        from ..routers.waitlist import _bucket_fit
        joined = waited["created_at"]
        if joined is not None and joined.tzinfo is None:
            joined = joined.replace(tzinfo=timezone.utc)
        analytics.capture_email(email, "waitlist_approved", {
            "days_waited": (now - joined).days if joined else None,
            "fit_score_bucket": _bucket_fit(int(waited["fit_score"] or 0)),
            "source": "invite",
        })
    return Redeemed("granted", row["inviter_user_id"])


def first_names(emails: list[str], inviter_id: int) -> dict[str, str]:
    """{lowercase address: first name} for people who joined with this
    inviter's codes. The name is in another person's row, so it takes a reason
    of its own, and the policy holds it to this inviter's redeemers."""
    if not emails:
        return {}
    from .bio_age_card import safe_first_name
    with db_context.cross_user("invite.redeemed_names", subject=inviter_id), get_db_context() as conn:
        rows = conn.execute(
            "SELECT lower(email) AS email, name FROM users WHERE lower(email) = ANY(%s)",
            ([e.lower() for e in emails],)).fetchall()
    return {r["email"]: safe_first_name(r["name"]) or "" for r in rows}


def inviter_first_name(code: Optional[str]) -> Optional[str]:
    """For the accept screen: who sent this (first name only), if the code is
    live and came from a person. None otherwise — same as an invalid code."""
    c = normalize(code)
    if not c:
        return None
    with db_context.auth_bound(key=("invite_codes", c), source="presented"), get_db_context() as conn:
        row = conn.execute(
            "SELECT i.inviter_user_id, i.created_at, i.expires_at, i.revoked_at, i.redeemed_at, "
            "u.name FROM invite_codes i LEFT JOIN users u ON u.id = i.inviter_user_id "
            "WHERE i.code = %s", (c,)).fetchone()
    if not row or code_state(dict(row)) != "unused":
        return None
    # Unsafe or missing: a live code with no name to show (HUD-41), not an invalid one.
    from .bio_age_card import safe_first_name
    return safe_first_name(row["name"]) or ""


def is_live(code: Optional[str]) -> bool:
    c = normalize(code)
    if not c:
        return False
    with db_context.auth_bound(key=("invite_codes", c), source="presented"), get_db_context() as conn:
        row = conn.execute(
            "SELECT created_at, expires_at, revoked_at, redeemed_at FROM invite_codes WHERE code = %s",
            (c,)).fetchone()
    return bool(row) and code_state(dict(row)) == "unused"
