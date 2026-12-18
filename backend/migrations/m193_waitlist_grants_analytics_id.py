"""
Migration 193: the same opaque analytics id before there is an account
(HUD-125).

Waitlist and access events (waitlist_joined, waitlist_approved,
access_granted, invite_accepted, first_sign_in) happen before a users row
exists, and were sent keyed by email. They now carry an analytics id stored
on the waitlist row and the access grant, and the account adopts it when it
is created, so one person is one PostHog person from the waitlist through
onboarding without their address ever being the key
(services/analytics.existing_id_for_email).

Backfill, per address: an existing account's id wins (through a linked
identity first, the way auth.resolve_person resolves it), then the waitlist
row's, then a fresh random one. Every grant row for an address gets the same
id, revoked ones included.

Every row backfilled here gets `analytics_id_legacy` TRUE, as in m192: its
address may already name a PostHog person.

Both tables are denied to the SQL tool and keyed by address in the deletion
and the export (services/account_data.py), so neither changes.
"""

MIGRATION_VERSION = 193

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"

# The account an address belongs to, as auth.resolve_person finds it.
_ACCOUNT_ID = """
    COALESCE(
        (SELECT u.analytics_id FROM user_identities i JOIN users u ON u.id = i.user_id
         WHERE lower(i.email) = lower({t}.email) ORDER BY i.user_id LIMIT 1),
        (SELECT u.analytics_id FROM users u WHERE lower(u.email) = lower({t}.email)
         ORDER BY u.id LIMIT 1))
"""


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    for table in ("waitlist", "access_grants"):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS analytics_id TEXT")
        conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS analytics_id_legacy BOOLEAN "
                     "NOT NULL DEFAULT FALSE")
        conn.execute(f"ALTER TABLE {table} ALTER COLUMN analytics_id SET DEFAULT gen_random_uuid()::text")

    conn.execute(f"UPDATE waitlist SET analytics_id = COALESCE({_ACCOUNT_ID.format(t='waitlist')}, "
                 "gen_random_uuid()::text), analytics_id_legacy = TRUE WHERE analytics_id IS NULL")

    # Grants: the account's, else the waitlist row's.
    conn.execute(f"""
        UPDATE access_grants SET analytics_id_legacy = TRUE, analytics_id = COALESCE(
            {_ACCOUNT_ID.format(t='access_grants')},
            (SELECT w.analytics_id FROM waitlist w WHERE lower(w.email) = lower(access_grants.email)
             LIMIT 1))
        WHERE analytics_id IS NULL
    """)
    # The rest: one fresh id per address, shared by all its grant rows.
    conn.execute("""
        UPDATE access_grants g SET analytics_id = fresh.id, analytics_id_legacy = TRUE
        FROM (SELECT lower(email) AS addr, gen_random_uuid()::text AS id
              FROM access_grants WHERE analytics_id IS NULL GROUP BY lower(email)) fresh
        WHERE g.analytics_id IS NULL AND lower(g.email) = fresh.addr
    """)
    for table in ("waitlist", "access_grants"):
        conn.execute(f"ALTER TABLE {table} ALTER COLUMN analytics_id SET NOT NULL")
    conn.commit()
    print("  waitlist and access_grants analytics_id ready")
