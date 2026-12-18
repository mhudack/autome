"""
Migration 192: an opaque analytics id per person (HUD-125).

Every server funnel event and the web app's PostHog `identify` used the
person's email as the distinct id, so events like genome_import_completed and
blood_test_parsed told a US processor that a named person had uploaded
genetic or lab data. Now they use `users.analytics_id`: a random UUID (v4),
generated here for every existing account and by the column default for new
ones. It is never the sequential user id and never derived from the email,
so nothing outside this database can turn it back into a person.

`analytics_id_legacy` is TRUE on exactly the rows this migration backfills:
the accounts that existed while events still went out under the email, so
PostHog may hold a person keyed by that address. Account deletion looks such
a person up by address only for these (services/account_data.py). A flag set
in the same statement as the backfill, rather than a timestamp compared with
created_at, needs no clock and no record of when the migration ran, and a
fresh database has no legacy rows at all.

Not unique: when a linked sign-in address gets its own users row it adopts
the same person's id (services/analytics.py), and that is still one person.
Indexed so an operator can find the account behind a PostHog person.

`users` is denied to the SQL tool (dna_server._SQL_DENIED_TABLES), so no
reader policy changes. The account export (SELECT * FROM users) carries the
column, as it does the other operator telemetry about the person.
"""

MIGRATION_VERSION = 192

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS analytics_id TEXT")
    conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS analytics_id_legacy BOOLEAN NOT NULL DEFAULT FALSE")
    conn.execute("ALTER TABLE users ALTER COLUMN analytics_id SET DEFAULT gen_random_uuid()::text")
    # One fresh value per row: gen_random_uuid() is volatile, so it is
    # evaluated for each row rather than once for the statement.
    n = conn.execute("UPDATE users SET analytics_id = gen_random_uuid()::text, analytics_id_legacy = TRUE "
                     "WHERE analytics_id IS NULL").rowcount
    conn.execute("ALTER TABLE users ALTER COLUMN analytics_id SET NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_analytics_id ON users (analytics_id)")
    conn.commit()
    print(f"  users.analytics_id ready ({n or 0} accounts given one)")
