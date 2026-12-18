"""
Migration 013: Add calorie estimation for strength workouts.

Adds:
- calories column to strong_workouts
- calories column to manual_workouts
- Backfills existing workouts with estimated calories
"""

MIGRATION_VERSION = 13


def estimate_strength_calories(duration_seconds: int, total_volume: float = 0) -> int:
    """
    Estimate calories burned during strength training.

    Based on MET (Metabolic Equivalent of Task) values:
    - Strength training MET: 3.5-6.0 depending on intensity
    - Using MET of 5 for moderate strength training
    - Assuming average body weight of 75kg

    Formula: calories = MET × weight_kg × duration_hours
    Base: 5 × 75 × (duration_seconds / 3600) ≈ 0.104 × duration_seconds

    Additional adjustment for volume (intensity indicator):
    - Higher volume = higher intensity = more calories
    - Add ~1 calorie per 100kg of volume lifted
    """
    if not duration_seconds or duration_seconds <= 0:
        return 0

    # Base calories from duration (MET 5, 75kg body weight)
    base_calories = 0.104 * duration_seconds

    # Volume bonus: roughly 1 calorie per 100kg lifted
    volume_bonus = (total_volume or 0) / 100

    # Cap volume bonus at 50% of base to avoid unrealistic estimates
    volume_bonus = min(volume_bonus, base_calories * 0.5)

    return int(base_calories + volume_bonus)


def migrate(conn) -> None:
    """Run the migration."""

    # Add calories column to strong_workouts
    print("  Adding calories column to strong_workouts")
    conn.execute("""
        ALTER TABLE strong_workouts
        ADD COLUMN IF NOT EXISTS calories INTEGER
    """)

    # Add calories column to manual_workouts
    print("  Adding calories column to manual_workouts")
    conn.execute("""
        ALTER TABLE manual_workouts
        ADD COLUMN IF NOT EXISTS calories INTEGER
    """)

    conn.commit()

    # Backfill strong_workouts with estimated calories
    print("  Backfilling strong_workouts calories...")
    workouts = conn.execute("""
        SELECT id, duration_seconds, total_volume FROM strong_workouts WHERE calories IS NULL
    """).fetchall()

    updated = 0
    for workout in workouts:
        workout_id = workout[0]
        duration = workout[1] or 0
        volume = workout[2] or 0
        calories = estimate_strength_calories(duration, volume)

        if calories > 0:
            conn.execute("""
                UPDATE strong_workouts SET calories = %s WHERE id = %s
            """, (calories, workout_id))
            updated += 1

    print(f"    Updated {updated} strong workouts")

    # Backfill manual_workouts with estimated calories
    print("  Backfilling manual_workouts calories...")
    workouts = conn.execute("""
        SELECT mw.id, mw.duration_seconds,
               COALESCE(SUM(CASE WHEN ms.set_type = 'working' THEN COALESCE(ms.weight_kg, 0) * COALESCE(ms.reps, 0) ELSE 0 END), 0) as total_volume
        FROM manual_workouts mw
        LEFT JOIN manual_sets ms ON mw.id = ms.workout_id
        WHERE mw.calories IS NULL AND mw.status = 'completed'
        GROUP BY mw.id, mw.duration_seconds
    """).fetchall()

    updated = 0
    for workout in workouts:
        workout_id = workout[0]
        duration = workout[1] or 0
        volume = workout[2] or 0
        calories = estimate_strength_calories(duration, volume)

        if calories > 0:
            conn.execute("""
                UPDATE manual_workouts SET calories = %s WHERE id = %s
            """, (calories, workout_id))
            updated += 1

    print(f"    Updated {updated} manual workouts")

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
