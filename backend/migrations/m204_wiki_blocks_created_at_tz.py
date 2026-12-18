"""
Migration 204: wiki_blocks.created_at is a point in time (HUD-240).

The desktop diary shows when each bullet was written, and the operator's
interleaved agent diary sorts by it across agents. A plain TIMESTAMP can't
do either honestly: it holds a wall-clock reading with no zone, so the same
value is two different moments depending on who reads it.

The column was filled by `DEFAULT NOW()`, and NOW() written into a plain
TIMESTAMP is the wall-clock reading in the database SESSION's zone. That
zone is not something this file can assume: libpq ignores the TZ variable
fly.toml sets, so the app's sessions run in whatever the server's
`timezone` setting is (UTC on a stock Postgres). Every existing value was
written by those same sessions, and this migration runs in one, so each is
read back in the session's own zone:

    created_at AT TIME ZONE current_setting('TimeZone')

which recovers exactly the instant NOW() was. The zone used is printed.
(A hardcoded 'Europe/London' would have shifted every summer bullet by an
hour on a UTC server; the security review caught it.) Where the session
zone has clock changes, a wall-clock reading in the repeated hour is taken
as the later one (standard time), as Postgres does.
test_agent_wiki_pg.py runs it under a UTC session and a London one, with a
summer and a winter row, and checks the instants survive both.

The default becomes now(), which in a timestamptz column is the instant.
GET /api/wiki/page/{title} returns each block's created_at as ISO 8601 with
its offset.
"""

MIGRATION_VERSION = 204

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    row = conn.execute(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'wiki_blocks' AND column_name = 'created_at'"
    ).fetchone()
    if row and row["data_type"] == "timestamp without time zone":
        zone = conn.execute("SELECT current_setting('TimeZone') AS tz").fetchone()["tz"]
        conn.execute("ALTER TABLE wiki_blocks ALTER COLUMN created_at DROP DEFAULT")
        conn.execute(
            "ALTER TABLE wiki_blocks ALTER COLUMN created_at TYPE timestamptz "
            "USING created_at AT TIME ZONE current_setting('TimeZone')")
        print(f"  wiki_blocks.created_at converted, read as wall-clock time in the session zone {zone}")
    conn.execute("ALTER TABLE wiki_blocks ALTER COLUMN created_at SET DEFAULT now()")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
