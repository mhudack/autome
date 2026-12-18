#!/usr/bin/env python3
"""Copy the Strong archive into the live workout log.

Idempotent, and it does not touch `strong_*`. Run it, read the report, run it
again if you change an alias — nothing is destroyed until you decide the merge
is right and retire the old tables separately.

    python scripts/merge-strong-workouts.py --dry-run     # report only
    python scripts/merge-strong-workouts.py               # do it

Two decisions it makes, both visible in the report:

`set_order` in `strong_sets` carries a type, not a position:

    numeric      -> set_type 'working', set_order = the number
    'W'          -> set_type 'warmup'
    'F'          -> set_type 'failure'
    'Rest Timer' -> dropped; no weight, no reps, not a set

Warmups and failure sets are retained separately from working volume.

Exercise names resolve to one canonical name per exercise. A bare name is
aliased to an equipped one ONLY when there is exactly one candidate: "Sumo
Deadlift" has only "Sumo Deadlift (Barbell)" to match, so it resolves. "Lat
Pulldown" has Cable, Machine and Single Arm, so it does not — an automatic
guess there would invent a progression across three different exercises. The
ambiguous ones are printed for a human to decide and left separate until then.
"""

import argparse
import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import backend.db_owner  # noqa: E402,F401  (the schema owner: before anything opens the pool)

from backend.database import get_db_connection  # noqa: E402

USER = os.environ.get("MERGE_USER_EMAIL", "")
USER_ID: int | None = None  # resolved from USER once a connection exists

SET_TYPE_BY_ORDER = {"W": "warmup", "F": "failure"}
NOT_A_SET = {"Rest Timer"}

# A parenthetical is only equipment if it is one of these. Everything else —
# (Assisted), (Indoor), (Single Arm) — is a variation that changes the
# exercise, and folding those together is worse than leaving them apart: an
# assisted pull-up merged into an unassisted one invents a strength decline
# that never happened.
EQUIPMENT = {
    "barbell", "dumbbell", "machine", "cable", "kettlebell", "smith machine",
    "bands", "band", "bodyweight", "plate", "ez bar", "trap bar", "sandbag",
}


# Decisions a human made, which beat any rule. Keyed on the bare name; the
# value is what a BARE occurrence resolves to, or None to keep the group
# separate. Equipped siblings not named here stay as they are — "Lat Pulldown
# is Cable" makes the bare one Cable, it does not make (Machine) into Cable.
DECISIONS: dict[str, str | None] = {
    "bicep curl": "Bicep Curl (Dumbbell)",
    "lat pulldown": "Lat Pulldown (Cable)",
    "shoulder press": "Shoulder Press (Dumbbell)",
    "cycling": "Cycling (Indoor)",
    # Assisted is a different, easier exercise. Folding these together would
    # invent a strength decline.
    "chin up": None,
    "pull up": None,
    "romanian deadlift": "Romanian Deadlift (Dumbbell)",
}


def merged_set_params(workout_id, user_id, name, position, set_type, r) -> tuple:
    """The manual_sets row for one archive set. weight_kg is copied as is:
    Strong's dumbbell weight is the weight of one dumbbell, and so is the
    app's."""
    return (workout_id, user_id, name, position, set_type, r["weight_kg"],
            r["reps"], r["rpe"], r["distance_meters"], r["duration_seconds"], r["notes"])


def parenthetical(name: str) -> str | None:
    m = re.search(r"\(([^)]*)\)\s*$", name)
    return m.group(1).strip().lower() if m else None


def strip_equipment(name: str) -> str:
    """"Bench Press (Barbell)" -> "bench press"."""
    return re.sub(r"\s*\([^)]*\)\s*$", "", name).strip().lower()


def resolve_aliases(conn):
    """Work out which bare names can safely resolve to an equipped variant.

    Returns (aliases, ambiguous). A bare name resolves only when exactly one
    equipped variant exists for it; anything else is reported and left alone.
    """
    # Use the parent workout to include sets whose owner field is missing.
    rows = conn.execute("""
        SELECT DISTINCT s.exercise_name AS n, 'strong' AS src
        FROM strong_sets s JOIN strong_workouts w ON w.id = s.workout_id
        WHERE w.user_id = %s
        UNION
        SELECT DISTINCT exercise_name, 'manual' FROM manual_sets
        WHERE user_id = %s
    """, (USER_ID, USER_ID)).fetchall()

    by_base = defaultdict(set)
    for r in rows:
        by_base[strip_equipment(r["n"])].add(r["n"])

    aliases: dict[str, str] = {}
    ambiguous: dict[str, set] = {}
    for base, names in by_base.items():
        if base in DECISIONS:
            chosen = DECISIONS[base]
            if chosen is None:
                ambiguous[base] = names               # deliberately separate
            else:
                for n in names:
                    if n != chosen and not parenthetical(n):
                        aliases[n] = chosen
            continue
        if len(names) == 1:
            continue                                  # nothing to reconcile
        # Only a parenthetical that names equipment can absorb a bare name.
        equipped = {n for n in names if (parenthetical(n) or "") in EQUIPMENT}
        variations = {n for n in names if "(" in n} - equipped
        bare = names - equipped - variations
        if variations and bare:
            # (Assisted), (Single Arm): a different exercise wearing a similar
            # name. Never fold these together automatically.
            ambiguous[base] = names
        elif len(equipped) == 1 and bare:
            canonical = next(iter(equipped))
            for b in bare:
                aliases[b] = canonical
        elif len(equipped) > 1 and bare:
            ambiguous[base] = names
    return aliases, ambiguous


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    conn = get_db_connection()

    global USER_ID
    row = conn.execute("SELECT id FROM users WHERE email = %s", (USER,)).fetchone()
    if not row:
        print("no user with that email")
        return 1
    USER_ID = row["id"]
    aliases, ambiguous = resolve_aliases(conn)

    print(f"\n=== Exercise names ===")
    for bare, canonical in sorted(aliases.items()):
        print(f"  alias   {bare!r} -> {canonical!r}")
    for base, names in sorted(ambiguous.items()):
        print(f"  AMBIGUOUS {base!r}: {', '.join(sorted(names))}")
        print(f"            left separate — decide and add to exercise_aliases")

    workouts = conn.execute("""
        SELECT id, date, start_time, name, duration_seconds, calories
        FROM strong_workouts WHERE user_id = %s ORDER BY date
    """, (USER_ID,)).fetchall()

    sets_by_workout = defaultdict(list)
    for r in conn.execute("""
        SELECT s.id, s.workout_id, s.exercise_name, s.set_order, s.weight_kg,
               s.reps, s.rpe, s.distance_meters, s.duration_seconds, s.notes
        FROM strong_sets s JOIN strong_workouts w ON w.id = s.workout_id
        WHERE w.user_id = %s
        ORDER BY s.workout_id, s.id
    """, (USER_ID,)).fetchall():
        sets_by_workout[r["workout_id"]].append(r)

    stats = defaultdict(int)
    for w in workouts:
        rows = sets_by_workout.get(w["id"], [])
        kept = [r for r in rows if r["set_order"] not in NOT_A_SET]
        stats["workouts"] += 1
        stats["sets_seen"] += len(rows)
        stats["sets_dropped_rest_timer"] += len(rows) - len(kept)

        if not args.dry_run:
            cur = conn.execute("""
                INSERT INTO manual_workouts
                    (user_id, name, start_time, duration_seconds, calories,
                     status, source, external_id, timezone)
                VALUES (%s, %s, %s::timestamptz, %s, %s, 'completed', 'strong',
                        %s, 'Europe/London')
                ON CONFLICT DO NOTHING   -- external_id, or m213's natural-key index
                RETURNING id
            """, (USER_ID, w["name"], w["start_time"] or w["date"],
                  w["duration_seconds"], w["calories"], w["id"]))
            got = cur.fetchone()
            if not got:
                stats["workouts_already_present"] += 1
                continue
            workout_id = got["id"]

        # manual_sets.set_order is NOT NULL, and 'W'/'F' carry a type rather
        # than a position. Number every set by where it actually falls within
        # its exercise, in the order the archive recorded it — the type is
        # already preserved in set_type, so nothing is lost.
        position: dict[str, int] = {}
        for r in kept:
            order = r["set_order"]
            set_type = SET_TYPE_BY_ORDER.get(order, "working")
            stats[f"sets_{set_type}"] += 1
            name = aliases.get(r["exercise_name"], r["exercise_name"])
            position[name] = position.get(name, 0) + 1
            if not args.dry_run:
                conn.execute("""
                    INSERT INTO manual_sets
                        (workout_id, user_id, exercise_name, set_order,
                         set_type, weight_kg, reps, rpe, distance_meters,
                         duration_seconds, notes)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, merged_set_params(workout_id, USER_ID, name, position[name], set_type, r))

    if not args.dry_run:
        for bare, canonical in aliases.items():
            conn.execute("""
                INSERT INTO exercise_aliases (user_id, alias, canonical_name, origin)
                VALUES (%s, %s, %s, 'auto')
                ON CONFLICT (user_id, lower(alias)) DO NOTHING
            """, (USER_ID, bare, canonical))
        conn.commit()

    print(f"\n=== {'Would merge' if args.dry_run else 'Merged'} ===")
    for k in sorted(stats):
        print(f"  {k:32s} {stats[k]:>7,}")
    print(f"\n  Working volume excludes warmup and failure sets, as the live "
          f"log always has.\n  strong_* is untouched; nothing is retired by "
          f"this script.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
