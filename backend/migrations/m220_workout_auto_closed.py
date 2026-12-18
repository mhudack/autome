"""
Migration 220: workouts the app finished for the person (HUD-295).

Adds manual_workouts.auto_closed, then runs the prune once, which closes or
deletes every workout left open for more than six hours (services/workout_prune).
Rerun-safe: the column is IF NOT EXISTS and a second prune finds nothing.
"""

MIGRATION_VERSION = 220


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("ALTER TABLE manual_workouts ADD COLUMN IF NOT EXISTS "
                 "auto_closed BOOLEAN NOT NULL DEFAULT FALSE")
    from backend.services.workout_prune import prune_stale_workouts
    closed, deleted = prune_stale_workouts(conn)
    print(f"  Migration {MIGRATION_VERSION}: auto-closed {closed}, deleted {deleted} stale open workouts")
