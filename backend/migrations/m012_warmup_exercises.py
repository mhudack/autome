"""
Migration 012: Add warmup exercise support.

Adds:
- is_warmup_exercise column to manual_sets table
- Seeds exercise_library with Warmup category exercises
"""

MIGRATION_VERSION = 12


def migrate(conn) -> None:
    """Run the migration."""

    # Add is_warmup_exercise column to manual_sets
    print("  Adding is_warmup_exercise column to manual_sets")
    conn.execute("""
        ALTER TABLE manual_sets
        ADD COLUMN IF NOT EXISTS is_warmup_exercise BOOLEAN DEFAULT FALSE
    """)

    # Create index for warmup exercises
    print("  Creating index for warmup exercises")
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_manual_sets_warmup ON manual_sets(is_warmup_exercise)
    """)

    # Seed exercise library with Warmup category exercises
    print("  Seeding warmup exercises")
    warmup_exercises = [
        ("Foam Rolling", "Warmup", "Full Body", "Other", False),
        ("Band Pull-Aparts", "Warmup", "Rear Delts", "Bands", False),
        ("Jumping Jacks", "Warmup", "Full Body", "Bodyweight", False),
        ("High Knees", "Warmup", "Full Body", "Bodyweight", False),
        ("Butt Kicks", "Warmup", "Full Body", "Bodyweight", False),
        ("Arm Circles", "Warmup", "Shoulders", "Bodyweight", False),
        ("Leg Swings", "Warmup", "Hips", "Bodyweight", False),
        ("Hip Circles", "Warmup", "Hips", "Bodyweight", False),
        ("Cat-Cow Stretch", "Warmup", "Spine", "Bodyweight", False),
        ("World's Greatest Stretch", "Warmup", "Full Body", "Bodyweight", False),
        ("Shoulder Dislocates", "Warmup", "Shoulders", "Bands", False),
        ("Band Face Pull", "Warmup", "Rear Delts", "Bands", False),
        ("Glute Bridge", "Warmup", "Glutes", "Bodyweight", False),
        ("Bird Dog", "Warmup", "Core", "Bodyweight", False),
        ("Dead Bug", "Warmup", "Core", "Bodyweight", False),
        ("Inchworm", "Warmup", "Full Body", "Bodyweight", False),
        ("Mountain Climbers", "Warmup", "Full Body", "Bodyweight", False),
        ("Walking Lunges", "Warmup", "Legs", "Bodyweight", False),
        ("Bodyweight Squat", "Warmup", "Legs", "Bodyweight", False),
        ("Wall Slides", "Warmup", "Shoulders", "Bodyweight", False),
    ]

    for name, category, muscle_group, equipment, is_compound in warmup_exercises:
        conn.execute("""
            INSERT INTO exercise_library (name, category, muscle_group, equipment, is_compound, is_custom)
            VALUES (%s, %s, %s, %s, %s, FALSE)
            ON CONFLICT (name) DO NOTHING
        """, (name, category, muscle_group, equipment, is_compound))

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
