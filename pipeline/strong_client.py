"""Strong app workout data importer."""

import csv
from pathlib import Path
from datetime import datetime
from collections import defaultdict

from .database import get_connection, init_database


def parse_strong_csv(csv_path: Path) -> tuple[list[dict], list[dict]]:
    """
    Parse Strong app CSV export.

    Returns:
        Tuple of (workouts, sets) where:
        - workouts: list of workout session dicts
        - sets: list of individual set dicts
    """
    workouts = {}  # workout_id -> workout dict
    sets = []

    with open(csv_path, 'r', encoding='utf-8') as f:
        # Strong uses semicolon delimiter
        reader = csv.DictReader(f, delimiter=';')

        for row in reader:
            workout_id = int(row['Workout #'])

            # Build workout info (first row for each workout wins)
            if workout_id not in workouts:
                start_time = row['Date']
                date = start_time.split(' ')[0]

                workouts[workout_id] = {
                    'id': workout_id,
                    'date': date,
                    'start_time': start_time,
                    'name': row['Workout Name'],
                    'duration_seconds': int(row['Duration (sec)']) if row['Duration (sec)'] else None,
                    'notes': row['Workout Notes'] if row['Workout Notes'] else None,
                    'exercises': set(),
                    'set_count': 0,
                    'total_volume': 0.0,
                }

            # Parse set data
            set_order = row['Set Order']
            exercise_name = row['Exercise Name']

            # Skip rest timer rows for set count but still store them
            is_rest_timer = set_order == 'Rest Timer'

            # Parse numeric fields
            weight = float(row['Weight (kg)']) if row['Weight (kg)'] else None
            reps = int(row['Reps']) if row['Reps'] else None
            rpe = float(row['RPE']) if row['RPE'] else None
            distance = float(row['Distance (meters)']) if row['Distance (meters)'] else None
            duration = float(row['Seconds']) if row['Seconds'] else None

            sets.append({
                'workout_id': workout_id,
                'exercise_name': exercise_name,
                'set_order': set_order,
                'weight_kg': weight,
                'reps': reps,
                'rpe': rpe,
                'distance_meters': distance,
                'duration_seconds': duration,
                'notes': row['Notes'] if row['Notes'] else None,
            })

            # Update workout stats
            if not is_rest_timer:
                workouts[workout_id]['exercises'].add(exercise_name)
                workouts[workout_id]['set_count'] += 1
                if weight and reps:
                    workouts[workout_id]['total_volume'] += weight * reps

    # Convert exercises set to count
    workout_list = []
    for w in workouts.values():
        w['exercise_count'] = len(w['exercises'])
        del w['exercises']
        workout_list.append(w)

    return workout_list, sets


def import_strong_data(csv_path: Path, clear_existing: bool = False):
    """
    Import Strong workout data into the database.

    Args:
        csv_path: Path to the Strong CSV export file
        clear_existing: If True, clear existing Strong data before import
    """
    print(f"Parsing Strong export: {csv_path}")
    workouts, sets = parse_strong_csv(csv_path)

    print(f"Found {len(workouts)} workouts with {len(sets)} total sets")

    # Connect and ensure schema exists
    conn = init_database()

    if clear_existing:
        print("Clearing existing Strong data...")
        conn.execute("DELETE FROM strong_sets")
        conn.execute("DELETE FROM strong_workouts")
        conn.commit()

    # Insert workouts
    print("Inserting workouts...")
    conn.executemany("""
        INSERT OR REPLACE INTO strong_workouts
        (id, date, start_time, name, duration_seconds, notes, exercise_count, set_count, total_volume)
        VALUES (:id, :date, :start_time, :name, :duration_seconds, :notes, :exercise_count, :set_count, :total_volume)
    """, workouts)

    # Insert sets
    print("Inserting sets...")
    conn.executemany("""
        INSERT INTO strong_sets
        (workout_id, exercise_name, set_order, weight_kg, reps, rpe, distance_meters, duration_seconds, notes)
        VALUES (:workout_id, :exercise_name, :set_order, :weight_kg, :reps, :rpe, :distance_meters, :duration_seconds, :notes)
    """, sets)

    conn.commit()

    # Summary stats
    date_range = conn.execute("""
        SELECT MIN(date) as first, MAX(date) as last FROM strong_workouts
    """).fetchone()

    exercise_count = conn.execute("""
        SELECT COUNT(DISTINCT exercise_name) FROM strong_sets WHERE set_order != 'Rest Timer'
    """).fetchone()[0]

    print(f"\nImport complete:")
    print(f"  Workouts: {len(workouts)}")
    print(f"  Sets: {len(sets)}")
    print(f"  Unique exercises: {exercise_count}")
    print(f"  Date range: {date_range['first']} to {date_range['last']}")

    conn.close()


def get_workout_summary(conn=None):
    """Get summary statistics for Strong workouts."""
    close_conn = False
    if conn is None:
        conn = get_connection()
        close_conn = True

    try:
        stats = {}

        # Basic counts
        stats['total_workouts'] = conn.execute(
            "SELECT COUNT(*) FROM strong_workouts"
        ).fetchone()[0]

        stats['total_sets'] = conn.execute(
            "SELECT COUNT(*) FROM strong_sets WHERE set_order != 'Rest Timer'"
        ).fetchone()[0]

        stats['unique_exercises'] = conn.execute(
            "SELECT COUNT(DISTINCT exercise_name) FROM strong_sets WHERE set_order != 'Rest Timer'"
        ).fetchone()[0]

        # Date range
        date_range = conn.execute("""
            SELECT MIN(date) as first, MAX(date) as last FROM strong_workouts
        """).fetchone()
        stats['first_workout'] = date_range['first']
        stats['last_workout'] = date_range['last']

        # Total volume
        stats['total_volume'] = conn.execute(
            "SELECT SUM(total_volume) FROM strong_workouts"
        ).fetchone()[0] or 0

        # Average workout duration
        stats['avg_duration_minutes'] = conn.execute(
            "SELECT AVG(duration_seconds) / 60.0 FROM strong_workouts"
        ).fetchone()[0] or 0

        return stats
    finally:
        if close_conn:
            conn.close()


if __name__ == '__main__':
    import sys

    if len(sys.argv) < 2:
        print("Usage: python -m pipeline.strong_client <path_to_strong_export.csv>")
        sys.exit(1)

    csv_path = Path(sys.argv[1])
    if not csv_path.exists():
        print(f"File not found: {csv_path}")
        sys.exit(1)

    import_strong_data(csv_path, clear_existing=True)
