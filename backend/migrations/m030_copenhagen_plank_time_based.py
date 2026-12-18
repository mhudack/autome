"""
Migration 030: Mark Copenhagen Plank as time-based.

User-added exercise that's clearly a hold, not a rep movement.
"""

MIGRATION_VERSION = 30


def migrate(conn) -> None:
    conn.execute(
        "UPDATE exercise_library SET is_time_based = TRUE "
        "WHERE lower(name) = lower(%s)",
        ("Copenhagen Plank",),
    )
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
