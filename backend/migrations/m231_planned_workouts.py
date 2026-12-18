"""
Migration 231 (HUD-355): planned workouts.

A plan is a manual_workouts row with status 'planned' (planned -> in_progress
-> completed; nothing else changes status). The columns:

  manual_workouts.plan_json   JSONB, nullable. Immutable snapshot of the plan
                              as created or last updated while planned. NOT
                              NULL is also what marks a workout as "from a
                              plan": Finish prunes unchecked sets only there.
  manual_workouts.plan_date   DATE, nullable. The day the plan is for, in the
                              person's zone. start_time stays NOT NULL (a lot
                              of code relies on it): a planned row holds that
                              day's local midnight there, APIs expose null,
                              and Start overwrites it with now.
  manual_sets.target_*        nullable. The plan's numbers; weight_kg, reps,
                              rpe, duration_seconds and distance_meters stay
                              actuals only. completed_at (m011) is the
                              checkbox.

Additive and rerun-safe.
"""

MIGRATION_VERSION = 231


def migrate(conn) -> None:
    conn.execute("SET LOCAL lock_timeout = '10s'")
    conn.execute("ALTER TABLE manual_workouts ADD COLUMN IF NOT EXISTS plan_json JSONB")
    conn.execute("ALTER TABLE manual_workouts ADD COLUMN IF NOT EXISTS plan_date DATE")
    for col, typ in (("target_weight_kg", "REAL"), ("target_reps", "INTEGER"),
                     ("target_rpe", "REAL"), ("target_duration_seconds", "REAL"),
                     ("target_distance_meters", "REAL")):
        conn.execute(f"ALTER TABLE manual_sets ADD COLUMN IF NOT EXISTS {col} {typ}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_manual_workouts_planned "
                 "ON manual_workouts (user_id, plan_date) WHERE status = 'planned'")
    print(f"  Migration {MIGRATION_VERSION}: planned workout columns")
