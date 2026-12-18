"""
Migration 029: Mark time-based exercises in the library.

Some exercises (Plank, Side Plank, jogging on a treadmill, etc.) are
naturally logged by duration, not rep count. Adds an `is_time_based`
boolean to `exercise_library`; when true the workout logger UI hides
the reps input and shows a time input in its place.
"""

MIGRATION_VERSION = 29


def migrate(conn) -> None:
    print("  Adding is_time_based column to exercise_library")
    conn.execute("""
        ALTER TABLE exercise_library
        ADD COLUMN IF NOT EXISTS is_time_based BOOLEAN NOT NULL DEFAULT FALSE
    """)

    # Seed the obvious ones from the initial library. Anything else can
    # be flipped per-row by the user via the custom-exercise form.
    time_based = [
        "Plank",
        "Side Plank",
        "Running",
        "Cycling",
        "Rowing",
        "Elliptical",
        "Stair Climber",
        "Jump Rope",
    ]
    for name in time_based:
        conn.execute(
            "UPDATE exercise_library SET is_time_based = TRUE WHERE name = %s",
            (name,),
        )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
