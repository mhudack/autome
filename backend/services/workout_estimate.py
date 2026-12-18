"""Free text to a workout preview (HUD-135, POST /api/workouts/estimate).

"Full body — squat 115x3, bench 90x6, 67 min" goes to the person's Claude on
the extract path (claude_extract.extract_text): no tools, one turn, the text
fenced as data (security S3; the lead's decision over spec decision 2). The
reply is untrusted output and goes through `parse_reply`: one JSON object,
only the keys below, weights converted from pounds here rather than by the
model, and then workout_log.validate's bounds. Anything out of range is
"Couldn't read a workout from that.", never a clamped guess (S4).

The estimate writes nothing. The save is POST /api/workouts/save, which
validates again (S5).

Cost (finance, C1-C3): recorded as feature `workout_estimate`. A person on
the shared fallback, or whose connection the broker can't confirm, gets at
most FALLBACK_DAILY_CAP estimates in 24 hours; the next is the same 429 as a
busy runner. People confirmed on their own Claude have no cap.

Logs carry lengths and user ids only: never the text, the reply, an exercise
name, a weight or a rep (S9).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from datetime import date
from typing import Any, Optional

from . import workout_log
from .workout_log import WorkoutInvalid

logger = logging.getLogger(__name__)

FEATURE = "workout_estimate"
MAX_TEXT = 2000
FALLBACK_DAILY_CAP = 10
UNREADABLE = "Couldn't read a workout from that."

PROMPT = """Read the workout described in the data below and return it as one JSON object.

Today is {today}. Resolve "yesterday", weekday names and similar against that date.

Return exactly this shape, with no other keys:
{{"name": string, "activity_type": string, "date": "YYYY-MM-DD" or null,
  "start_time": "HH:MM" or null, "duration_minutes": number or null,
  "exercises": [{{"exercise_name": string,
                  "sets": [{{"set_type": "working" | "warmup" | "failure" | "drop",
                             "weight": number or null, "unit": "kg" | "lb" | null,
                             "reps": integer or null, "rpe": number or null,
                             "duration_seconds": number or null,
                             "distance_meters": number or null}}]}}],
  "notes": string or null}}

Rules:
- name: a short title for the session, e.g. "Full body" or "Evening run".
- activity_type: lower_snake, e.g. strength_training, running, cycling,
  swimming, rowing, yoga, pilates, hiit, hiking, other.
- Read "AxB" (or "A×B") by its first number:
  - When A is a plausible load (more than 20, or written with kg or lb), it
    is weight×reps: "115x3" is one set of 3 reps at 115.
  - When there is no weight, or the weight comes after "@" or "at", it is
    sets×reps: "3x5" is three sets of 5 reps with no weight; "3x5 @100" and
    "3x5 at 100" are three sets of 5 reps at 100.
  - Three numbers are weight×reps×sets: "100x5x3" is three sets of 5 reps at 100.
  Repeat a set object once per set.
- weight: the number as written, with its unit: "lb" only when the text says
  lb, lbs or pounds; otherwise "kg". Bodyweight exercises have weight null.
- Use canonical exercise names for specific exercises, e.g. "Squat",
  "Bench Press", "Deadlift", "Pull Up".
- Keep vague items as written, e.g. "Arms" stays "Arms": don't expand them
  into specific exercises. An exercise with no numbers gets "sets": [].
- Leave out anything the text does not say. Never invent a duration, a time,
  a weight or reps.
- If the data does not describe a workout, return {{"name": null}}."""

# What the model may send, per level. Anything else is dropped (S4).
_TOP_KEYS = ("name", "activity_type", "date", "start_time", "duration_minutes", "exercises", "notes")
_EXERCISE_KEYS = ("exercise_name", "sets")
_SET_KEYS = ("set_type", "weight", "unit", "weight_kg", "reps", "rpe", "duration_seconds",
             "distance_meters")

_JSON_OBJECT = re.compile(r"\{.*\}", re.S)


class Unreadable(ValueError):
    """The reply wasn't a workout, or wasn't one within bounds."""


def build_prompt(today: date) -> str:
    return PROMPT.format(today=today.isoformat())


def _first_object(text: str) -> dict:
    if not text:
        raise Unreadable("empty reply")
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lstrip().lower().startswith("json"):
            cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
    m = _JSON_OBJECT.search(cleaned)
    if not m:
        raise Unreadable("no JSON object")
    try:
        obj = json.loads(m.group(0))
    except (json.JSONDecodeError, RecursionError):
        raise Unreadable("invalid JSON") from None
    if not isinstance(obj, dict):
        raise Unreadable("not an object")
    return obj


def _set_from_model(s: Any) -> dict:
    if not isinstance(s, dict):
        raise Unreadable("set is not an object")
    s = {k: s[k] for k in _SET_KEYS if k in s}
    weight = s.pop("weight", None)
    unit = s.pop("unit", None)
    if weight is not None:
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise Unreadable("weight is not a number")
        s["weight_kg"] = workout_log.to_kg(weight, unit)
    return s


def normalize(obj: dict) -> dict:
    """The model's object reduced to the keys workout_log.validate reads,
    with weights in kg."""
    top = {k: obj[k] for k in _TOP_KEYS if k in obj}
    exercises = top.get("exercises")
    if exercises is not None:
        if not isinstance(exercises, list):
            raise Unreadable("exercises is not a list")
        if len(exercises) > workout_log.MAX_EXERCISES:
            raise Unreadable("too many exercises")
        clean = []
        for ex in exercises:
            if not isinstance(ex, dict):
                raise Unreadable("exercise is not an object")
            ex = {k: ex[k] for k in _EXERCISE_KEYS if k in ex}
            sets = ex.get("sets")
            if sets is not None:
                if not isinstance(sets, list):
                    raise Unreadable("sets is not a list")
                if len(sets) > workout_log.MAX_SETS_PER_EXERCISE:
                    raise Unreadable("too many sets")
                ex["sets"] = [_set_from_model(s) for s in sets]
            clean.append(ex)
        top["exercises"] = clean
    return top


def parse_reply(text: str, today: date) -> dict:
    """The model's reply as a validated spec, or Unreadable."""
    obj = _first_object(text)
    if not obj.get("name"):
        raise Unreadable("not a workout")
    try:
        spec = workout_log.validate(normalize(obj), today)
    except WorkoutInvalid as e:
        raise Unreadable(f"out of bounds: {e.field}") from None
    if not spec["activity_type"]:
        spec["activity_type"] = workout_log.DEFAULT_ACTIVITY if spec["exercises"] else "other"
    return spec


def preview(spec: dict, *, key: str, tz_name: str) -> dict:
    """The estimate's response body (docs/plans/hud-135-api.md)."""
    return {
        "key": key,
        "name": spec["name"],
        "activity_type": spec["activity_type"],
        "date": spec["date"].isoformat(),
        "start_time": spec["start_time"].strftime("%H:%M") if spec["start_time"] else None,
        "duration_minutes": spec["duration_minutes"],
        "timezone": tz_name,
        "exercises": [
            {"exercise_name": ex["exercise_name"],
             "sets": [dict(s) for s in ex["sets"]]}
            for ex in spec["exercises"]
        ],
        **workout_log.counts(spec),
        "notes": spec["notes"],
    }


# ─── The shared-fallback cap (C2) ──────────────────────────────────────────
#
# Shared with food text estimates (HUD-136, services/food_estimate.py), which
# pass their own `feature` and `cap`. Each feature counts separately.

_recent: dict[tuple, deque] = {}
_recent_lock = threading.Lock()
_WINDOW_S = 24 * 3600


def _memory_count(user_id: int, now: float, feature: str = FEATURE) -> int:
    with _recent_lock:
        q = _recent.get((feature, user_id))
        if not q:
            return 0
        while q and now - q[0] > _WINDOW_S:
            q.popleft()
        return len(q)


# Held across the count and the note, so two estimates at once can't both
# read 9 and both run (security).
_reserve_lock = threading.Lock()


def reserve_fallback_call(conn, user_id: int, now: Optional[float] = None, *,
                          feature: str = FEATURE, cap: int = FALLBACK_DAILY_CAP) -> bool:
    """Count this person's `feature` runs in the last 24 hours and, if they
    are under `cap`, note this one, as one step. False means capped."""
    now = time.time() if now is None else now
    with _reserve_lock:
        if fallback_calls_today(conn, user_id, now, feature=feature) >= cap:
            return False
        note_fallback_call(user_id, now, feature=feature)
        return True


def note_fallback_call(user_id: int, now: Optional[float] = None, feature: str = FEATURE) -> None:
    now = time.time() if now is None else now
    with _recent_lock:
        _recent.setdefault((feature, user_id), deque()).append(now)


# Recorded usage is the durable count (a reload empties the in-memory one).
# Every estimate this person made in 24 hours counts, whoever paid: the cap
# applies only while they are on the fallback, and counting only
# billing='server' would miss runs whose billing the broker didn't report.
USAGE_COUNT_SQL = (
    "SELECT COUNT(*) AS n FROM usage_events "
    "WHERE user_id = %s AND category = 'ai' AND meta->>'feature' = %s "
    "AND occurred_at > now() - interval '24 hours'"
)


def fallback_calls_today(conn, user_id: int, now: Optional[float] = None,
                         feature: str = FEATURE) -> int:
    now = time.time() if now is None else now
    recorded = 0
    try:
        row = conn.execute(USAGE_COUNT_SQL, (user_id, feature)).fetchone()
        recorded = int((row["n"] if row else 0) or 0)
    except Exception:
        logger.warning("%s: usage count failed for user %s", feature, user_id)
        try:
            conn.rollback()
        except Exception:
            pass
    return max(recorded, _memory_count(user_id, now, feature))


def on_shared_fallback(user_id: int) -> Optional[bool]:
    """Whether this person's runs go on the server's fallback: True, False,
    or None when the broker can't say. The route treats None as the fallback
    (capped), since only a definite own login is exempt (security).
    Operators always run extraction on the fallback."""
    from . import claude_tenants as ct
    try:
        from .claude_channel import is_operator_user
        if is_operator_user(int(user_id)):
            return True
    except Exception:
        pass
    try:
        st = ct.status(int(user_id))
    except Exception:
        return None
    if not st.get("connected"):
        return None
    return st.get("method") == "shared"
