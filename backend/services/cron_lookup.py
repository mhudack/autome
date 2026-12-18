"""A cron job names the account it runs for by address; find its id (HUD-438)."""

from __future__ import annotations

from typing import Optional

from . import db_context


def person_by_address(email: str) -> Optional[dict]:
    """{"id": ...} for this address, or None. Under its reason: there is no person yet."""
    from ..database import get_db_context
    with db_context.cross_user("cron.find_person"), get_db_context() as conn:
        row = conn.execute("SELECT id FROM users WHERE lower(email) = lower(%s)", (email,)).fetchone()
    return dict(row) if row else None
