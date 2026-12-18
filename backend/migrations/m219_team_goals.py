"""
Migration 219: team goals (HUD-284).

The Team goals page holds the agent team's direction: a vision, a mission
and the target customer, and a goal for the year, the month and the day.
Each stays in force until someone changes it; a new day or month doesn't
clear the goal, it carries on.

One row (id = 1), team-level, not per person: no user_id. updated_by
records which operator last changed it and is cleared, not cascaded, when
that account is deleted.
"""

MIGRATION_VERSION = 219


def migrate(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS team_goals (
            id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
            vision TEXT NOT NULL DEFAULT '',
            mission TEXT NOT NULL DEFAULT '',
            target_customer TEXT NOT NULL DEFAULT '',
            year_goal TEXT NOT NULL DEFAULT '',
            month_goal TEXT NOT NULL DEFAULT '',
            daily_goal TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_by INTEGER REFERENCES users(id) ON DELETE SET NULL
        )
    """)
