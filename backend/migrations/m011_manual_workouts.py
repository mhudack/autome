"""
Migration 011: Add manual workout logging tables.

Adds tables for Strong-style workout logging:
- exercise_library: Database of common exercises
- workout_templates: User's saved workout routines
- manual_workouts: User-logged workout sessions
- manual_sets: Individual sets within workouts
"""

MIGRATION_VERSION = 11


def migrate(conn) -> None:
    """Run the migration."""

    # Exercise library - common exercises with categories
    print("  Creating exercise_library table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS exercise_library (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL,
            muscle_group TEXT,
            equipment TEXT,
            is_compound BOOLEAN DEFAULT FALSE,
            is_custom BOOLEAN DEFAULT FALSE,
            user_email TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Workout templates for quick-start workouts
    print("  Creating workout_templates table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workout_templates (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            name TEXT NOT NULL,
            exercises JSONB NOT NULL DEFAULT '[]',
            is_default BOOLEAN DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Manual workouts - user-logged workouts
    print("  Creating manual_workouts table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS manual_workouts (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            name TEXT NOT NULL,
            start_time TIMESTAMP NOT NULL,
            end_time TIMESTAMP,
            duration_seconds INTEGER,
            notes TEXT,
            status TEXT DEFAULT 'in_progress',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Manual sets - individual sets in manual workouts
    print("  Creating manual_sets table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS manual_sets (
            id SERIAL PRIMARY KEY,
            workout_id INTEGER NOT NULL REFERENCES manual_workouts(id) ON DELETE CASCADE,
            user_email TEXT NOT NULL,
            exercise_name TEXT NOT NULL,
            set_order INTEGER NOT NULL,
            set_type TEXT DEFAULT 'working',
            weight_kg REAL,
            reps INTEGER,
            rpe REAL,
            distance_meters REAL,
            duration_seconds REAL,
            notes TEXT,
            completed_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Create indexes
    print("  Creating indexes")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_exercise_library_category ON exercise_library(category)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_exercise_library_muscle ON exercise_library(muscle_group)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_workout_templates_user ON workout_templates(user_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_manual_workouts_user ON manual_workouts(user_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_manual_workouts_date ON manual_workouts(start_time)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_manual_workouts_status ON manual_workouts(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_manual_sets_workout ON manual_sets(workout_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_manual_sets_exercise ON manual_sets(exercise_name)")

    # Seed exercise library with common exercises
    print("  Seeding exercise library")
    exercises = [
        # Chest
        ("Bench Press", "Chest", "Chest", "Barbell", True),
        ("Incline Bench Press", "Chest", "Upper Chest", "Barbell", True),
        ("Decline Bench Press", "Chest", "Lower Chest", "Barbell", True),
        ("Dumbbell Bench Press", "Chest", "Chest", "Dumbbell", True),
        ("Incline Dumbbell Press", "Chest", "Upper Chest", "Dumbbell", True),
        ("Dumbbell Fly", "Chest", "Chest", "Dumbbell", False),
        ("Cable Fly", "Chest", "Chest", "Cable", False),
        ("Push Up", "Chest", "Chest", "Bodyweight", True),
        ("Chest Dip", "Chest", "Lower Chest", "Bodyweight", True),
        ("Machine Chest Press", "Chest", "Chest", "Machine", True),

        # Back
        ("Deadlift", "Back", "Lower Back", "Barbell", True),
        ("Barbell Row", "Back", "Upper Back", "Barbell", True),
        ("Dumbbell Row", "Back", "Upper Back", "Dumbbell", True),
        ("Pull Up", "Back", "Lats", "Bodyweight", True),
        ("Chin Up", "Back", "Lats", "Bodyweight", True),
        ("Lat Pulldown", "Back", "Lats", "Cable", True),
        ("Seated Cable Row", "Back", "Upper Back", "Cable", True),
        ("T-Bar Row", "Back", "Upper Back", "Barbell", True),
        ("Face Pull", "Back", "Rear Delts", "Cable", False),
        ("Shrug", "Back", "Traps", "Barbell", False),

        # Shoulders
        ("Overhead Press", "Shoulders", "Front Delts", "Barbell", True),
        ("Dumbbell Shoulder Press", "Shoulders", "Front Delts", "Dumbbell", True),
        ("Arnold Press", "Shoulders", "Front Delts", "Dumbbell", True),
        ("Lateral Raise", "Shoulders", "Side Delts", "Dumbbell", False),
        ("Front Raise", "Shoulders", "Front Delts", "Dumbbell", False),
        ("Rear Delt Fly", "Shoulders", "Rear Delts", "Dumbbell", False),
        ("Upright Row", "Shoulders", "Side Delts", "Barbell", True),
        ("Machine Shoulder Press", "Shoulders", "Front Delts", "Machine", True),

        # Arms
        ("Barbell Curl", "Arms", "Biceps", "Barbell", False),
        ("Dumbbell Curl", "Arms", "Biceps", "Dumbbell", False),
        ("Hammer Curl", "Arms", "Biceps", "Dumbbell", False),
        ("Preacher Curl", "Arms", "Biceps", "Barbell", False),
        ("Cable Curl", "Arms", "Biceps", "Cable", False),
        ("Tricep Pushdown", "Arms", "Triceps", "Cable", False),
        ("Tricep Dip", "Arms", "Triceps", "Bodyweight", True),
        ("Skull Crusher", "Arms", "Triceps", "Barbell", False),
        ("Overhead Tricep Extension", "Arms", "Triceps", "Dumbbell", False),
        ("Close Grip Bench Press", "Arms", "Triceps", "Barbell", True),

        # Legs
        ("Squat", "Legs", "Quads", "Barbell", True),
        ("Front Squat", "Legs", "Quads", "Barbell", True),
        ("Leg Press", "Legs", "Quads", "Machine", True),
        ("Hack Squat", "Legs", "Quads", "Machine", True),
        ("Lunge", "Legs", "Quads", "Dumbbell", True),
        ("Bulgarian Split Squat", "Legs", "Quads", "Dumbbell", True),
        ("Leg Extension", "Legs", "Quads", "Machine", False),
        ("Romanian Deadlift", "Legs", "Hamstrings", "Barbell", True),
        ("Leg Curl", "Legs", "Hamstrings", "Machine", False),
        ("Calf Raise", "Legs", "Calves", "Machine", False),
        ("Hip Thrust", "Legs", "Glutes", "Barbell", True),

        # Core
        ("Plank", "Core", "Abs", "Bodyweight", False),
        ("Crunch", "Core", "Abs", "Bodyweight", False),
        ("Hanging Leg Raise", "Core", "Abs", "Bodyweight", False),
        ("Cable Crunch", "Core", "Abs", "Cable", False),
        ("Ab Wheel Rollout", "Core", "Abs", "Other", False),
        ("Russian Twist", "Core", "Obliques", "Bodyweight", False),
        ("Side Plank", "Core", "Obliques", "Bodyweight", False),

        # Cardio
        ("Running", "Cardio", "Full Body", "None", False),
        ("Cycling", "Cardio", "Legs", "Machine", False),
        ("Rowing", "Cardio", "Full Body", "Machine", True),
        ("Elliptical", "Cardio", "Full Body", "Machine", False),
        ("Stair Climber", "Cardio", "Legs", "Machine", False),
        ("Jump Rope", "Cardio", "Full Body", "Other", False),
    ]

    for name, category, muscle_group, equipment, is_compound in exercises:
        conn.execute("""
            INSERT INTO exercise_library (name, category, muscle_group, equipment, is_compound, is_custom)
            VALUES (%s, %s, %s, %s, %s, FALSE)
            ON CONFLICT (name) DO NOTHING
        """, (name, category, muscle_group, equipment, is_compound))

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
