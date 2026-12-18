"""
Migration 086: one workout log, not two.

Combine imported Strong history with manually logged workouts.

This migration only adds the columns the merge needs. The copy itself is
`scripts/merge-strong-workouts.py`, which is idempotent and leaves `strong_*`
untouched, so the merge can be inspected and re-run before anything is
retired.

Strong set_order may indicate a warmup ('W'), failure ('F') or rest timer.
Skip rest timers and track the other types separately from working sets.

  * Exercise names collide across sources without matching. `exercise_library`
    already models a name plus a separate `equipment` column, which is the
    right shape; Strong's "(Equipment)" suffix is a flat-file workaround for
    not having one.
"""

# 85 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 86


def migrate(conn) -> None:
    print("  Adding source/external_id to manual_workouts...")
    conn.execute("""
        ALTER TABLE manual_workouts
        ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'manual'
    """)
    conn.execute("""
        ALTER TABLE manual_workouts
        ADD COLUMN IF NOT EXISTS external_id INTEGER
    """)
    # Makes the merge idempotent: re-running it can never double-insert a
    # workout that is already there.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_manual_workouts_external
        ON manual_workouts (user_email, source, external_id)
        WHERE external_id IS NOT NULL
    """)

    print("  Creating exercise_aliases...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS exercise_aliases (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            -- What was written, in either log.
            alias TEXT NOT NULL,
            -- The name it should resolve to.
            canonical_name TEXT NOT NULL,
            -- 'auto' where a bare name had exactly one equipped variant to
            -- match; 'manual' where a human decided. Kept so an automatic
            -- guess can be found and reversed later.
            origin TEXT NOT NULL DEFAULT 'auto',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_exercise_aliases_alias
        ON exercise_aliases (user_email, lower(alias))
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
