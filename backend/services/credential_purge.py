"""Expired credentials and sign-in state, swept on the existing hourly job (HUD-438).

The purges on the sign-in paths still run, but from HUD-438 (c) they only see
the row the key matches or the person's own rows, so nothing there can remove
what an abandoned flow left behind. This does, under one registered reason.
It adds no schedule: backend/main.py's hourly account job calls it.

What it removes is what the request paths already remove: expired rows, and
nothing a live session or token depends on. Each table is its own transaction,
so one failure doesn't stop the others, and a failure is logged, never raised.
"""

from __future__ import annotations

import logging

from . import db_context

logger = logging.getLogger(__name__)

LOCK_TIMEOUT = "5s"
STATEMENT_TIMEOUT = "60s"


def sweep() -> None:
    from ..auth.token_manager import _purge_spent_grants
    from ..database import get_db_context, purge_expired_oauth_states

    def revoked(conn):
        conn.execute("DELETE FROM revoked_sessions WHERE expires_at < now()")

    with db_context.cross_user("auth.purge"):
        for name, step in (("oauth_states", purge_expired_oauth_states), ("spent grants", _purge_spent_grants),
                           ("revoked_sessions", revoked)):
            try:
                with get_db_context() as conn:
                    # A row a request holds costs this step, not the job.
                    conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
                    conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
                    step(conn)
                    conn.commit()
            except Exception as e:  # noqa: BLE001
                logger.error("credential purge: %s failed | type=%s", name, type(e).__name__)
