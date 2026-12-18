"""Forgetting a person's email records (privacy review, HUD-55).

When someone asks to delete their account or leave the waitlist, the privacy
policy promises their email records go within 30 days. This deletes:

* email_outbox rows sent to the address, or carrying the user id;
* email_events for those rows, and any event whose recipient is the address;
* email_preferences for the address (and the user id).

It keeps email_suppressions: a bounced or complained-about address stays on
the do-not-email list (address, reason, date only), which is the one
exception the policy states. Deleting it would let a later signup mail an
address that asked never to hear from us.

Doesn't commit: the caller owns the transaction (account deletion, HUD-34,
should call this inside its own). Operators run it by hand with
scripts/forget-email-address.py.
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)


def forget_address(conn, address: str, user_id: Optional[int] = None) -> dict:
    address = (address or "").strip().lower()
    if not address and user_id is None:
        raise ValueError("an address or a user id is required")
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM email_outbox WHERE to_address = %s OR (%s::int IS NOT NULL AND user_id = %s::int)",
        (address, user_id, user_id)).fetchall()]
    events = conn.execute(
        "DELETE FROM email_events WHERE outbox_id = ANY(%s) OR (%s <> '' AND recipient = %s) RETURNING id",
        (ids, address, address)).fetchall()
    outbox = conn.execute(
        "DELETE FROM email_outbox WHERE id = ANY(%s) RETURNING id", (ids,)).fetchall()
    prefs = conn.execute(
        "DELETE FROM email_preferences WHERE (%s <> '' AND address = %s) "
        "OR (%s::int IS NOT NULL AND user_id = %s::int) RETURNING id",
        (address, address, user_id, user_id)).fetchall()
    out = {"outbox": len(outbox), "events": len(events), "preferences": len(prefs)}
    logger.info("email: forgot records%s: %s", f" for user {user_id}" if user_id is not None else "", out)
    return out
