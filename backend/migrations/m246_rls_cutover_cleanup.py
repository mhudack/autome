"""HUD-438 (c): clean up the two standing catalog findings before runtime RLS cutover.

1. Revoke CREATE on schema `public` from PUBLIC (PG14-origin clusters left
   `=UC` on `public`, which `rls_catalog` flags as a privilege finding).
2. Drop the legacy unmigrated `spotify_tokens` table (Spotify OAuth was
   removed; the table had a `user_id` column outside every reader list and
   no migration created it).
"""

MIGRATION_VERSION = 246


def migrate(conn):
    from backend.database import is_postgres
    if not is_postgres():
        print(f"  Migration {MIGRATION_VERSION}: Postgres only, skipped")
        return
    raw = conn._conn
    cur = raw.cursor()
    cur.execute("SET LOCAL lock_timeout = '5s'")
    cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    cur.execute("DROP TABLE IF EXISTS public.spotify_tokens")
    raw.commit()
    print(f"  Migration {MIGRATION_VERSION}: revoked PUBLIC CREATE on schema public and dropped legacy spotify_tokens")
