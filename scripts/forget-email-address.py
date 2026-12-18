#!/usr/bin/env python3
"""Delete one person's email records, on their request (HUD-55).

For someone who asked to delete their account or to leave the waitlist: the
privacy policy promises our records of the emails we sent them go within 30
days. Operators only, on the machine:

    gosu daniel /app/.venv/bin/python /data/FullDNA/scripts/forget-email-address.py \\
        --email person@example.com [--user-id 42] [--yes]

Without --yes it reports what it would delete and changes nothing. Deletes
their outbox rows, delivery events and unsubscribe preferences; keeps their
address on the do-not-email list if it bounced or complained, which is the
exception the policy states. See backend/services/mail/forget.py.

It does not remove the waitlist row or the account; that is a separate step
(account deletion is HUD-34). Prints counts only.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import backend.db_owner  # noqa: E402,F401  (the schema owner: before anything opens the pool)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--email", required=True, help="the address the emails went to")
    ap.add_argument("--user-id", type=int, default=None, help="their user id, if they have an account")
    ap.add_argument("--yes", action="store_true", help="delete (otherwise a dry run)")
    args = ap.parse_args()

    from backend.database import get_db_context
    from backend.services.mail import forget_address

    with get_db_context() as conn:
        counts = forget_address(conn, args.email, args.user_id)
        if args.yes:
            conn.commit()
            print(f"deleted: {counts}")
        else:
            conn.rollback()
            print(f"dry run, nothing deleted (re-run with --yes): would delete {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
