"""
Migration 098: a person, and the logins that are them.

Every table in this database is keyed by `user_email`, 99 of them, and the
email is treated as the person. It isn't. alice@example.com and
alice@work.example are one person with two Google accounts, and to this schema
they are two unrelated strangers — signing in with the second one shows an
empty database, silently, because nothing is wrong as far as the tables are
concerned. The same is true of bob@example.com and
bob.personal@example.org.

An email is also not stable. It can change inside one Google account, it
aliases (dots, plus-addressing, case), and as a key it is copied into 99
tables, every index and every backup — personal data spread as wide as the
schema goes.

This table separates the two ideas: `users` is a person, `user_identities`
are the logins that resolve to them. Linking a second login to an existing
person becomes one UPDATE rather than a rewrite of 99 tables.

`provider_subject` is Google's `sub` claim — the identifier that actually
survives an email change. It is nullable because we have never captured it;
sign-in reads the email claim today. Backfilled as identities are used.

This migration links nothing on its own. Every existing user gets exactly one
identity, so behaviour is unchanged; deciding that two accounts are the same
person is a decision about somebody's data, not a schema step.
"""

# 97 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 98


def migrate(conn) -> None:
    print("  Creating user_identities...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_identities (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            provider TEXT NOT NULL DEFAULT 'google',
            -- Google's `sub`. NULL until a sign-in records it.
            provider_subject TEXT,
            email TEXT NOT NULL,
            email_verified BOOLEAN NOT NULL DEFAULT FALSE,
            -- The address to show for this person, and the one legacy
            -- user_email columns hold while they still exist.
            is_primary BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_login TIMESTAMP
        )
    """)

    # One login is one identity, so `sub` is unique per provider once known.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_user_identities_subject
        ON user_identities (provider, provider_subject)
        WHERE provider_subject IS NOT NULL
    """)
    # An address belongs to one person. Lowercased, because Alice@Example.com
    # and alice@example.com are one mailbox and were two keys.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_user_identities_email
        ON user_identities (lower(email))
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_user_identities_user
        ON user_identities (user_id)
    """)

    print("  Backfilling one identity per existing user...")
    conn.execute("""
        INSERT INTO user_identities (user_id, provider, email, email_verified,
                                     is_primary, created_at, last_login)
        SELECT u.id, 'google', u.email, TRUE, TRUE, u.created_at, u.last_login
        FROM users u
        WHERE NOT EXISTS (
            SELECT 1 FROM user_identities i WHERE lower(i.email) = lower(u.email)
        )
    """)
    conn.commit()

    n = conn.execute("SELECT COUNT(*) AS n FROM user_identities").fetchone()["n"]
    people = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
    print(f"  {n} identity/identities across {people} person/people")

    # Say the obvious out loud rather than acting on it. Same display name,
    # two accounts, and the data sits under one of them.
    dupes = conn.execute("""
        SELECT u.name, COUNT(*) AS n,
               string_agg(u.id::text, ', ' ORDER BY u.id) AS ids
        FROM users u
        GROUP BY u.name
        HAVING COUNT(*) > 1
    """).fetchall()
    for d in dupes:
        print(f"  NOTE: {d['n']} accounts share a display name: user ids {d['ids']}")
    if dupes:
        print("  Not linked automatically — linking changes whose data a login")
        print("  can see, which is the account holder's call. To link:")
        print("    UPDATE user_identities SET user_id = <keep> WHERE lower(email) = '<other>';")

    print(f"  Migration {MIGRATION_VERSION} complete")
