"""
Migration 051: calorie-goal modes incl. deficit-against-burn.

food_goals previously had a single `activity_adjustment` boolean:
  - false → goal = calorie_goal (fixed)
  - true  → goal = calorie_goal + that day's Oura *active* calories

This adds a first-class `goal_mode` with a third option, plus the
deficit amount it needs:
  - 'fixed'    → goal = calorie_goal
  - 'activity' → goal = calorie_goal + Oura active calories      (= old true)
  - 'deficit'  → goal = Oura *total* calories − calorie_deficit  (new)

`activity_adjustment` is kept in sync on write (true iff mode='activity')
so any older consumer that still reads the boolean keeps working.
"""

MIGRATION_VERSION = 51


def migrate(conn) -> None:
    print("  Adding goal_mode + calorie_deficit to food_goals")
    conn.execute("""
        ALTER TABLE food_goals
        ADD COLUMN IF NOT EXISTS goal_mode TEXT,
        ADD COLUMN IF NOT EXISTS calorie_deficit INTEGER
    """)

    print("  Backfilling goal_mode from activity_adjustment")
    conn.execute("""
        UPDATE food_goals
        SET goal_mode = CASE WHEN activity_adjustment THEN 'activity' ELSE 'fixed' END
        WHERE goal_mode IS NULL
    """)
    conn.execute("UPDATE food_goals SET calorie_deficit = 0 WHERE calorie_deficit IS NULL")

    # New rows default to the activity-adjusted behaviour (matches the
    # activity_adjustment DEFAULT true), with a zero deficit.
    conn.execute("""
        ALTER TABLE food_goals
        ALTER COLUMN goal_mode SET DEFAULT 'activity',
        ALTER COLUMN calorie_deficit SET DEFAULT 0
    """)

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
