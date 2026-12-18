"""
Migration 105: Granola belongs to a person, not to the deployment.

`granola_auth` held one row — literally `WHERE id = 1` — and the sync filed
every transcript under whoever `GRANOLA_USER_EMAIL` named. Both the connect
route and the sync route took plain `require_auth`, so any signed-in account
could rebind that one credential to their own Granola and the next sync would
pull their meetings into somebody else's account (tenancy audit II, finding 2).

So the credential gets an owner and the table becomes one row per person. The
existing row keeps its tokens and is handed to whoever GRANOLA_USER_EMAIL
named, which is who its 278 transcripts already belong to.

`granola_oauth_state` gets an owner too. It is a PKCE verifier with a ten
minute life and no owner column, so the callback could not check that the
person finishing the flow was the one who started it. Any rows in flight are
dropped rather than guessed at — a state nobody can attribute is one nobody
should be able to redeem.
"""

import os

MIGRATION_VERSION = 105

GRANOLA_USER = os.getenv("GRANOLA_USER_EMAIL", "")


def _person_id(conn, email):
    for sql in ("SELECT user_id FROM user_identities WHERE lower(email) = lower(%s)",
                "SELECT id AS user_id FROM users WHERE lower(email) = lower(%s)"):
        row = conn.execute(sql, (email,)).fetchone()
        if row:
            return row["user_id"]
    return None


def _has_column(conn, table, column):
    return bool(conn.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s AND column_name = %s
    """, (table, column)).fetchone())


def migrate(conn) -> None:
    # ── granola_auth ────────────────────────────────────────────────────────
    if _has_column(conn, "granola_auth", "user_id"):
        print("  granola_auth: already owned")
    else:
        conn.execute("ALTER TABLE granola_auth ADD COLUMN user_id INTEGER")
        owner = _person_id(conn, GRANOLA_USER)
        rows = conn.execute("SELECT COUNT(*) AS n FROM granola_auth").fetchone()["n"]
        if rows and owner is None:
            raise RuntimeError(
                f"granola_auth holds {rows} row(s) but GRANOLA_USER_EMAIL "
                f"({GRANOLA_USER}) matches no account, so the connection "
                f"cannot be attributed. Set it to the person whose Granola "
                f"this is and re-run.")
        if rows:
            conn.execute("UPDATE granola_auth SET user_id = %s WHERE user_id IS NULL",
                         (owner,))
            print(f"  granola_auth: {rows} connection(s) handed to user {owner}")
        # One connection per person. A second row for the same person would be
        # two live refresh tokens racing each other on rotation.
        conn.execute("DELETE FROM granola_auth WHERE user_id IS NULL")
        conn.execute("ALTER TABLE granola_auth ALTER COLUMN user_id SET NOT NULL")
        # `id` exists only to hold the constant 1 — it is the primary key and
        # its default is literally 1, so a second person's row would collide
        # on it. The owner is the key now; nothing reads `id`.
        conn.execute("ALTER TABLE granola_auth DROP CONSTRAINT IF EXISTS granola_auth_pkey")
        conn.execute("ALTER TABLE granola_auth DROP COLUMN IF EXISTS id")
        conn.execute("ALTER TABLE granola_auth ADD PRIMARY KEY (user_id)")
        conn.commit()
        print("  granola_auth: keyed on the person, one connection each")

    # ── granola_oauth_state ─────────────────────────────────────────────────
    if _has_column(conn, "granola_oauth_state", "user_id"):
        print("  granola_oauth_state: already owned")
    else:
        n = conn.execute("SELECT COUNT(*) AS n FROM granola_oauth_state").fetchone()["n"]
        conn.execute("DELETE FROM granola_oauth_state")
        conn.execute("ALTER TABLE granola_oauth_state ADD COLUMN user_id INTEGER NOT NULL")
        conn.commit()
        print(f"  granola_oauth_state: owned; {n} unattributable state(s) dropped")

    print(f"  Migration {MIGRATION_VERSION} complete")
