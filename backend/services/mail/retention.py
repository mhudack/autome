"""How long email records are kept (privacy review, HUD-55). Daily.

    python -m backend.services.mail.retention      # once, from a shell with the app's env

Cron reaches it through the app (POST /api/internal/email/retention,
scripts/email-retention.sh), like the dispatcher and the events puller.

* Message bodies (html, text, headers) are cleared 30 days after the row
  reached a final status. The row keeps who, which kind, the subject and
  the outcome: the record of what was sent to whom, without the message.
* Outbox rows in a final status are deleted 13 months after they were
  created. Their events stay, unlinked (the foreign key sets NULL).
* Event payloads are reduced after 90 days to the type, the outbox id and
  the time received, and the recipient address is cleared.
* Suppressions: a hard bounce lifts after 24 months (set when it is written,
  dispatcher.suppress) and the row is deleted once it has; a complaint never
  lifts.

These periods are in the privacy policy's retention section; change both
together.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

BODY_DAYS = 30
OUTBOX_MONTHS = 13
EVENT_PAYLOAD_DAYS = 90
FINAL = ("sent", "failed", "suppressed", "unknown")


def run(conn) -> dict:
    """One pass. Commits."""
    out = {}
    out["bodies_cleared"] = len(conn.execute(
        "UPDATE email_outbox SET html = '', text = '', headers = '{}'::jsonb "
        "WHERE status = ANY(%s) AND COALESCE(sent_at, updated_at) < now() - make_interval(days => %s) "
        "AND (html <> '' OR text <> '' OR headers <> '{}'::jsonb) RETURNING id",
        (list(FINAL), BODY_DAYS)).fetchall())
    out["outbox_deleted"] = len(conn.execute(
        "DELETE FROM email_outbox WHERE status = ANY(%s) "
        "AND created_at < now() - make_interval(months => %s) RETURNING id",
        (list(FINAL), OUTBOX_MONTHS)).fetchall())
    out["events_reduced"] = len(conn.execute(
        "UPDATE email_events SET recipient = NULL, payload = jsonb_build_object("
        "'type', type, 'outbox_id', outbox_id, 'received_at', received_at) "
        "WHERE received_at < now() - make_interval(days => %s) "
        "AND (recipient IS NOT NULL OR payload - 'type' - 'outbox_id' - 'received_at' <> '{}'::jsonb) "
        "RETURNING id",
        (EVENT_PAYLOAD_DAYS,)).fetchall())
    out["suppressions_expired"] = len(conn.execute(
        "DELETE FROM email_suppressions WHERE expires_at IS NOT NULL AND expires_at <= now() "
        "RETURNING id").fetchall())
    conn.commit()
    logger.info("email retention: %s", out)
    return out


def run_sweep() -> dict:
    """run() on its own connection, under its reason: the daily cron's way in."""
    from ...database import get_db_context
    from .. import db_context
    with db_context.cross_user("mail.retention"), get_db_context() as conn:
        return run(conn)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    from ..secret_scrub import install_log_scrubbing
    install_log_scrubbing()
    from ...database import get_db_context
    with get_db_context() as c:
        print(run(c))
