"""
Migration 106: oauth_states says what it holds.

One table served three flows and one column meant two things. The connector
flows wrote an address into `user_email`; the Google and mobile flows wrote a
JSON blob into the same column, with a comment calling it temporary:

    user_email = 'user@example.com'                    -- connector flow
    user_email = '{"platform": "mobile"}'             -- mobile flow
    user_email = '{"client_id": "hh_dcr_OToRw4M…'     -- authorize flow

Nothing could tell a foreign state from its own. The connector validator would
consume a Google-flow row, hand that JSON to `_person_id_for()`, get None, and
carry on (tenancy audit II, finding 3). State values are 256-bit and single
use, so it was never guessable — but the check that existed could not do its
job, which is a different problem and not a smaller one.

Three columns instead of one overloaded one: `flow` says which flow the state
belongs to, `user_id` is who started it where a session existed, and `params`
carries the JSON for the flows that resume with parameters.

`expires_at` becomes a real timestamp at the same time. It was text holding
two shapes — some rows naive, some UTC-aware — which is why the sweep added in
m104 needed a day of grace to compare safely. A timestamptz compares exactly,
so the sweep can mean what it says.

The table is transient by nature and empty at time of writing, so there is
nothing to migrate — the conversion is written to handle rows anyway, since a
migration that only works on an empty table is a migration that fails the one
time it matters.
"""

MIGRATION_VERSION = 106


def _has_column(conn, table, column):
    return bool(conn.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s AND column_name = %s
    """, (table, column)).fetchone())


def migrate(conn) -> None:
    if _has_column(conn, "oauth_states", "flow"):
        print("  oauth_states: already split")
        return

    before = conn.execute("SELECT COUNT(*) AS n FROM oauth_states").fetchone()["n"]

    conn.execute("ALTER TABLE oauth_states ADD COLUMN flow TEXT")
    conn.execute("ALTER TABLE oauth_states ADD COLUMN user_id INTEGER")
    conn.execute("ALTER TABLE oauth_states ADD COLUMN params TEXT")

    if before and _has_column(conn, "oauth_states", "user_email"):
        # A leading '{' is the only thing that separated the two meanings.
        conn.execute("""
            UPDATE oauth_states
               SET flow = 'authorize', params = user_email
             WHERE user_email LIKE '{%'
        """)
        conn.execute("""
            UPDATE oauth_states s
               SET flow = 'connector',
                   user_id = COALESCE(
                       (SELECT i.user_id FROM user_identities i
                         WHERE lower(i.email) = lower(s.user_email)),
                       (SELECT u.id FROM users u
                         WHERE lower(u.email) = lower(s.user_email)))
             WHERE s.user_email <> '' AND s.user_email NOT LIKE '{%'
        """)
        conn.execute("UPDATE oauth_states SET flow = 'google' WHERE flow IS NULL")

    conn.execute("ALTER TABLE oauth_states ALTER COLUMN flow SET DEFAULT 'google'")
    conn.execute("UPDATE oauth_states SET flow = 'google' WHERE flow IS NULL")
    conn.execute("ALTER TABLE oauth_states ALTER COLUMN flow SET NOT NULL")

    # text -> timestamptz. A naive string is UTC: that is what the writers
    # meant, even the ones that reached for datetime.now().
    conn.execute("""
        ALTER TABLE oauth_states
        ALTER COLUMN expires_at TYPE TIMESTAMPTZ
        USING (
            CASE WHEN expires_at ~ '[+-][0-9]{2}:[0-9]{2}$|Z$'
                 THEN expires_at::timestamptz
                 ELSE (expires_at::timestamp AT TIME ZONE 'UTC')
            END)
    """)

    conn.execute("ALTER TABLE oauth_states DROP COLUMN IF EXISTS user_email")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oauth_states_expiry "
                 "ON oauth_states (expires_at)")
    conn.commit()

    cols = [r["column_name"] for r in conn.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'oauth_states'
        ORDER BY ordinal_position""").fetchall()]
    print(f"  oauth_states: {before} row(s) carried over; columns now {', '.join(cols)}")
    print(f"  Migration {MIGRATION_VERSION} complete")
