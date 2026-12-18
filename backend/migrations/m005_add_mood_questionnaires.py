"""
Migration 005: Add mood questionnaire tables for PHQ-9 and GAD-7.

PHQ-9: Patient Health Questionnaire-9 (depression screening)
GAD-7: Generalized Anxiety Disorder-7 (anxiety screening)

Both use 0-3 scoring per question:
  0 = Not at all
  1 = Several days
  2 = More than half the days
  3 = Nearly every day

Designed for bi-weekly (every two weeks) completion.
"""

MIGRATION_VERSION = 5


def migrate(conn) -> None:
    """Run the migration."""
    print("  Creating mood_phq9_responses table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS mood_phq9_responses (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            response_date DATE NOT NULL,
            q1 INTEGER NOT NULL CHECK (q1 >= 0 AND q1 <= 3),
            q2 INTEGER NOT NULL CHECK (q2 >= 0 AND q2 <= 3),
            q3 INTEGER NOT NULL CHECK (q3 >= 0 AND q3 <= 3),
            q4 INTEGER NOT NULL CHECK (q4 >= 0 AND q4 <= 3),
            q5 INTEGER NOT NULL CHECK (q5 >= 0 AND q5 <= 3),
            q6 INTEGER NOT NULL CHECK (q6 >= 0 AND q6 <= 3),
            q7 INTEGER NOT NULL CHECK (q7 >= 0 AND q7 <= 3),
            q8 INTEGER NOT NULL CHECK (q8 >= 0 AND q8 <= 3),
            q9 INTEGER NOT NULL CHECK (q9 >= 0 AND q9 <= 3),
            total_score INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, response_date)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_phq9_user_date
        ON mood_phq9_responses(user_email, response_date DESC)
    """)

    print("  Creating mood_gad7_responses table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS mood_gad7_responses (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            response_date DATE NOT NULL,
            q1 INTEGER NOT NULL CHECK (q1 >= 0 AND q1 <= 3),
            q2 INTEGER NOT NULL CHECK (q2 >= 0 AND q2 <= 3),
            q3 INTEGER NOT NULL CHECK (q3 >= 0 AND q3 <= 3),
            q4 INTEGER NOT NULL CHECK (q4 >= 0 AND q4 <= 3),
            q5 INTEGER NOT NULL CHECK (q5 >= 0 AND q5 <= 3),
            q6 INTEGER NOT NULL CHECK (q6 >= 0 AND q6 <= 3),
            q7 INTEGER NOT NULL CHECK (q7 >= 0 AND q7 <= 3),
            total_score INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_email, response_date)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_gad7_user_date
        ON mood_gad7_responses(user_email, response_date DESC)
    """)

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
