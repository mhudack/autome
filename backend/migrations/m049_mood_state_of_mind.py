"""
Migration 049: Apple Health "State of Mind" mood samples.

Holds mood imported from Apple Health (iOS 17+ State of Mind): a valence
(−1..+1), the kind (momentary emotion vs daily mood), an optional coarse
classification, and emotion label ids. Separate from the questionnaire
tables and the single daily emoji mood — there can be many per day. Deduped
on the HealthKit sample uuid so re-imports are idempotent.
"""

MIGRATION_VERSION = 49


def migrate(conn) -> None:
    print("  Creating mood_state_of_mind")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS mood_state_of_mind (
            id                    SERIAL PRIMARY KEY,
            user_email            TEXT NOT NULL,
            hk_uuid               TEXT NOT NULL UNIQUE,
            recorded_at           TIMESTAMPTZ NOT NULL,
            kind                  TEXT,
            valence               REAL,
            valence_classification TEXT,
            labels                JSONB,
            created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_state_of_mind_user_date "
        "ON mood_state_of_mind(user_email, recorded_at)"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
