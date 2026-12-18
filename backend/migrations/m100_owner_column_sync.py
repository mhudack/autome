"""
Migration 100: keep user_id and user_email in step while both exist.

m099 gave every owned table a user_id and filled it. The queries still filter
on user_email, and they will be switched a file at a time — which leaves a
window where some code writes rows naming the owner by email and some names
them by id. A row written during that window with only one of the two set is
invisible to whichever half of the codebase reads the other.

A trigger fills in whichever is missing. It means the read switch is a change
to SELECTs alone: an INSERT that names user_email keeps working and gets a
user_id anyway, and once writes move to user_id the email follows without
touching the INSERT again.

This is deliberately temporary. It exists because two columns mean one truth
in two places, which is the thing being fixed — when user_email is dropped,
`DROP TRIGGER ... ; DROP FUNCTION sync_owner_columns();` goes with it.

Not applied to oauth_states (its user_email is a parameter blob, not an
owner) or to the rows that legitimately belong to nobody — a shared food or a
built-in exercise has neither column set, and the trigger leaves both alone.
"""

MIGRATION_VERSION = 100

SKIP_TABLES = {"oauth_states"}


def _owned_tables(conn):
    rows = conn.execute("""
        SELECT c.table_name
        FROM information_schema.columns c
        JOIN information_schema.tables t
          ON t.table_name = c.table_name AND t.table_schema = c.table_schema
        WHERE c.table_schema = 'public'
          AND c.column_name = 'user_email'
          AND t.table_type = 'BASE TABLE'
          AND EXISTS (SELECT 1 FROM information_schema.columns u
                      WHERE u.table_schema = c.table_schema
                        AND u.table_name = c.table_name
                        AND u.column_name = 'user_id')
        ORDER BY c.table_name
    """).fetchall()
    return [r["table_name"] for r in rows if r["table_name"] not in SKIP_TABLES]


def migrate(conn) -> None:
    print("  Creating sync_owner_columns()...")
    conn.execute("""
        CREATE OR REPLACE FUNCTION sync_owner_columns() RETURNS trigger AS $$
        BEGIN
            -- Named by email, no id: fill the id.
            IF NEW.user_id IS NULL
               AND NEW.user_email IS NOT NULL AND NEW.user_email <> '' THEN
                SELECT u.id INTO NEW.user_id
                FROM users u WHERE lower(u.email) = lower(NEW.user_email);

            -- Named by id, no email: fill the email.
            ELSIF NEW.user_id IS NOT NULL
                  AND (NEW.user_email IS NULL OR NEW.user_email = '') THEN
                SELECT u.email INTO NEW.user_email
                FROM users u WHERE u.id = NEW.user_id;
            END IF;

            -- Neither set is left alone: that is a shared row (the food
            -- catalogue, the built-in exercises), not a row missing an owner.
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    conn.commit()

    tables = _owned_tables(conn)
    print(f"  Attaching to {len(tables)} tables...")
    for t in tables:
        conn.execute(f"DROP TRIGGER IF EXISTS trg_sync_owner ON {t}")
        conn.execute(f"""
            CREATE TRIGGER trg_sync_owner
            BEFORE INSERT OR UPDATE OF user_email, user_id ON {t}
            FOR EACH ROW EXECUTE FUNCTION sync_owner_columns()
        """)
    conn.commit()

    n = conn.execute("""
        SELECT COUNT(*) AS n FROM pg_trigger
        WHERE tgname = 'trg_sync_owner' AND NOT tgisinternal
    """).fetchone()["n"]
    print(f"  {n} trigger(s) attached")
    print(f"  Migration {MIGRATION_VERSION} complete")
