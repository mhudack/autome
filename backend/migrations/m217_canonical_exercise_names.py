"""
Migration 217: one name per exercise, in the log and in the library (HUD-283).

For each Strong import, normalize spelling and extract setup notes and
weights from exercise names. Equipment-specific aliases require a matching
canonical name in the same person's import.

  * a manual-era name that differs from a Strong name only by case,
    punctuation, word order or a plural takes the Strong spelling;
  * every confirmed merge becomes an alias row, so the next variant maps on
    write; the Romanian Deadlift alias (it assumed equipment) is removed;
  * every Strong name, and every merge target, is seeded into the person's
    exercise library, and their custom entries that duplicate one of those
    are removed.

Anything else is left alone: "when in doubt, don't merge". Names still unmerged
are written to the log with their set counts (kind 'unmerged').

Reversible: every change is first written to exercise_rename_log_m217, and
`undo(conn)` puts it all back. user_exercise_summary is rebuilt for each person
whose rows changed. Rerun-safe.
"""

import json
import re

MIGRATION_VERSION = 217

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '10s'"

# variant (lowercase) -> canonical name
MERGES = {
    "dumbbell curl": "Bicep Curl (Dumbbell)",
    "bicep curl": "Bicep Curl (Dumbbell)",
    "barbell curl": "Bicep Curl (Barbell)",
    "oblique lift": "Oblique Lift",
    "sumo deadlift": "Sumo Deadlift (Barbell)",
    "barbell sumo deadlift": "Sumo Deadlift (Barbell)",
    "lat pulldown": "Lat Pulldown (Cable)",
    "leg extension": "Leg Extension (Machine)",
    "shoulder press": "Shoulder Press (Dumbbell)",
    "face pull": "Face Pull (Cable)",
    "single arm dumbbell row": "Bent Over One Arm Row (Dumbbell)",
    "hamstring curl": "Leg Curl",
    "hip thrust": "Hip Thrust (Barbell)",
    "barbell hip thrust": "Hip Thrust (Barbell)",
    "mcgill curlup": "McGill Curl-Up",
    "mcgill curl-up": "McGill Curl-Up",
    "mcgill crunch": "McGill Curl-Up",
    "plank shoulder taps": "Plank Shoulder Taps",
    "plank with shoulder taps": "Plank Shoulder Taps",
    "shoulder taps": "Plank Shoulder Taps",
    "shoulder rotations (dumbbell)": "Shoulder Rotation Prone",
    "big three warmup circuit": "Big Three",
}

TARGETS = frozenset(MERGES.values()) | {
    "Single Leg Romanian Deadlift"}

# The alias that assumed equipment the name doesn't state: alias -> the
# canonical name it was written with.
REMOVED_ALIASES = {"romanian deadlift": "Romanian Deadlift (Dumbbell)"}

_BIG_THREE = re.compile(
    r"^big three warmup circuit(?:\s*\(\s*([\d.]+)\s*(lb|lbs|kg|kgs)\s*(?:dumbbells?|db)?\s*\))?$",
    re.IGNORECASE)
_SINGLE_LEG_RDL = re.compile(r"^single leg rdl\s*\((.*)\)$", re.IGNORECASE)
_LOAD_SUFFIX = re.compile(r"^(.*?)\s*\(([^()]*\d\s*(?:kg|kgs|lb|lbs)\b[^()]*)\)$", re.IGNORECASE)

LB_TO_KG = 0.45359237


def _key(name: str) -> str:
    from backend.services.exercise_names import name_key
    return name_key(name)


_BARE_LOAD = re.compile(r"^\s*([\d.]+)\s*(lb|lbs|kg|kgs)\s*$", re.IGNORECASE)


def merges_for(strong_names):
    """Only use equipment labels supported by the person's own import."""
    have = set(strong_names)
    return {v: t for v, t in MERGES.items() if t in have or "(" not in t}


def plan_set(name, weight, notes, source, canon_by_key, merges):
    """Return the normalized name, weight and setup notes for one set."""
    new, w, n = (name or "").strip(), weight, notes
    setup = None

    m = _BIG_THREE.match(new)
    s = _SINGLE_LEG_RDL.match(new)
    if m:
        new = "Big Three"
        if m.group(1) and w is None:
            kg = float(m.group(1)) * (LB_TO_KG if m.group(2).lower().startswith("lb") else 1.0)
            w = round(kg, 1)
    elif s:
        new, setup = "Single Leg Romanian Deadlift", s.group(1).strip()
    elif source != "strong":
        m = _LOAD_SUFFIX.match(new)
        if m:
            new, setup = m.group(1).strip(), m.group(2).strip()
            b = _BARE_LOAD.match(setup)
            if b and w is None:
                # "(24 kg)" is the load itself: it belongs in weight_kg.
                w = round(float(b.group(1)) * (LB_TO_KG if b.group(2).lower().startswith("lb") else 1.0), 1)
                setup = None

    low = new.lower()
    if low in merges:
        new = merges[low]
    elif source != "strong" and _key(new) in canon_by_key:
        new = canon_by_key[_key(new)]

    if setup:
        tag = f"Setup: {setup}"
        if not n:
            n = tag
        elif tag not in n:
            n = f"{n} ({tag})"
    return new, w, n


def _equipment(name):
    m = re.search(r"\(([^()]+)\)\s*$", name)
    return m.group(1).strip() if m else None


def _log(conn, ph, user_id, kind, ref_id=None, old_name=None, new_name=None,
         old_weight=None, old_notes=None, row=None):
    conn.execute(
        f"INSERT INTO exercise_rename_log_m217 "
        f"(user_id, kind, ref_id, old_name, new_name, old_weight, old_notes, row_json) "
        f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
        (user_id, kind, ref_id, old_name, new_name, old_weight, old_notes,
         json.dumps(dict(row), default=str, sort_keys=True) if row is not None else None))


def _rename_sets(conn, ph, user_id, changed):
    rows = conn.execute(
        f"SELECT ms.id, ms.exercise_name, ms.weight_kg, ms.notes, "
        f"mw.source FROM manual_sets ms JOIN manual_workouts mw ON mw.id = ms.workout_id "
        f"WHERE ms.user_id = {ph} AND ms.exercise_name IS NOT NULL", (user_id,)).fetchall()
    strong_names = sorted({r["exercise_name"].strip() for r in rows if r["source"] == "strong"})
    canon_by_key = {}
    for n in strong_names:
        canon_by_key.setdefault(_key(n), n)
    merges = merges_for(strong_names)
    count = 0
    left: dict = {}
    for r in rows:
        new, w, n = plan_set(r["exercise_name"], r["weight_kg"], r["notes"],
                             r["source"], canon_by_key, merges)
        if (new, w, n) != (r["exercise_name"], r["weight_kg"], r["notes"]):
            _log(conn, ph, user_id, "set", r["id"], r["exercise_name"], new, r["weight_kg"], r["notes"])
            conn.execute(f"UPDATE manual_sets SET exercise_name = {ph}, weight_kg = {ph}, notes = {ph} "
                         f"WHERE id = {ph}", (new, w, n, r["id"]))
            count += 1
            changed.add(user_id)
        if r["source"] != "strong" and _key(new) not in canon_by_key and new not in TARGETS:
            left[new] = left.get(new, 0) + 1
    return count, strong_names, merges, left


def _aliases(conn, ph, user_id, merges):
    added = removed = 0
    existing = {r["alias"].lower(): r for r in conn.execute(
        f"SELECT * FROM exercise_aliases WHERE user_id = {ph}", (user_id,)).fetchall()}
    for alias, wrong in REMOVED_ALIASES.items():
        row = existing.get(alias)
        if row and row["canonical_name"] == wrong:
            _log(conn, ph, user_id, "alias_removed", row["id"], row["alias"], row["canonical_name"], row=row)
            conn.execute(f"DELETE FROM exercise_aliases WHERE id = {ph}", (row["id"],))
            removed += 1
    for variant, target in merges.items():
        if variant == target.lower():
            continue
        row = existing.get(variant)
        if row is None:
            cur = conn.execute(
                f"INSERT INTO exercise_aliases (user_id, alias, canonical_name, origin) "
                f"VALUES ({ph}, {ph}, {ph}, 'manual') RETURNING id", (user_id, variant, target))
            _log(conn, ph, user_id, "alias_added", cur.fetchone()["id"], variant, target)
            added += 1
        elif row["canonical_name"] == target and row["origin"] != "manual":
            # An automatic guess that matches a decision: now a decision. Only
            # 'manual' aliases are applied when a set is written.
            _log(conn, ph, user_id, "alias_origin", row["id"], row["origin"], "manual")
            conn.execute(f"UPDATE exercise_aliases SET origin = 'manual' WHERE id = {ph}", (row["id"],))
    return added, removed


def _library(conn, ph, user_id, strong_names, merges):
    wanted = {n: None for n in strong_names}
    for target in merges.values():
        wanted[target] = None
    lib = conn.execute(
        f"SELECT * FROM exercise_library WHERE user_id = {ph} OR user_id IS NULL", (user_id,)).fetchall()
    keymap: dict = {}
    for r in lib:
        keymap.setdefault(_key(r["name"]), set()).add(r["id"])
    present = {r["name"] for r in lib}
    shared = {_key(r["name"]) for r in lib if r["user_id"] is None}
    seeded = 0
    for name in sorted(wanted):
        # A built-in with this key stands; the person's own entry with the
        # same key but another spelling ("Oblique lift") is replaced below.
        if name in present or _key(name) in shared:
            continue
        # The person's own entry for the same exercise ("Sumo Deadlift" for
        # "Sumo Deadlift (Barbell)") is what this replaces: keep its details.
        old = next((r for r in lib if r["user_id"] == user_id and r["is_custom"]
                    and (merges.get(r["name"].lower()) == name or _key(r["name"]) == _key(name))), None)
        cur = conn.execute(
            f"INSERT INTO exercise_library (name, category, muscle_group, equipment, is_compound, is_time_based, "
            f"is_custom, user_id) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, TRUE, {ph}) "
            f"ON CONFLICT DO NOTHING RETURNING id",
            (name, old["category"] if old else "Other", old["muscle_group"] if old else None,
             _equipment(name) or (old["equipment"] if old else None),
             bool(old["is_compound"]) if old else False, bool(old["is_time_based"]) if old else False, user_id))
        row = cur.fetchone()
        if row:
            _log(conn, ph, user_id, "library_added", row["id"], None, name)
            keymap.setdefault(_key(name), set()).add(row["id"])
            seeded += 1
    canon = {_key(n): n for n in wanted}
    removed = 0
    for r in lib:
        if not r["is_custom"] or r["user_id"] != user_id:
            continue
        target = merges.get(r["name"].lower()) or canon.get(_key(r["name"]))
        # Only when the canonical entry is a different row that stays.
        if target and keymap.get(_key(target), set()) - {r["id"]}:
            _log(conn, ph, user_id, "library_removed", r["id"], r["name"], target, row=r)
            conn.execute(f"DELETE FROM exercise_library WHERE id = {ph}", (r["id"],))
            keymap[_key(r["name"])].discard(r["id"])
            removed += 1
    return seeded, removed


def run(conn, ph: str = "%s") -> dict:
    """Apply the cleanup. Portable (`?` or `%s`) so a test can run it on
    SQLite; `exercise_rename_log_m217` must exist. Returns what changed."""
    users = [r["user_id"] for r in conn.execute(
        "SELECT DISTINCT user_id FROM manual_workouts WHERE source = 'strong' AND user_id IS NOT NULL "
        "ORDER BY user_id").fetchall()]
    changed: set = set()
    out = {"sets": 0, "aliases_added": 0, "aliases_removed": 0, "library_added": 0,
           "library_removed": 0, "users": [], "unmerged": {}}
    for uid in users:
        conn.execute(f"DELETE FROM exercise_rename_log_m217 WHERE kind = 'unmerged' AND user_id = {ph}", (uid,))
        n, strong_names, merges, left = _rename_sets(conn, ph, uid, changed)
        out["sets"] += n
        a, r = _aliases(conn, ph, uid, merges)
        out["aliases_added"] += a
        out["aliases_removed"] += r
        s, d = _library(conn, ph, uid, strong_names, merges)
        out["library_added"] += s
        out["library_removed"] += d
        for name, c in left.items():
            _log(conn, ph, uid, "unmerged", None, name, None, row={"sets": c})
        out["unmerged"][uid] = left
    out["users"] = sorted(changed)
    return out


def undo(conn, ph: str = "%s") -> list:
    """Put back everything `run` changed, newest change first. Returns the
    people whose sets moved: after committing, rebuild their
    user_exercise_summary with `_refresh`."""
    rows = conn.execute("SELECT * FROM exercise_rename_log_m217 ORDER BY id DESC").fetchall()
    for r in rows:
        kind = r["kind"]
        if kind == "set":
            # A set edited since the migration (renamed again) is left alone.
            conn.execute(f"UPDATE manual_sets SET exercise_name = {ph}, weight_kg = {ph}, notes = {ph} "
                         f"WHERE id = {ph} AND exercise_name = {ph}",
                         (r["old_name"], r["old_weight"], r["old_notes"], r["ref_id"], r["new_name"]))
        elif kind == "alias_origin":
            conn.execute(f"UPDATE exercise_aliases SET origin = {ph} WHERE id = {ph}", (r["old_name"], r["ref_id"]))
        elif kind == "alias_added":
            conn.execute(f"DELETE FROM exercise_aliases WHERE id = {ph}", (r["ref_id"],))
        elif kind == "library_added":
            conn.execute(f"DELETE FROM exercise_library WHERE id = {ph}", (r["ref_id"],))
        elif kind in ("alias_removed", "library_removed"):
            row = json.loads(r["row_json"])
            cols = list(row)
            table = "exercise_aliases" if kind == "alias_removed" else "exercise_library"
            conn.execute(
                f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(ph for _ in cols)})",
                tuple(row[c] for c in cols))
    conn.execute("DELETE FROM exercise_rename_log_m217")
    return sorted({r["user_id"] for r in rows if r["kind"] == "set" and r["user_id"] is not None})


def _refresh(uid) -> None:
    try:
        from backend.services.exercise_cache import refresh_user_exercise_cache
        refresh_user_exercise_cache(uid)
    except Exception as e:  # noqa: BLE001
        print(f"  exercise cache refresh failed for user {uid}: {type(e).__name__}")


def migrate(conn) -> None:
    conn.execute(LOCK_TIMEOUT)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS exercise_rename_log_m217 (
            id BIGSERIAL PRIMARY KEY,
            user_id INTEGER,
            kind TEXT NOT NULL,
            ref_id INTEGER,
            old_name TEXT,
            new_name TEXT,
            old_weight DOUBLE PRECISION,
            old_notes TEXT,
            row_json TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    out = run(conn)
    conn.commit()
    print(f"  {out['sets']} sets renamed; aliases +{out['aliases_added']} -{out['aliases_removed']}; "
          f"library +{out['library_added']} -{out['library_removed']}; "
          f"{sum(len(v) for v in out['unmerged'].values())} manual-era names left unmerged "
          f"(kind 'unmerged' in exercise_rename_log_m217)")
    for uid in out["users"]:
        _refresh(uid)
    print(f"  Migration {MIGRATION_VERSION} complete")
