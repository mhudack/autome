"""
Migration 077: health actions — the follow-up layer.

The insights generator produces good action lines ("get a baseline ECG",
"take a week of BP readings", "confirm MSH6 through clinical genetics") and
they evaporate into paragraph text. This table is where they become things
with a state: open, done, dismissed, snoozed — plus a recurrence for
screening cadences (a Lynch-confirmed colonoscopy interval is exactly what
must not live in anyone's memory).

dedupe_key keeps extraction idempotent: insights regenerate weekly-ish, and
re-extracting must never duplicate an action or resurrect a dismissed one.
"""

# 76 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 77


def migrate(conn) -> None:
    print("  Creating health_actions...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS health_actions (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            title TEXT NOT NULL,
            detail TEXT,
            source TEXT NOT NULL DEFAULT 'insight'
                CHECK (source IN ('insight', 'manual')),
            insight_title TEXT,           -- which insight it came from
            domain TEXT,                  -- the insight's domain, for grouping
            priority TEXT NOT NULL DEFAULT 'normal'
                CHECK (priority IN ('high', 'normal')),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'done', 'dismissed', 'snoozed')),
            snoozed_until DATE,
            recurrence_months INTEGER,    -- screenings: reopens this long after done
            completed_at TIMESTAMP,
            dedupe_key TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_email, dedupe_key)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_health_actions_user
        ON health_actions (user_email, status)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
