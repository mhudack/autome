"""
Migration 271: Automatic Withings weight outlier flagging (HUD-573).

Adds:
  1. `is_outlier BOOLEAN NOT NULL DEFAULT FALSE` and `outlier_reason TEXT` on
     `withings_measurements` so wrong-person / child / scale-artifact weigh-ins
     are automatically excluded from insights, trends, averages, summaries, and
     MCP tools while remaining auditable.
  2. Partial index on `(user_id) WHERE is_outlier IS TRUE` for fast outlier
     inspection.
  3. Backfills outlier flags across all existing `withings_measurements` rows.

Idempotent: every DDL uses IF NOT EXISTS and the backfill is safe to re-run.
"""

MIGRATION_VERSION = 271

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)

    conn.execute(
        "ALTER TABLE withings_measurements "
        "ADD COLUMN IF NOT EXISTS is_outlier BOOLEAN NOT NULL DEFAULT FALSE"
    )
    conn.execute(
        "ALTER TABLE withings_measurements "
        "ADD COLUMN IF NOT EXISTS outlier_reason TEXT"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_withings_meas_user_outlier "
        "ON withings_measurements (user_id) WHERE is_outlier IS TRUE"
    )

    from backend.services.withings_outliers import refresh_all_users_outliers

    totals = refresh_all_users_outliers(conn)
    conn.commit()
    print(
        f"  added is_outlier/outlier_reason to withings_measurements "
        f"(checked {totals['checked']} rows across {totals['users']} users, "
        f"flagged {totals['flagged']} outliers)"
    )
    print(f"  Migration {MIGRATION_VERSION} complete")
