"""
Migration 213: every Strong workout was stored twice (HUD-279).

Repeated imports can create duplicate sessions with different external IDs
in both strong_workouts and manual_workouts.

For each group of copies (same user, same date/start_time, same name) the
lowest id is kept. A copy is deleted only if its sets equal the kept copy's,
in order: exercise, set order, type, weight, reps, and the other recorded
fields. A copy whose sets differ, or that has exercise notes or heart-rate samples of
its own, is left alone and reported; it is not merged automatically. Each deleted workout and its sets are written to
`dedupe_log_m213` (one JSON row each) before it goes, so the change can be
reversed by re-inserting from the log.

Then the guard: a unique index per table on the natural key, and the importer
(routers/upload.py) skips a workout that already exists, so uploading the same
export again adds nothing. Each index is skipped, loudly, if reported copies of its table are
still there; the importer's own check does not depend on it.

Finally `user_exercise_summary` is rebuilt for each person whose rows changed.

The deletes are in one transaction with the index creation. Rerun-safe: with
no copies left there is nothing to do.
"""

import json

MIGRATION_VERSION = 213

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"

STRONG_INDEX = "idx_strong_workouts_natural"
MANUAL_INDEX = "idx_manual_workouts_strong_natural"

STRONG_SET_COLS = ("exercise_name", "set_order", "weight_kg", "reps", "rpe",
                   "distance_meters", "duration_seconds", "notes")
MANUAL_SET_COLS = ("exercise_name", "set_order", "set_type", "weight_kg", "reps", "rpe",
                   "distance_meters", "duration_seconds")


def _json(row) -> str:
    return json.dumps(dict(row), default=str, sort_keys=True)


def _sets(conn, table: str, cols, workout_id, ph: str):
    rows = conn.execute(
        f"SELECT * FROM {table} WHERE workout_id = {ph} ORDER BY id", (workout_id,)).fetchall()
    return rows, [tuple(r[c] for c in cols) for r in rows]


def _dedupe_table(conn, ph, wtable, stable, key_cols, set_cols, where, counts, users, children=()):
    """One workouts/sets table pair. `key_cols` is the natural key."""
    rows = conn.execute(
        f"SELECT * FROM {wtable} WHERE {where} ORDER BY id").fetchall()
    groups: dict = {}
    for r in rows:
        key = tuple(r[c] for c in key_cols)
        groups.setdefault(key, []).append(r)
    for key, members in groups.items():
        if len(members) < 2:
            continue
        keeper = members[0]
        _, keeper_sig = _sets(conn, stable, set_cols, keeper["id"], ph)
        for dup in members[1:]:
            dup_sets, dup_sig = _sets(conn, stable, set_cols, dup["id"], ph)
            # Rows hanging off the copy (exercise notes, heart-rate samples)
            # would go with it unlogged, so a copy that has any stays.
            has_children = any(
                conn.execute(f"SELECT 1 FROM {c} WHERE workout_id = {ph} LIMIT 1", (dup["id"],)).fetchone()
                for c in children)
            if dup_sig != keeper_sig or has_children:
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
    """Delete verified copies from the four tables. Portable (`?` or `%s`),
    so the test can run it on SQLite. `dedupe_log_m213` must exist.
    Returns counts, `mismatched` (table, id, kept id) and `users`."""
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
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dedupe_log_m213 (
            id BIGSERIAL PRIMARY KEY,
            table_name TEXT NOT NULL,
            row_id INTEGER NOT NULL,
            kept_id INTEGER NOT NULL,
            user_id INTEGER,
            row_json TEXT NOT NULL,
            removed_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    counts = dedupe(conn)
    for k in ("strong_workouts", "strong_sets", "manual_workouts", "manual_sets"):
        print(f"  removed {counts[k]} {k}")
    for table, rid, kept in counts["mismatched"]:
        print(f"  KEPT (sets differ from the first copy): {table} id {rid} vs {kept}")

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
