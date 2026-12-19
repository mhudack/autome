"""
Migration 273: Add covering index on oura_heart_rate (user_id, source, day)
INCLUDE (timestamp, bpm) and ensure (user_id, day) exists.

Why:
- `m258` tried to build `idx_oura_heart_rate_user_day` and
  `idx_oura_heart_rate_user_source_day` inside a broad `except Exception` loop
  without clearing `statement_timeout`, so on the 2.7M-row production table
  both index builds were silently skipped while `m258` was marked applied.
- Every Zone 2 and fitness-brief query (`zone2.minutes_per_workout`,
  `zone2.minutes_by_day`, `fitness_brief._vigorous_by_day`) filters
  `oura_heart_rate` on `(user_id, source = 'workout', day ...)` and reads only
  `(timestamp, bpm)`. Adding `INCLUDE (timestamp, bpm)` enables Postgres
  Index-Only Scans and eliminates hundreds of milliseconds of cross-user heap
  filtering per request.

Idempotent: drops any invalid partial index left by an interrupted concurrent
build, creates indexes with `CREATE INDEX CONCURRENTLY IF NOT EXISTS` in
autocommit mode (never blocking live reads/writes), and raises on failure
instead of silently skipping.
"""

from __future__ import annotations

MIGRATION_VERSION = 273

# (index_name, pg_definition_sql, sqlite_definition_sql)
INDEXES = (
    (
        "idx_oura_hr_user_source_day_cov",
        "(user_id, source, day) INCLUDE (timestamp, bpm)",
        "(user_id, source, day, timestamp, bpm)",
    ),
    (
        "idx_oura_heart_rate_user_day",
        "(user_id, day)",
        "(user_id, day)",
    ),
)


def _is_postgres(conn) -> bool:
    raw = getattr(conn, "_conn", conn)
    return any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__)


def migrate(conn) -> None:
    if not _is_postgres(conn):
        for name, _pg_def, sqlite_def in INDEXES:
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS {name} ON oura_heart_rate {sqlite_def}"
            )
        conn.commit()
        print(f"  Migration {MIGRATION_VERSION} complete (non-Postgres)")
        return

    raw = getattr(conn, "_conn", conn)
    conn.commit()
    prev_autocommit = raw.autocommit
    timeout_cleared = False
    try:
        raw.autocommit = True
        cur = raw.cursor()
        try:
            cur.execute("SELECT to_regclass('public.oura_heart_rate')")
            if cur.fetchone()[0] is None:
                print(f"  Migration {MIGRATION_VERSION}: public.oura_heart_rate absent, nothing to index")
                return

            cur.execute("SET statement_timeout = 0")
            timeout_cleared = True

            for name, pg_def, _sqlite_def in INDEXES:
                # Self-heal if an earlier concurrent build was interrupted and
                # left an invalid index under the same name.
                cur.execute(
                    """
                    SELECT i.indisvalid
                    FROM pg_index i
                    JOIN pg_class c ON c.oid = i.indexrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relname = %s
                    """,
                    (name,),
                )
                existing = cur.fetchone()
                if existing is not None and not existing[0]:
                    cur.execute(f'DROP INDEX CONCURRENTLY IF EXISTS public."{name}"')

                cur.execute(
                    f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{name}" '
                    f'ON public.oura_heart_rate {pg_def}'
                )
                print(f"    ensured public.oura_heart_rate.{name}")
        finally:
            if timeout_cleared:
                try:
                    cur.execute("RESET statement_timeout")
                except Exception:
                    pass
            cur.close()
    finally:
        raw.autocommit = prev_autocommit

    print(f"  Migration {MIGRATION_VERSION} complete")
