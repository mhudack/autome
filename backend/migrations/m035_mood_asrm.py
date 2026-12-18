"""
Migration 035: Replace HCL-32 with the Altman Self-Rating Mania Scale (ASRM).

The HCL-32 added in m033 was too long for weekly use and used a yes/no
shape that's awkward for tracking small changes over time. Swap it out
for the 5-item ASRM (Altman et al. 1997), which uses a 0-4 Likert per
item, runs on a 1-week recall, and is the standard mania self-report
on a weekly cadence in bipolar care.

The HCL-32 table is dropped wholesale — at the time of this migration
no rows exist in prod (the feature was a few days old and never used).
If you need to keep historical HCL-32 data, snapshot it first.
"""

MIGRATION_VERSION = 35


def migrate(conn) -> None:
    print("  Dropping mood_hcl32_responses (superseded by ASRM)")
    conn.execute("DROP TABLE IF EXISTS mood_hcl32_responses CASCADE")

    print("  Creating mood_asrm_responses table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS mood_asrm_responses (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            response_date DATE NOT NULL,
            q1 INTEGER NOT NULL CHECK (q1 BETWEEN 0 AND 4),
            q2 INTEGER NOT NULL CHECK (q2 BETWEEN 0 AND 4),
            q3 INTEGER NOT NULL CHECK (q3 BETWEEN 0 AND 4),
            q4 INTEGER NOT NULL CHECK (q4 BETWEEN 0 AND 4),
            q5 INTEGER NOT NULL CHECK (q5 BETWEEN 0 AND 4),
            total_score INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, response_date)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_asrm_user_date "
        "ON mood_asrm_responses(user_email, response_date DESC)"
    )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
