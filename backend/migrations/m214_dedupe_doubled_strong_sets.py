"""
Migration 214: finish the Strong dedupe, where one copy holds every set twice (HUD-279).

Migration 213 handles exact copies. If a workout has duplicated sets,
one copy may contain repeated batches because the importer attached both
uploads' sets to the first workout row it found, so that row carries both
batches (set order running on, 1-4 then 5-8) and the other carries none of
its own in strong_*, or the single batch in manual_* where the merge pairs
them the other way round. Which id holds the doubled sets differs by table.

So the keeper is the copy with the fewest sets, lowest id on a tie, not the
lowest id. Another copy is deleted when its sets are a whole multiple of the
keeper's: the same (exercise, type, weight, reps, ...) rows, each repeated the
same number of times, set order ignored (it only numbers them). Anything else
is kept and reported, as in m213, and a copy with exercise notes or heart-rate
samples of its own stays. A keeper with no sets matches only another empty copy.

Removed rows (workout and sets) go to dedupe_log_m213 first, in the same
transaction, then the natural-key unique indexes m213 may have skipped are
created, and user_exercise_summary is rebuilt for people whose rows changed.
Rerun-safe.
"""

from collections import Counter

from backend.migrations.m213_dedupe_strong_workouts import (
    LOCK_TIMEOUT, MANUAL_INDEX, STRONG_INDEX, _json, _sets,
)

MIGRATION_VERSION = 214

STRONG_SET_COLS = ("exercise_name", "weight_kg", "reps", "rpe", "distance_meters",
                   "duration_seconds", "notes")
MANUAL_SET_COLS = ("exercise_name", "set_type", "weight_kg", "reps", "rpe",
                   "distance_meters", "duration_seconds")


def is_multiple(keeper: Counter, other: Counter) -> bool:
    """`other` is `keeper` repeated once or twice (the import ran twice, so
    no more). Two empty copies match; an empty one never matches a full one."""
    a, b = sum(keeper.values()), sum(other.values())
    if a == 0 or b == 0:
        return a == b
    if b % a or b // a > 2:
        return False
    k = b // a
    return set(keeper) == set(other) and all(other[s] == k * n for s, n in keeper.items())


def _dedupe_table(conn, ph, wtable, stable, key_cols, set_cols, where, counts, users, children=()):
    rows = conn.execute(f"SELECT * FROM {wtable} WHERE {where} ORDER BY id").fetchall()
    groups: dict = {}
    for r in rows:
        groups.setdefault(tuple(r[c] for c in key_cols), []).append(r)
    for members in groups.values():
        if len(members) < 2:
            continue
        loaded = []
        for w in members:
            srows, sig = _sets(conn, stable, set_cols, w["id"], ph)
            loaded.append((len(srows), w["id"], w, srows, Counter(sig)))
        loaded.sort(key=lambda t: (t[0], t[1]))
        _, _, keeper, _, keeper_sig = loaded[0]
        for _, _, dup, dup_sets, dup_sig in loaded[1:]:
            has_children = any(
                conn.execute(f"SELECT 1 FROM {c} WHERE workout_id = {ph} LIMIT 1", (dup["id"],)).fetchone()
                for c in children)
            if has_children or not is_multiple(keeper_sig, dup_sig):
                counts["mismatched"].append((wtable, dup["id"], keeper["id"]))
                continue
            conn.execute(
                f"INSERT INTO dedupe_log_m213 (table_name, row_id, kept_id, user_id, row_json) "
                f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph})",
                (wtable, dup["id"], keeper["id"], dup["user_id"], _json(dup)))
            for s in dup_sets:
                conn.execute(
                    f"INSERT INTO dedupe_log_m213 (table_name, row_id, kept_id, user_id, row_json) "
                    f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph})",
                    (stable, s["id"], dup["id"], dup["user_id"], _json(s)))
            conn.execute(f"DELETE FROM {stable} WHERE workout_id = {ph}", (dup["id"],))
            conn.execute(f"DELETE FROM {wtable} WHERE id = {ph}", (dup["id"],))
            counts[wtable] += 1
            counts[stable] += len(dup_sets)
            users.add(dup["user_id"])


def dedupe(conn, ph: str = "%s") -> dict:
    """Portable (`?` or `%s`) for the test. `dedupe_log_m213` must exist."""
    counts = {"strong_workouts": 0, "strong_sets": 0, "manual_workouts": 0,
              "manual_sets": 0, "mismatched": []}
    users: set = set()
    _dedupe_table(conn, ph, "strong_workouts", "strong_sets",
                  ("user_id", "date", "start_time", "name"), STRONG_SET_COLS,
                  "1 = 1", counts, users)
    _dedupe_table(conn, ph, "manual_workouts", "manual_sets",
                  ("user_id", "start_time", "name"), MANUAL_SET_COLS,
                  "source = 'strong'", counts, users,
                  children=("manual_exercise_notes", "workout_hr_samples"))
    counts["users"] = sorted(u for u in users if u is not None)
    return counts


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    counts = dedupe(conn)
    for k in ("strong_workouts", "strong_sets", "manual_workouts", "manual_sets"):
        print(f"  removed {counts[k]} {k}")
    for table, rid, kept in counts["mismatched"]:
        print(f"  KEPT (sets are not a multiple of the keeper's): {table} id {rid} vs {kept}")

    left = {t for t, _, _ in counts["mismatched"]}
    if "strong_workouts" not in left:
        conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {STRONG_INDEX} ON strong_workouts "
            "(user_id, date, COALESCE(start_time, ''), COALESCE(name, ''))")
    else:
        print("  strong_workouts unique index skipped: copies that differ remain")
    if "manual_workouts" not in left:
        conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {MANUAL_INDEX} ON manual_workouts "
            "(user_id, start_time, name) WHERE source = 'strong'")
    else:
        print("  manual_workouts unique index skipped: copies that differ remain")
    conn.commit()

    for uid in counts["users"]:
        try:
            from backend.services.exercise_cache import refresh_user_exercise_cache
            refresh_user_exercise_cache(uid)
        except Exception as e:  # noqa: BLE001 — the cache rebuilds on the next workout write
            print(f"  exercise cache refresh failed for user {uid}: {type(e).__name__}")
    print(f"  Migration {MIGRATION_VERSION} complete")
