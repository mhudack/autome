"""
Migration 088: keep every set of insights, not just the current one.

Generation replaces the whole set — DELETE then INSERT — so until now each run
destroyed the last. That was tolerable when regenerating was a deliberate act.
It stops being tolerable the moment it runs daily: a month of that is thirty
readings of the same record thrown away, and the interesting question about a
finding is usually when it first appeared and whether it is still there.

`run_at` groups a snapshot. The live tables stay exactly as they are — every
query, endpoint and page keeps reading `life_insights` — and this is written
alongside, so nothing depends on it until something wants to look back.
"""

# 87 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 88


def migrate(conn) -> None:
    print("  Creating life_insights_history...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS life_insights_history (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            -- One timestamp per generation, so a run can be read back whole.
            run_at TIMESTAMP NOT NULL,
            domain TEXT NOT NULL,
            title TEXT NOT NULL,
            verdict TEXT NOT NULL,
            confidence TEXT NOT NULL,
            body TEXT NOT NULL,
            action TEXT,
            evidence TEXT NOT NULL DEFAULT '[]',
            data_refs TEXT NOT NULL DEFAULT '[]'
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_life_insights_history_run
        ON life_insights_history (user_email, run_at DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_life_insights_history_title
        ON life_insights_history (user_email, title)
    """)

    # Don't discard the set that's currently live.
    conn.execute("""
        INSERT INTO life_insights_history
            (user_email, run_at, domain, title, verdict, confidence, body,
             action, evidence, data_refs)
        SELECT user_email, generated_at, domain, title, verdict, confidence,
               body, action, evidence, data_refs
        FROM life_insights
        WHERE NOT EXISTS (
            SELECT 1 FROM life_insights_history h
            WHERE h.user_email = life_insights.user_email
              AND h.run_at = life_insights.generated_at
        )
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
