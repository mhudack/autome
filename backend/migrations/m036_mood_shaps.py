"""
Migration 036: Add SHAPS (Snaith-Hamilton Pleasure Scale).

14-item self-report measure of anhedonia (Snaith et al. 1995). Each
item asks about expected pleasure from a familiar activity; the user
rates agreement on a 4-point Likert (0=Strongly Agree, 3=Strongly
Disagree). Higher continuous total (0-42) means more anhedonia.

The clinically validated Snaith binary score is the count of items
rated 2 or 3 — a value of >=3 indicates anhedonia. We store the
continuous responses and let the backend compute both.

Runs on a weekly cadence to match ASRM and complement the bi-weekly
PHQ-9 / GAD-7 cycle.
"""

MIGRATION_VERSION = 36


def migrate(conn) -> None:
    print("  Creating mood_shaps_responses table")
    columns = ",\n            ".join(
        f"q{i} INTEGER NOT NULL CHECK (q{i} BETWEEN 0 AND 3)"
        for i in range(1, 15)
    )
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS mood_shaps_responses (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            response_date DATE NOT NULL,
            {columns},
            total_score INTEGER NOT NULL,           -- continuous 0-42
            snaith_score INTEGER NOT NULL,          -- binary Snaith count 0-14
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, response_date)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_shaps_user_date "
        "ON mood_shaps_responses(user_email, response_date DESC)"
    )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
