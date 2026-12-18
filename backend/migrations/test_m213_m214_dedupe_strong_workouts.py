#!/usr/bin/env python3
"""m213 (HUD-279): Strong workouts stored twice.

On SQLite: copies whose sets match are deleted (lowest id kept) and logged
with their sets; a copy whose sets differ is kept and reported; manual log
rows and other users are untouched; a second run does nothing. And the
importer: uploading the same CSV twice stores each workout once.

    .venv/bin/python backend/migrations/test_m213_dedupe_strong_workouts.py
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")
os.environ["UPLOAD_DIR"] = tempfile.mkdtemp(prefix="hud279-")

from backend.migrations import m213_dedupe_strong_workouts as M  # noqa: E402
from backend.migrations import m214_dedupe_doubled_strong_sets as M2  # noqa: E402
from backend.migrations import m215_strong_last_copy as M3  # noqa: E402
from backend.migrations import m216_strong_last_manual_copy as M4  # noqa: E402

_fails: list[str] = []


def check(name, ok, detail=None):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE strong_workouts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, date TEXT,
            start_time TEXT, name TEXT);
        CREATE TABLE strong_sets (id INTEGER PRIMARY KEY AUTOINCREMENT, workout_id INTEGER, exercise_name TEXT,
            set_order TEXT, weight_kg REAL, reps INTEGER, rpe REAL, distance_meters REAL,
            duration_seconds REAL, notes TEXT);
        CREATE TABLE manual_workouts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, name TEXT,
            start_time TEXT, source TEXT, external_id INTEGER);
        CREATE TABLE manual_sets (id INTEGER PRIMARY KEY AUTOINCREMENT, workout_id INTEGER, exercise_name TEXT,
            set_order INTEGER, set_type TEXT, weight_kg REAL, reps INTEGER, rpe REAL,
            distance_meters REAL, duration_seconds REAL);
        CREATE TABLE manual_exercise_notes (id INTEGER PRIMARY KEY, workout_id INTEGER);
        CREATE TABLE workout_hr_samples (id INTEGER PRIMARY KEY, workout_id INTEGER);
        CREATE TABLE dedupe_log_m213 (id INTEGER PRIMARY KEY AUTOINCREMENT, table_name TEXT, row_id INTEGER,
            kept_id INTEGER, user_id TEXT, row_json TEXT);
    """)
    return conn


def _strong(conn, user, start, sets, name="Push"):
    wid = conn.execute("INSERT INTO strong_workouts (user_id, date, start_time, name) VALUES (?,?,?,?)",
                       (user, start[:10], start, name)).lastrowid
    for i, (ex, w, r) in enumerate(sets):
        conn.execute("INSERT INTO strong_sets (workout_id, exercise_name, set_order, weight_kg, reps) "
                     "VALUES (?,?,?,?,?)", (wid, ex, str(i + 1), w, r))
    return wid


def _manual(conn, user, start, sets, source="strong", name="Push"):
    wid = conn.execute("INSERT INTO manual_workouts (user_id, name, start_time, source) VALUES (?,?,?,?)",
                       (user, name, start, source)).lastrowid
    for i, (ex, w, r) in enumerate(sets):
        conn.execute("INSERT INTO manual_sets (workout_id, exercise_name, set_order, set_type, weight_kg, reps) "
                     "VALUES (?,?,?,'working',?,?)", (wid, ex, i + 1, w, r))
    return wid


def count(conn, sql, *a):
    return conn.execute(sql, a).fetchone()[0]


def test_dedupe():
    conn = _db()
    bench = [("Bench", 80, 5), ("Bench", 80, 5)]
    a = _strong(conn, "u1", "2026-01-22 07:48:00", bench)
    b = _strong(conn, "u1", "2026-01-22 07:48:00", bench)
    only = _strong(conn, "u1", "2026-01-23 07:00:00", bench)
    odd1 = _strong(conn, "u1", "2026-01-24 07:00:00", bench)
    odd2 = _strong(conn, "u1", "2026-01-24 07:00:00", [("Bench", 90, 5)])
    other = _strong(conn, "u2", "2026-01-22 07:48:00", bench)
    ma = _manual(conn, "u1", "2026-01-22 07:48:00", bench)
    mb = _manual(conn, "u1", "2026-01-22 07:48:00", bench)
    withnote = _manual(conn, "u1", "2026-02-01 07:00:00", bench)
    withnote2 = _manual(conn, "u1", "2026-02-01 07:00:00", bench)
    conn.execute("INSERT INTO manual_exercise_notes (workout_id) VALUES (?)", (withnote2,))
    live = _manual(conn, "u1", "2026-04-01 07:48:00", bench, source="manual")
    live2 = _manual(conn, "u1", "2026-04-01 07:48:00", bench, source="manual")

    c = M.dedupe(conn, "?")
    ids = [r[0] for r in conn.execute("SELECT id FROM strong_workouts ORDER BY id")]
    check("the lowest id of a matching pair is kept", a in ids and b not in ids, ids)
    check("single, other user's, and mismatched copies stay",
          only in ids and other in ids and odd1 in ids and odd2 in ids, ids)
    check("the deleted copy's sets go with it",
          count(conn, "SELECT count(*) FROM strong_sets WHERE workout_id = ?", b) == 0
          and count(conn, "SELECT count(*) FROM strong_sets WHERE workout_id = ?", a) == 2)
    check("a pair with different sets is reported, not merged",
          ("strong_workouts", odd2, odd1) in c["mismatched"], c["mismatched"])
    mids = [r[0] for r in conn.execute("SELECT id FROM manual_workouts ORDER BY id")]
    check("manual_workouts source=strong deduped, source=manual untouched",
          ma in mids and mb not in mids and live in mids and live2 in mids, mids)
    check("a copy with its own exercise notes is kept and reported",
          withnote2 in mids and ("manual_workouts", withnote2, withnote) in c["mismatched"], c["mismatched"])
    check("manual_sets of the removed copy are gone",
          count(conn, "SELECT count(*) FROM manual_sets WHERE workout_id = ?", mb) == 0)
    check("counts", (c["strong_workouts"], c["strong_sets"], c["manual_workouts"], c["manual_sets"])
          == (1, 2, 1, 2), c)
    check("removed rows are logged, workout and sets",
          count(conn, "SELECT count(*) FROM dedupe_log_m213 WHERE table_name = 'strong_workouts' AND row_id = ?", b) == 1
          and count(conn, "SELECT count(*) FROM dedupe_log_m213 WHERE table_name = 'strong_sets' AND kept_id = ?", b) == 2)
    check("users touched are returned", c["users"] == ["u1"], c["users"])
    c2 = M.dedupe(conn, "?")
    check("a second run removes nothing", c2["strong_workouts"] == c2["manual_workouts"] == 0, c2)


def test_doubled_sets():
    """m214: the copy holding every set twice goes, whichever id it has."""
    conn = _db()
    single = [("Bench", 80, 5), ("Bench", 82, 4), ("Row", 60, 8)]
    doubled = single + single
    # strong: the lower id carries both batches (set_order running on), the higher the one.
    s1 = _strong(conn, "u1", "2026-01-22 07:48:00", doubled)
    s2 = _strong(conn, "u1", "2026-01-22 07:48:00", single)
    # manual: the other way round, and a 3x copy too.
    m1 = _manual(conn, "u1", "2026-01-22 07:48:00", single)
    m2 = _manual(conn, "u1", "2026-01-22 07:48:00", doubled)
    m3 = _manual(conn, "u1", "2026-01-22 07:48:00", single * 3)
    # not a multiple: one set differs; empty keeper vs a copy with sets
    d1 = _strong(conn, "u1", "2026-02-01 07:00:00", single)
    d2 = _strong(conn, "u1", "2026-02-01 07:00:00", [("Bench", 80, 5), ("Bench", 82, 4), ("Row", 70, 8)] * 2)
    e1 = _strong(conn, "u1", "2026-02-02 07:00:00", [])
    e2 = _strong(conn, "u1", "2026-02-02 07:00:00", single)
    live = _manual(conn, "u1", "2026-01-22 07:48:00", doubled, source="manual")

    c = M2.dedupe(conn, "?")
    sids = [r[0] for r in conn.execute("SELECT id FROM strong_workouts ORDER BY id")]
    check("strong: the doubled copy goes, the single stays (even with the higher id)",
          s1 not in sids and s2 in sids, sids)
    check("strong: its sets are gone and the keeper's are intact",
          count(conn, "SELECT count(*) FROM strong_sets WHERE workout_id = ?", s1) == 0
          and count(conn, "SELECT count(*) FROM strong_sets WHERE workout_id = ?", s2) == 3)
    mids = [r[0] for r in conn.execute("SELECT id FROM manual_workouts ORDER BY id")]
    check("manual: the doubled copy goes, the single stays, a 3x copy is kept and reported",
          m1 in mids and m2 not in mids and m3 in mids and ("manual_workouts", m3, m1) in c["mismatched"], mids)
    check("a copy that is not a multiple, and an empty keeper, are kept and reported",
          d1 in sids and d2 in sids and e1 in sids and e2 in sids
          and ("strong_workouts", d2, d1) in c["mismatched"] and ("strong_workouts", e2, e1) in c["mismatched"],
          c["mismatched"])
    check("source=manual untouched", live in mids)
    check("max weight unchanged",
          count(conn, "SELECT max(weight_kg) FROM manual_sets WHERE workout_id = ?", m1) == 82)
    check("removed rows logged",
          count(conn, "SELECT count(*) FROM dedupe_log_m213 WHERE table_name = 'strong_sets' AND kept_id = ?", s1) == 6)
    check("a second run removes nothing", M2.dedupe(conn, "?")["strong_workouts"] == 0)
    c3 = M2.Counter
    check("is_multiple: per-set counts must scale together, at most 2x, empties match only empties",
          not M2.is_multiple(c3({"A": 1, "B": 1}), c3({"A": 3, "B": 1}))
          and not M2.is_multiple(c3("a"), c3("aaa")) and M2.is_multiple(c3(), c3())
          and not M2.is_multiple(c3(), c3("a")))
    # a doubled manual copy with its own exercise notes stays (m214's own guard)
    n1 = _manual(conn, "u1", "2026-03-01 07:00:00", single)
    n2 = _manual(conn, "u1", "2026-03-01 07:00:00", doubled)
    conn.execute("INSERT INTO workout_hr_samples (workout_id) VALUES (?)", (n2,))
    c4 = M2.dedupe(conn, "?")
    check("a doubled copy with heart-rate samples is kept and reported",
          ("manual_workouts", n2, n1) in c4["mismatched"]
          and count(conn, "SELECT count(*) FROM manual_workouts WHERE id = ?", n2) == 1, c4["mismatched"])
    check("is_multiple", M2.is_multiple(M2.Counter("ab"), M2.Counter("aabb"))
          and not M2.is_multiple(M2.Counter("ab"), M2.Counter("aab")))


class _Shim:
    """A SQLite connection that takes migrate()'s %s placeholders and ignores SET LOCAL."""

    def __init__(self, conn):
        self.c = conn

    def execute(self, sql, params=()):
        if sql.lstrip().upper().startswith("SET "):
            return self.c.execute("SELECT 1")
        return self.c.execute(sql.replace("%s", "?"), params)

    def commit(self):
        self.c.commit()


def test_m216_reviewed_duplicates():
    """Synthetic duplicates require explicit selection before indexing."""
    conn = _db()
    conn.execute("ALTER TABLE manual_workouts ADD COLUMN timezone TEXT")
    ramp = [("Squat", 60, 5), ("Squat", 70, 4), ("Squat", 80, 3)]
    conn.execute("INSERT INTO manual_workouts (id, user_id, name, start_time, source, external_id) "
                 "VALUES (11, 'u1', 'Fixture A', '2001-01-01 10:00:00', 'strong', 101)")
    conn.execute("INSERT INTO manual_workouts (id, user_id, name, start_time, source, external_id) "
                 "VALUES (12, 'u1', 'Fixture A', '2001-01-01 10:00:00', 'strong', 102)")
    for wid, rows in ((11, ramp), (12, ramp[:2] + ramp[:2] + ramp)):
        for i, (ex, w, r) in enumerate(rows):
            conn.execute("INSERT INTO manual_sets (workout_id, exercise_name, set_order, set_type, weight_kg, reps) "
                         "VALUES (?,?,?,'working',?,?)", (wid, ex, i + 1, w, r))
    shim = _Shim(conn)
    M3.migrate(shim)
    M4.migrate(shim)
    check("ambiguous duplicates survive automatic migration",
          count(conn, "SELECT count(*) FROM manual_workouts") == 2)
    check("no automatic deletion was logged", count(conn, "SELECT count(*) FROM dedupe_log_m213") == 0)
    conn.execute("DELETE FROM manual_sets WHERE workout_id = 12")
    conn.execute("DELETE FROM manual_workouts WHERE id = 12")
    M3.migrate(shim)
    check("m215: the unique index exists and refuses a copy",
          count(conn, "SELECT count(*) FROM sqlite_master WHERE name = ?", M3.MANUAL_INDEX) == 1)
    try:
        conn.execute("INSERT INTO manual_workouts (user_id, name, start_time, source) "
                     "VALUES ('u1', 'Fixture A', '2001-01-01 10:00:00', 'strong')")
        refused = False
    except sqlite3.IntegrityError:
        refused = True
    check("m215: a second copy is refused by the index", refused)
    M3.migrate(shim)
    check("m215: a second run changes nothing", count(conn, "SELECT count(*) FROM manual_workouts") == 1)


CSV = (
    "Workout #;Date;Workout Name;Duration (sec);Exercise Name;Set Order;Weight (kg);Reps;Distance (meters);"
    "Seconds;Notes;Workout Notes;RPE\n"
    "1;2026-01-22 07:48:00;Push;3600;Bench Press;1;80;5;0;0;;;\n"
    "1;2026-01-22 07:48:00;Push;3600;Bench Press;2;80;5;0;0;;;\n"
    "2;2026-01-23 07:00:00;Pull;3000;Row;1;60;8;0;0;;;\n"
)


class _Upload:
    filename = "strong.csv"

    def __init__(self, text):
        self._b = io.BytesIO(text.encode())

    async def read(self, n=-1):
        return self._b.read(n)


def test_importer_idempotent():
    from backend.auth.dependencies import User
    from backend.routers import upload as up
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # Production's shape (the SQLite fallback's strong_sets has no user_id).
    conn.executescript("""
        CREATE TABLE strong_workouts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL DEFAULT '',
            date TEXT NOT NULL, start_time TEXT, name TEXT, duration_seconds INTEGER, exercise_count INTEGER,
            set_count INTEGER, total_volume REAL);
        CREATE TABLE strong_sets (id INTEGER PRIMARY KEY AUTOINCREMENT, workout_id INTEGER NOT NULL,
            exercise_name TEXT NOT NULL, set_order TEXT, weight_kg REAL, reps INTEGER, rpe REAL,
            distance_meters REAL, duration_seconds REAL, notes TEXT, user_id TEXT NOT NULL DEFAULT '');
    """)

    @contextlib.contextmanager
    def ctx():
        yield conn

    saved = up.get_db_context
    up.get_db_context = ctx
    try:
        try:
            user = User(user_id="u1", email="u1@example.invalid")
        except TypeError:
            user = type("U", (), {"user_id": "u1", "email": "u1@example.invalid"})()
        r1 = asyncio.run(up._upload_workout(_Upload(CSV), False, user))
        r2 = asyncio.run(up._upload_workout(_Upload(CSV), False, user))
        more = CSV + ("3;2026-01-25 07:00:00;Legs;2400;Squat;1;100;5;0;0;;;\n"
                      "4;2026-01-25 07:00:00;Legs;2400;Squat;1;100;5;0;0;;;\n")
        r3 = asyncio.run(up._upload_workout(_Upload(more), False, user))
    finally:
        up.get_db_context = saved
    check("first upload stores both workouts", r1.workouts_imported == 2 and r1.sets_imported == 3,
          (r1.workouts_imported, r1.sets_imported))
    check("the same CSV again adds zero rows", r2.workouts_imported == 0 and r2.sets_imported == 0,
          (r2.workouts_imported, r2.sets_imported))
    check("sets attach to their own workout",
          count(conn, "SELECT count(*) FROM strong_sets s JOIN strong_workouts w ON w.id = s.workout_id "
                      "WHERE w.name = 'Push'") == 2)
    check("partly overlapping CSV: new workout in, repeats skipped, in-file repeat counted once",
          (r3.workouts_imported, r3.sets_imported) == (1, 1), (r3.workouts_imported, r3.sets_imported))
    check("the tables hold one copy",
          count(conn, "SELECT count(*) FROM strong_workouts") == 3 and count(conn, "SELECT count(*) FROM strong_sets") == 4)


def _run():
    test_dedupe()
    test_doubled_sets()
    test_m216_reviewed_duplicates()
    test_importer_idempotent()
    if _fails:
        print(f"\n{len(_fails)} FAILED: {_fails}")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
