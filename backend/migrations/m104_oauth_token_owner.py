"""
Migration 104: a connector token must belong to somebody, and dead states go.

Two small things in the same area, both about OAuth state and both cheap.

`oauth_tokens.user_id` was nullable. That is worse than it sounds, because
Postgres treats NULLs as distinct in a unique index: the `(user_id, service)`
constraint that is supposed to keep one Oura grant per person does not fire
for owner-less rows. A callback that could not resolve its owner would store
an unreachable token, and do it again on every retry, with nothing to collapse
them and no query able to read them. There are none today; NOT NULL is what
keeps it that way. The two connector callbacks now redirect with
`error=unknown_user` rather than reaching the insert with nothing to write.

The `oauth_states` sweep is the one-time half of the fix — 48 rows, the oldest
expired in May, none of them ever deleted because nothing swept and only the
consumed ones were removed. From here each new state purges what has aged out
(`purge_expired_oauth_states`), so this runs once and the table stays small.
"""

from datetime import datetime, timedelta, timezone

MIGRATION_VERSION = 104


def migrate(conn) -> None:
    # ── oauth_tokens.user_id NOT NULL ───────────────────────────────────────
    nullable = conn.execute("""
        SELECT is_nullable FROM information_schema.columns
        WHERE table_name = 'oauth_tokens' AND column_name = 'user_id'
    """).fetchone()

    if not nullable:
        print("  oauth_tokens.user_id: column not present, skipping")
    elif nullable["is_nullable"] == "NO":
        print("  oauth_tokens.user_id: already NOT NULL")
    else:
        orphans = conn.execute(
            "SELECT COUNT(*) AS n FROM oauth_tokens WHERE user_id IS NULL"
        ).fetchone()["n"]
        if orphans:
            # These cannot be attributed after the fact — the address they were
            # keyed by is gone, and a token nobody can read is not worth
            # guessing at. Say so rather than deleting somebody's grant.
            raise RuntimeError(
                f"{orphans} oauth_tokens row(s) have no owner. Reconnect the "
                f"affected services, or delete those rows deliberately, then "
                f"re-run.")
        conn.execute("ALTER TABLE oauth_tokens ALTER COLUMN user_id SET NOT NULL")
        conn.commit()
        print("  oauth_tokens.user_id: NOT NULL")

    # ── the accumulated states ──────────────────────────────────────────────
    before = conn.execute("SELECT COUNT(*) AS n FROM oauth_states").fetchone()["n"]
    # Same 24-hour grace the runtime sweep uses, and for the same reason:
    # expires_at is text holding two shapes, one naive and one UTC-aware, so
    # the comparison is only trustworthy well away from the boundary.
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)
              ).replace(tzinfo=None).isoformat()
    conn.execute("DELETE FROM oauth_states WHERE expires_at < %s", (cutoff,))
    conn.commit()
    after = conn.execute("SELECT COUNT(*) AS n FROM oauth_states").fetchone()["n"]
    print(f"  oauth_states: {before - after} expired row(s) removed, {after} left")

    print(f"  Migration {MIGRATION_VERSION} complete")
