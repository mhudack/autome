#!/usr/bin/env python3
"""Delete again the accounts a backup restore brought back (HUD-34).

A restore puts back every account that was deleted after the backup was
taken, along with their data. Before restoring, save the deletion records
from the live database (they hold user ids only):

    psql "$DATABASE_URL" -Atc "SELECT user_id FROM account_deletions \\
        WHERE status = 'done'" > /data/tmp/deleted-user-ids.txt

Then, after the restore, operators only, on the machine:

    gosu daniel /app/.venv/bin/python /data/FullDNA/scripts/redo-deletions.py \\
        /data/tmp/deleted-user-ids.txt [--yes]

Without --yes it lists which of those ids have an account again and changes
nothing. With it, each one is deleted exactly as Settings → Delete does
(services/account_data.py), except no "account deleted" email is sent a
second time. Prints user ids and outcomes only. See
docs/account-deletion-runbook.md.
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
    ap.add_argument("ids_file", help="a file of user ids, one per line")
    ap.add_argument("--yes", action="store_true", help="delete (otherwise a dry run)")
    args = ap.parse_args()
    ids = [int(x) for x in Path(args.ids_file).read_text().split() if x.strip().isdigit()]

    from backend.database import get_db_context
    from backend.services import account_data as A

    if not args.yes:
        with get_db_context() as conn:
            back = [i for i in ids if conn.execute("SELECT 1 FROM users WHERE id = %s", (i,)).fetchone()]
        print(f"{len(ids)} ids; {len(back)} have an account again: {back}")
        print("dry run; pass --yes to delete them")
        return 0
    out = A.redo_deletions(get_db_context, ids, A.Effects(notify=False))
    for uid, outcome in sorted(out.items()):
        print(f"user {uid}: {outcome}")
    return 0 if all(v in ("deleted", "absent") for v in out.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
