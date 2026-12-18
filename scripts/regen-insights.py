import os
#!/usr/bin/env python3
"""Regenerate DNA insights, standalone and synchronous.

The API path (POST /api/dna/insights/regenerate) spawns a daemon thread inside
uvicorn; this script is for running the same generation from a shell — cron,
the refresh runner, or an operator — where the process must outlive the work.

Run detached:
    cd /data/FullDNA && nohup scripts/prod-job.sh regen-insights python3 scripts/regen-insights.py > /data/insights-regen.log 2>&1 &

Exits 0 on complete, 1 on failed. Refuses to start over a run already marked
generating (kill it and reset the row first, or wait).
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backend.db_owner  # noqa: E402,F401  (the schema owner: before anything opens the pool)

from backend.services.dna_insights import start_generation  # noqa: E402
from backend.database import get_db_connection  # noqa: E402

USER_EMAIL = os.environ.get("AUTOME_USER_EMAIL", "")


def _person_id(conn) -> int:
    """The address is what an operator types; the tables key on the id."""
    row = conn.execute("SELECT id FROM users WHERE email = ?", [USER_EMAIL]).fetchone()
    if not row:
        raise SystemExit("no user with that email (USER_EMAIL)")
    return row["id"]


def main() -> int:
    conn = get_db_connection()
    try:
        user_id = _person_id(conn)
    finally:
        conn.close()

    if not start_generation(user_id):
        print("a run is already marked generating — not starting another")
        return 1

    while True:
        conn = get_db_connection()
        row = conn.execute(
            "SELECT status, progress, progress_message FROM dna_insights_runs "
            "WHERE user_id = ?", [user_id]).fetchone()
        conn.close()
        print(f"insights: {row['status']} {row['progress']}% {row['progress_message']}",
              flush=True)
        if row["status"] in ("complete", "failed"):
            return 0 if row["status"] == "complete" else 1
        time.sleep(30)


if __name__ == "__main__":
    raise SystemExit(main())
