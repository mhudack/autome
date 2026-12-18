"""
Migration 064: Heart-rate zones on the user profile.

Adds explicit per-user max_hr, hr_zones JSONB, and zone2_weekly_goal_minutes
columns to user_profile so users can customize zone boundaries independently.
"""

MIGRATION_VERSION = 64


def migrate(conn) -> None:
    print("  Adding HR zone columns to user_profile")
    conn.execute("ALTER TABLE user_profile ADD COLUMN IF NOT EXISTS max_hr INTEGER")
    conn.execute("ALTER TABLE user_profile ADD COLUMN IF NOT EXISTS hr_zones JSONB")
    conn.execute(
        "ALTER TABLE user_profile ADD COLUMN IF NOT EXISTS zone2_weekly_goal_minutes INTEGER"
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
