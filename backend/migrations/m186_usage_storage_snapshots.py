"""
Migration 186: what each person stores, measured once a day (HUD-38).

Storage is a level, not an event, and measuring it means a GROUP BY user_id
over every per-person table (variants alone is millions of rows per genome)
and a walk of the upload folders. Too slow for a dashboard request, so
services/cost_model.snapshot_storage measures it on a schedule (or on an
operator's POST) and writes one row per person per day here.

Totals only, by coarse kind, never per table: a row count in a mood
questionnaire table says the person filled one in, which is health data. So:

  db_bytes_genome   the person's share of the genome tables' bytes (variants
                    and the tables derived from it), apportioned by row count
  db_bytes_other    the same for every other per-person table
  db_rows           every per-person row, all tables together
  file_bytes_genome genome files under the upload root (VCFs, bundles, reads)
  file_bytes_other  every other upload (lab PDFs, photos, imaging, screenshots)

NULL means "not measured": a table whose count timed out leaves that kind
NULL for everyone in that day's snapshot, never 0.

Kept 35 days daily, then the last row of each month, deleted after 13
months (services/usage_retention.py). Operator-only, keyed by user id; the SQL tool refuses it; deleted and
exported with the account (account_data.BY_USER_ID).
"""

MIGRATION_VERSION = 186


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS usage_storage_snapshots (
            user_id            INTEGER NOT NULL,
            measured_on        DATE NOT NULL,
            db_bytes_genome    BIGINT,
            db_bytes_other     BIGINT,
            db_rows            BIGINT,
            file_bytes_genome  BIGINT,
            file_bytes_other   BIGINT,
            measured_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, measured_on)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_storage_snapshots_day "
                 "ON usage_storage_snapshots (measured_on)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
