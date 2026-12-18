"""Granting sign-in access: the one place an access_grants row is written.

Waitlist approval writes through here, and invitations (HUD-18) should too,
so access_granted (HUD-24) fires for every grant from one spot. The caller
owns the transaction and calls auth_config.forget_grants() after commit.
"""

from __future__ import annotations

from typing import Optional

from . import analytics, funnel

GRANT_SOURCES = {"admin", "invite", "waitlist"}


def grant_access(conn, email: str, granted_by: Optional[str], source: str,
                 *, has_inviter: bool = False) -> bool:
    """Insert a live grant for `email` unless one exists. True if inserted."""
    if source not in GRANT_SOURCES:
        raise ValueError(f"unknown grant source {source!r}")
    email = (email or "").strip().lower()
    if not email:
        return False
    row = conn.execute(
        "INSERT INTO access_grants (email, granted_by, source, analytics_id) "
        "SELECT %s, %s, %s, %s WHERE NOT EXISTS "
        "(SELECT 1 FROM access_grants WHERE lower(email) = %s AND revoked_at IS NULL) "
        "RETURNING id",
        (email, granted_by, source, analytics.id_for_new_row(conn, email), email)).fetchone()
    if row:
        funnel.track(None, "access_granted", email=email, source=source, has_inviter=bool(has_inviter))
    return bool(row)
