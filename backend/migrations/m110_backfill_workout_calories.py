"""
Migration 110: calories for the workouts that never got any.

A workout gets its calories when it is finished in the app, or recomputed when
it is edited there. The MCP `log_workout` tool wrote the session and its sets
and nothing else, so a workout logged by talking to Claude arrived with no
calories and kept none unless it happened to be edited later. That is why the
two most recent sessions read as zero. The tool computes them now; this is the
ones already in the table.

Only where it can be computed honestly:

  * duration on the row            -> estimate from duration and working volume
  * no duration but start and end  -> derive the duration, then the same
  * neither                        -> left alone, and counted in the output

The last case is almost entirely Strong archive imports, and their source rows
are not usable: of 852 in `strong_workouts`, 810 have plausible durations (28
seconds to 3.4 hours) and 42 do not — up to 2,090,050 seconds, which is 24
days, with 217,390 calories against it. The merge carried the plausible ones
and skipped the rest, which is why exactly those rows are the ones missing
calories today. Copying them in would put a 24-day workout in the log, so they
stay empty. Empty is true; 217,390 is not.
"""

MIGRATION_VERSION = 110


def migrate(conn) -> None:
    from backend.utils.calories import estimate_strength_calories

    rows = conn.execute("""
        SELECT w.id, w.user_id, w.duration_seconds, w.start_time, w.end_time,
               COALESCE(SUM(CASE WHEN s.set_type = 'working'
                        THEN COALESCE(s.weight_kg, 0) * COALESCE(s.reps, 0)
                        ELSE 0 END), 0) AS volume
        FROM manual_workouts w
        LEFT JOIN manual_sets s ON s.workout_id = w.id
        WHERE w.status = 'completed' AND (w.calories IS NULL OR w.calories = 0)
        GROUP BY w.id, w.user_id, w.duration_seconds, w.start_time, w.end_time
        ORDER BY w.id
    """).fetchall()

    filled = derived = skipped = 0
    for r in rows:
        duration = r["duration_seconds"] or 0
        from_times = False
        if duration <= 0 and r["start_time"] and r["end_time"]:
            span = (r["end_time"] - r["start_time"]).total_seconds()
            # A negative or absurd span is the same kind of bad data as the
            # archive's; 8 hours is well past any real session here.
            if 0 < span <= 8 * 3600:
                duration, from_times = int(span), True

        if duration <= 0:
            skipped += 1
            continue

        calories = estimate_strength_calories(duration, float(r["volume"] or 0))
        if calories <= 0:
            skipped += 1
            continue

        # Write the derived duration too, so the number can be recomputed later
        # and arrive at the same answer.
        if from_times:
            conn.execute(
                "UPDATE manual_workouts SET duration_seconds = %s, calories = %s "
                "WHERE id = %s", (duration, calories, r["id"]))
            derived += 1
        else:
            conn.execute("UPDATE manual_workouts SET calories = %s WHERE id = %s",
                         (calories, r["id"]))
        filled += 1

    conn.commit()
    print(f"  {len(rows)} workout(s) had no calories")
    print(f"  filled {filled} ({derived} after deriving the duration from "
          f"start and end times)")
    print(f"  left {skipped} with no duration to work from — Strong imports "
          f"whose source rows are corrupt")
    print(f"  Migration {MIGRATION_VERSION} complete")
