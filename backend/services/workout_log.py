"""Writing one completed workout: the one path for the app and for MCP.

Two callers write a finished session in one go: MCP `log_workout` (Claude,
from what the person told it) and the dashboard's Describe and Quick add
(HUD-135). They used to be two INSERTs that disagreed about zones, set order
and calories; now both come through `validate` and `save`, so a bound that
holds for one holds for the other (security S5).

`validate` is pure. It takes a dict from anywhere (a request body, an MCP
call, a model's reply after workout_estimate has normalized it) and returns a
clean spec, or raises WorkoutInvalid naming the field. It never clamps:
anything out of range is refused, because a number the model or a client got
wrong is not made right by being trimmed to fit.

`save` writes the spec for one person, in one transaction, on either the
app's connection or the MCP server's (Postgres or its development SQLite
file), and reads back what was stored. A `client_key` makes a second save of
the same preview return the first workout (m195, S8).

Nothing here logs a name, a weight or a rep (S9).
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

# ─── Bounds (security checklist S4, re-applied on save as S5) ─────────────

MAX_NAME = 120
MAX_NOTES = 2000
MAX_SET_NOTES = 500
MAX_EXERCISES = 30
MAX_SETS_PER_EXERCISE = 20
MAX_SETS = 200
WEIGHT_KG = (0.0, 500.0)
REPS = (0, 200)
RPE = (1.0, 10.0)
DURATION_MINUTES = (1.0, 600.0)
MAX_DISTANCE_M = 100_000.0           # 100 km
MAX_SET_SECONDS = 600 * 60           # a set can't outlast the longest session

LB_TO_KG = 0.45359237

SET_TYPES = ("working", "warmup", "failure", "drop")
# What the card counts as a hard set (spec decision 5). Warm-up sets are out,
# and so is every set of an exercise marked as a warm-up exercise.
HARD_SET_TYPES = ("working", "failure", "drop")

DEFAULT_ACTIVITY = "strength_training"
_ACTIVITY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

DEFAULT_START = time(12, 0)


class WorkoutInvalid(ValueError):
    """A field out of range. `field` names it; the message never quotes the
    value, so nothing a model wrote reaches an error body or a log."""

    def __init__(self, field: str, message: str):
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


# ─── Pure helpers ──────────────────────────────────────────────────────────


# What makes a set a set rather than a placeholder. "Pull-ups, hack squat,
# arms" is saved as one empty set per exercise so the exercises are on
# record, but nothing was counted, so none of them is a hard set (trainer).
SET_DATA_FIELDS = ("reps", "weight_kg", "duration_seconds", "distance_meters")


def has_set_data(s: Any) -> bool:
    return any((s.get(k) if isinstance(s, dict) else s[k]) is not None for k in SET_DATA_FIELDS)


def is_hard_set(set_type: Optional[str], is_warmup_exercise: Any = False, has_data: bool = True) -> bool:
    """Working, failure or drop; not in a warm-up exercise; and not a
    placeholder with no reps, weight, duration or distance."""
    return ((set_type or "working") in HARD_SET_TYPES and not bool(is_warmup_exercise)
            and bool(has_data))


def to_kg(value: float, unit: Optional[str]) -> float:
    """A weight in kg, rounded to 0.1. `unit` is kg (default) or lb."""
    u = (unit or "kg").strip().lower().rstrip(".")
    if u in ("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms"):
        return round(float(value), 1)
    if u in ("lb", "lbs", "pound", "pounds"):
        return round(float(value) * LB_TO_KG, 1)
    raise WorkoutInvalid("weight", "unit must be kg or lb")


def clean_text(value: Any, field: str, limit: int, *, multiline: bool = False) -> str:
    """Plain text: control and format characters removed (newlines kept only
    when `multiline`), whitespace collapsed, then held to `limit`."""
    if not isinstance(value, str):
        raise WorkoutInvalid(field, "must be text")
    keep = "\n" if multiline else ""
    out = "".join(
        ch for ch in value
        if ch in keep or ch in " \t" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp")
    )
    if multiline:
        out = "\n".join(" ".join(line.split()) for line in out.split("\n")).strip()
    else:
        out = " ".join(out.split())
    if len(out) > limit:
        raise WorkoutInvalid(field, f"at most {limit} characters")
    return out


def _number(value: Any, field: str, lo: float, hi: float) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WorkoutInvalid(field, "must be a number")
    v = float(value)
    if not math.isfinite(v) or v < lo or v > hi:
        raise WorkoutInvalid(field, f"must be between {lo:g} and {hi:g}")
    return v


def _integer(value: Any, field: str, lo: int, hi: int) -> Optional[int]:
    v = _number(value, field, lo, hi)
    if v is None:
        return None
    if v != int(v):
        raise WorkoutInvalid(field, "must be a whole number")
    return int(v)


def one_year_before(today: date) -> date:
    try:
        return today.replace(year=today.year - 1)
    except ValueError:              # Feb 29
        return today.replace(year=today.year - 1, day=28)


def parse_day(value: Any, today: date) -> date:
    if value is None or value == "":
        return today
    if isinstance(value, date) and not isinstance(value, datetime):
        day = value
    elif isinstance(value, str):
        try:
            day = date.fromisoformat(value.strip())
        except ValueError:
            raise WorkoutInvalid("date", "must be YYYY-MM-DD") from None
    else:
        raise WorkoutInvalid("date", "must be YYYY-MM-DD")
    if day > today:
        raise WorkoutInvalid("date", "can't be in the future")
    if day < one_year_before(today):
        raise WorkoutInvalid("date", "must be within the last year")
    return day


def parse_hhmm(value: Any) -> Optional[time]:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise WorkoutInvalid("start_time", "must be HH:MM")
    m = _HHMM_RE.match(value.strip())
    if not m:
        raise WorkoutInvalid("start_time", "must be HH:MM")
    return time(int(m.group(1)), int(m.group(2)))


def normalize_activity(value: Any) -> Optional[str]:
    """lower_snake, as the unified list stores it ("Strength Training" ->
    "strength_training"). None when absent."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise WorkoutInvalid("activity_type", "must be text")
    s = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    if not _ACTIVITY_RE.match(s):
        raise WorkoutInvalid("activity_type", "must be a short lower_snake name")
    return s


def valid_key(value: Any) -> str:
    if not isinstance(value, str) or not _KEY_RE.match(value):
        raise WorkoutInvalid("key", "must be 16 to 64 letters, digits, _ or -")
    return value


def _set(raw: Any) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise WorkoutInvalid("sets", "each set must be an object")
    st = raw.get("set_type") or "working"
    if st not in SET_TYPES:
        raise WorkoutInvalid("set_type", f"must be one of {', '.join(SET_TYPES)}")
    raw_notes = raw.get("notes")
    notes = clean_text(raw_notes, "notes", MAX_SET_NOTES) or None if raw_notes is not None else None
    out = {
        "set_type": st,
        "weight_kg": _number(raw.get("weight_kg"), "weight_kg", *WEIGHT_KG),
        "reps": _integer(raw.get("reps"), "reps", *REPS),
        "rpe": _number(raw.get("rpe"), "rpe", *RPE),
        "duration_seconds": _number(raw.get("duration_seconds"), "duration_seconds", 0, MAX_SET_SECONDS),
        "distance_meters": _number(raw.get("distance_meters"), "distance_meters", 0, MAX_DISTANCE_M),
    }
    if notes is not None:
        out["notes"] = notes
    return out


def validate(raw: dict, today: date) -> dict:
    """A clean workout spec from untrusted input, or WorkoutInvalid.

    Keys read: name, activity_type, date, start_time, duration_minutes,
    notes, exercises [{exercise_name, sets: [{set_type, weight_kg, reps, rpe,
    duration_seconds, distance_meters}]}]. Anything else is ignored. An
    exercise with no name is skipped, and one with no sets gets one empty set
    (the shape MCP log_workout has always written for "did pull-ups")."""
    if not isinstance(raw, dict):
        raise WorkoutInvalid("workout", "must be an object")
    name = clean_text(raw.get("name"), "name", MAX_NAME) if raw.get("name") is not None else ""
    if not name:
        raise WorkoutInvalid("name", "is required")
    notes = raw.get("notes")
    notes = clean_text(notes, "notes", MAX_NOTES, multiline=True) or None if notes is not None else None

    exercises_raw = raw.get("exercises") or []
    if not isinstance(exercises_raw, list):
        raise WorkoutInvalid("exercises", "must be a list")
    exercises = []
    total_sets = 0
    for ex in exercises_raw:
        if ex is None:
            continue
        if not isinstance(ex, dict):
            raise WorkoutInvalid("exercises", "each exercise must be an object")
        sets_check = ex.get("sets")
        has_data = isinstance(sets_check, list) and any(
            isinstance(s, dict) and (has_set_data(s) or bool(s.get("notes"))) for s in sets_check
        )
        if ex.get("exercise_name") is None:
            if ex.get("name") is not None:
                raise WorkoutInvalid("exercise_name", "is required (use 'exercise_name', not 'name')")
            if has_data:
                raise WorkoutInvalid("exercise_name", "is required when sets have data")
            continue
        ex_name = clean_text(ex.get("exercise_name"), "exercise_name", MAX_NAME)
        if not ex_name:
            if has_data:
                raise WorkoutInvalid("exercise_name", "is required when sets have data")
            continue
        sets_raw = ex.get("sets")
        if sets_raw is None or sets_raw == []:
            sets_raw = [{}]
        if not isinstance(sets_raw, list):
            raise WorkoutInvalid("sets", "must be a list")
        if len(sets_raw) > MAX_SETS_PER_EXERCISE:
            raise WorkoutInvalid("sets", f"at most {MAX_SETS_PER_EXERCISE} sets per exercise")
        sets = [_set(s) for s in sets_raw]
        total_sets += len(sets)
        exercises.append({"exercise_name": ex_name, "sets": sets,
                          "new_exercise": ex.get("new_exercise") is True})
        if len(exercises) > MAX_EXERCISES:
            raise WorkoutInvalid("exercises", f"at most {MAX_EXERCISES} exercises")
    if total_sets > MAX_SETS:
        raise WorkoutInvalid("sets", f"at most {MAX_SETS} sets in all")

    activity = normalize_activity(raw.get("activity_type"))
    return {
        "name": name,
        "activity_type": activity,
        "date": parse_day(raw.get("date"), today),
        "start_time": parse_hhmm(raw.get("start_time")),
        "duration_minutes": _number(raw.get("duration_minutes"), "duration_minutes", *DURATION_MINUTES),
        "notes": notes,
        "exercises": exercises,
    }


def counts(spec: dict) -> dict:
    sets = [s for ex in spec["exercises"] for s in ex["sets"]]
    return {
        "exercise_count": len(spec["exercises"]),
        "set_count": len(sets),
        "hard_sets": sum(1 for s in sets if is_hard_set(s["set_type"], False, has_set_data(s))),
    }


def safe_zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(name or "Europe/London")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Europe/London")


def session_times(spec: dict, tz: ZoneInfo, now_utc: datetime
                  ) -> tuple[datetime, Optional[datetime], Optional[int]]:
    """(start, end, duration_seconds) as aware UTC instants.

    A start time given is wall-clock in `tz`. Without one, a session dated
    today is taken to have just ended (logging after the session is how this
    is used), and an earlier one starts at 12:00, as MCP has always done."""
    duration_s = int(round(spec["duration_minutes"] * 60)) if spec["duration_minutes"] else None
    now_local = now_utc.astimezone(tz)
    if spec["start_time"] is not None:
        start_local = datetime.combine(spec["date"], spec["start_time"], tzinfo=tz)
    elif spec["date"] == now_local.date():
        start_local = now_local - timedelta(seconds=duration_s or 0)
        # A long session logged just after midnight would start yesterday;
        # keep it on the day it was logged for.
        if start_local.date() != spec["date"]:
            start_local = datetime.combine(spec["date"], time(0, 0), tzinfo=tz)
        start_local = start_local.replace(second=0, microsecond=0)
    else:
        start_local = datetime.combine(spec["date"], DEFAULT_START, tzinfo=tz)
    start = start_local.astimezone(timezone.utc)
    end = start + timedelta(seconds=duration_s) if duration_s else None
    return start, end, duration_s


# ─── Writing ───────────────────────────────────────────────────────────────


def _is_sqlite(conn) -> bool:
    import sqlite3
    return isinstance(conn, sqlite3.Connection)


@contextmanager
def _transaction(conn):
    """All-or-nothing on either connection: the MCP wrapper's transaction(),
    else commit/rollback (the app's pooled connection, or SQLite)."""
    tx = getattr(type(conn), "transaction", None)
    if tx is not None:
        with conn.transaction():
            yield conn
        return
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _pkey_collision(exc: Exception) -> bool:
    """A duplicate primary key: the table's id sequence is behind its rows
    (a restore or a manual insert), not a real duplicate."""
    diag = getattr(exc, "diag", None)
    name = getattr(diag, "constraint_name", None) or ""
    return getattr(exc, "pgcode", None) == "23505" and name.endswith("_pkey")


def _resync_sequences(conn) -> None:
    for table in ("manual_workouts", "manual_sets"):
        conn.execute(
            f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
            f"COALESCE((SELECT MAX(id) FROM {table}), 1))"
        )
    conn.commit()


def _write(conn, user_id: int, spec: dict, start, end, duration_s, tz_name: str,
           client_key: Optional[str]) -> tuple[int, bool]:
    from ..utils.calories import estimate_strength_calories

    sqlite = _is_sqlite(conn)
    if sqlite:                      # the dev file stores naive UTC
        start = start.replace(tzinfo=None)
        end = end.replace(tzinfo=None) if end else None

    cols = ["user_id", "name", "start_time", "end_time", "duration_seconds", "notes",
            "timezone", "status"]
    vals: list = [user_id, spec["name"], start, end, duration_s, spec["notes"], tz_name, "completed"]
    # Written only when there is one, so a database that predates the column
    # (MCP's development SQLite file) takes the same insert it always did.
    if spec["activity_type"]:
        cols.append("activity_type")
        vals.append(spec["activity_type"])
    if client_key:
        cols.append("client_key")
        vals.append(client_key)
    sql = (f"INSERT INTO manual_workouts ({', '.join(cols)}) "
           f"VALUES ({', '.join('?' for _ in cols)})")
    if client_key:
        # The predicate is spelled out because the index is partial (m195).
        sql += " ON CONFLICT (user_id, client_key) WHERE client_key IS NOT NULL DO NOTHING"
    sql += " RETURNING id"

    with _transaction(conn):
        row = conn.execute(sql, tuple(vals)).fetchone()
        if row is None:
            # The same key was saved before (a double tap, a retry): that
            # workout, untouched. A concurrent first save holds the row lock
            # until it commits, so this sees it.
            existing = conn.execute(
                "SELECT id FROM manual_workouts WHERE user_id = ? AND client_key = ?",
                (user_id, client_key),
            ).fetchone()
            if existing is None:
                raise RuntimeError("save key conflicted but no workout holds it")
            return int(existing["id"]), False
        workout_id = int(row["id"])

        # One running order across the workout, so a session reads back
        # grouped by exercise rather than interleaved.
        order = 0
        volume = 0.0
        for ex in spec["exercises"]:
            for st in ex["sets"]:
                order += 1
                if st.get("notes") is not None:
                    conn.execute(
                        "INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, "
                        "set_type, weight_kg, reps, rpe, distance_meters, duration_seconds, notes) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (workout_id, user_id, ex["exercise_name"], order, st["set_type"],
                         st["weight_kg"], st["reps"], st["rpe"], st["distance_meters"],
                         st["duration_seconds"], st["notes"]),
                    )
                else:
                    conn.execute(
                        "INSERT INTO manual_sets (workout_id, user_id, exercise_name, set_order, "
                        "set_type, weight_kg, reps, rpe, distance_meters, duration_seconds) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (workout_id, user_id, ex["exercise_name"], order, st["set_type"],
                         st["weight_kg"], st["reps"], st["rpe"], st["distance_meters"],
                         st["duration_seconds"]),
                    )
                if st["set_type"] == "working":
                    volume += (st["weight_kg"] or 0) * (st["reps"] or 0)
        if spec["exercises"] and order == 0:
            raise RuntimeError("exercises were provided but zero sets were written")

        # Calories the way the app computes them when a session is finished,
        # so a workout saved here doesn't arrive with none (m110).
        conn.execute(
            "UPDATE manual_workouts SET calories = ? WHERE id = ? AND user_id = ?",
            (estimate_strength_calories(duration_s, volume), workout_id, user_id),
        )
    return workout_id, True


def save(conn, user_id: int, spec: dict, *, tz_name: str, now_utc: Optional[datetime] = None,
         client_key: Optional[str] = None, strict_names: bool = False,
         new_exercise: bool = False) -> dict:
    """Write a validated spec as one completed workout for `user_id` and
    return what was stored (see `stored`). With `client_key`, a repeat
    returns the first workout with `created: False`.

    Exercise names are resolved first (HUD-283, services/exercise_names.py):
    aliases and spelling variants are stored under the canonical name, a
    weight in a name is refused, and a name matching nothing known raises
    ExerciseNameError when `strict_names` (MCP), or when it has a close match
    (the app), unless `new_exercise` says a new exercise is meant."""
    if client_key is not None:
        valid_key(client_key)
    from .exercise_names import resolve_spec
    resolve_spec(conn, user_id, spec, strict=strict_names, new_exercise=new_exercise)
    tz = safe_zone(tz_name)
    start, end, duration_s = session_times(spec, tz, now_utc or datetime.now(timezone.utc))
    try:
        workout_id, created = _write(conn, user_id, spec, start, end, duration_s, tz.key, client_key)
    except Exception as e:
        if not _pkey_collision(e):
            raise
        # Postgres sequences can lag the table (a restore, a hand insert):
        # move them past the max id and try once more.
        logger.warning("workout save: id sequence behind for user %s; resyncing", user_id)
        _resync_sequences(conn)
        workout_id, created = _write(conn, user_id, spec, start, end, duration_s, tz.key, client_key)
    out = stored(conn, user_id, workout_id)
    out["created"] = created
    return out


def _as_utc(value) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def stored(conn, user_id: int, workout_id: int) -> dict:
    """The saved workout as it reads back, owner-scoped."""
    w = conn.execute(
        "SELECT id, name, start_time, timezone, duration_seconds, calories, notes, activity_type "
        "FROM manual_workouts WHERE id = ? AND user_id = ?",
        (workout_id, user_id),
    ).fetchone()
    if w is None:
        raise LookupError("workout not found")
    warmup = "0 AS is_warmup_exercise" if _is_sqlite(conn) else "is_warmup_exercise"
    sets = conn.execute(
        f"SELECT exercise_name, set_type, {warmup}, reps, weight_kg, duration_seconds, "
        "distance_meters FROM manual_sets WHERE workout_id = ? AND user_id = ?",
        (workout_id, user_id),
    ).fetchall()
    tz = safe_zone(w["timezone"])
    local = _as_utc(w["start_time"]).astimezone(tz)
    dur = w["duration_seconds"]
    return {
        "id": int(w["id"]),
        "name": w["name"],
        "date": local.date().isoformat(),
        "start_time": local.strftime("%H:%M"),
        "timezone": tz.key,
        "duration_minutes": round(dur / 60, 2) if dur else None,
        "activity_type": w["activity_type"] or DEFAULT_ACTIVITY,
        "exercises": len({s["exercise_name"] for s in sets}),
        "sets": len(sets),
        "hard_sets": sum(1 for s in sets
                         if is_hard_set(s["set_type"], s["is_warmup_exercise"], has_set_data(s))),
        "calories": w["calories"],
        "notes": w["notes"],
    }
