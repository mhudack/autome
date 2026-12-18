"""
Migration 033: Add HCL-32 mood questionnaire table.

HCL-32 (Hypomania Checklist-32, Angst et al. 2005) is a 32-item screening
tool for hypomanic symptoms. The canonical instrument asks the respondent
to recall a past "high" period; this version is reframed to refer to the
last 14 days so it can run on the same bi-weekly cadence as PHQ-9 and
GAD-7.

Each item is yes/no (1/0). Total score is the number of yeses (0-32).
The conventional screening cutoff in the literature is >=14.
"""

MIGRATION_VERSION = 33


def migrate(conn) -> None:
    print("  Creating mood_hcl32_responses table")
    columns = ",\n            ".join(
        f"q{i} INTEGER NOT NULL CHECK (q{i} IN (0, 1))"
        for i in range(1, 33)
    )
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS mood_hcl32_responses (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            response_date DATE NOT NULL,
            {columns},
            total_score INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, response_date)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_hcl32_user_date "
        "ON mood_hcl32_responses(user_email, response_date DESC)"
    )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
