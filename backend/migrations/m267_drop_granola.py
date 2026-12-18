"""
Migration 267: drop Granola integration tables (`granola_transcripts`,
`granola_auth`, `granola_oauth_state`).

Removes the 3 Granola tables created in m058 and m059 (and updated in m105,
m147, and m258), along with their table-owned indexes and RLS policies.

Idempotent: every DROP uses IF EXISTS and is safe to re-run.
"""

MIGRATION_VERSION = 267

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"

DROP_TABLES = (
    "granola_transcripts",
    "granola_auth",
    "granola_oauth_state",
)


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)

    for table in DROP_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS public.{table} CASCADE")

    conn.commit()
    print(f"  dropped {len(DROP_TABLES)} Granola tables")
    print(f"  Migration {MIGRATION_VERSION} complete")
