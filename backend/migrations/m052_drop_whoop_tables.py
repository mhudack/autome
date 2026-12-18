"""
Migration 052: drop the Whoop integration tables.

The Whoop integration was removed (GitHub #28 — not in use, weak API).
This drops the six tables m017 created. `IF EXISTS` makes it a no-op on
fresh databases (where m017 no longer runs) and a cleanup on existing
ones. Dropping the tables also removes their indexes, including the
whoop trigram/recency indexes m040 used to add.
"""

MIGRATION_VERSION = 52

WHOOP_TABLES = [
    "whoop_sync_state",
    "whoop_recovery",
    "whoop_sleep",
    "whoop_workouts",
    "whoop_cycles",
    "whoop_body_measurements",
]


def migrate(conn) -> None:
    for table in WHOOP_TABLES:
        print(f"  Dropping {table}")
        conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
