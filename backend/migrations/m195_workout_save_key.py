"""
Migration 195: one workout per save key (HUD-135, S8).

The dashboard's Describe and Quick add save a completed workout in one
request. A double-tapped Save, or a retry after a dropped response, would
write the session twice, and a duplicate session doubles every figure on the
card. So each save carries a client key (one per preview), and a second save
with the same key returns the first workout instead of writing another.

  manual_workouts.client_key   TEXT, NULL for every existing row and for
                               anything not saved through POST /save (the
                               live log, MCP log_workout, HealthKit).
  idx_manual_workouts_client_key
                               UNIQUE (user_id, client_key) WHERE client_key
                               IS NOT NULL. Per person, so one person's key
                               can never collide with, or reveal, another's.
                               The save's INSERT names the same predicate in
                               its ON CONFLICT, which a partial index needs.

manual_workouts is already in _SQL_OWNED_TABLES with its policy; a column on
it needs nothing new. The key is random and says nothing about the workout.
"""

MIGRATION_VERSION = 195

INDEX = "idx_manual_workouts_client_key"


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("ALTER TABLE manual_workouts ADD COLUMN IF NOT EXISTS client_key TEXT")
    conn.execute(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS {INDEX}
        ON manual_workouts (user_id, client_key)
        WHERE client_key IS NOT NULL
    """)
    conn.commit()
