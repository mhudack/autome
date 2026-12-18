"""The dashboard Workouts card's one summary (HUD-135, GET /api/workouts/home).

Two halves. The rules are pure functions over plain rows, so they can be
tested without a database: what counts as a session, when a manual session
and an Oura one are the same session, what a hard set is, which local day a
session belongs to, and the week figures. `build_home` does the reading:
four owner-scoped queries over the window the card needs, plus two small
history reads only when the window is too short to answer from.

The rules (spec decisions 3 to 6; personal-trainer signs off on them):

* A session is a completed manual workout (the live log, MCP, the Strong
  archive and HealthKit imports all live in manual_workouts), or an Oura
  workout of 10 minutes or more. Walking, house work and yard work are
  never sessions, from either source: Oura logs five to ten walks a day.
* A manual session and an Oura session are one session when they fall on the
  same local day, are the same activity (manual strength matches Oura's
  `strengthTraining`), and either overlap or differ in duration by at most
  max(10 min, 20%). A manual session with no duration absorbs the day's Oura
  session of its activity when there is exactly one. The manual copy wins. The duration rule is the one that
  matters in practice: MCP-logged sessions often carry a guessed start time
  (07:00 against Oura's 08:39), never a guessed length.
* Hard sets are working, failure and drop sets, and never a set of an
  exercise marked as a warm-up exercise, nor a placeholder set with no reps,
  weight, duration or distance.
* A manual session's day is its start in its own `timezone`; an Oura
  session's is Oura's `day`. Today is the person's today (`today_for`).
  Weeks are ISO, Monday first.
* `planned_today` (HUD-355) lists planned workouts dated today as
  {id, name, exercise_count, set_count}. A plan is not a session: it is in no
  figure on this card.
* Tonnage (HUD-141, `weeks`) is weight_kg x reps over a strength session's
  hard sets that carry both a weight and reps. Weights are stored in kg
  (pounds are converted on the way in). A week with strength sessions but no
  such set has no tonnage (null), not zero: Oura records a session, never
  its sets. Zone 2 minutes come from services/zone2.py, the definition
  /api/oura/zone2 uses.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from .workout_log import DEFAULT_ACTIVITY, HARD_SET_TYPES, SET_DATA_FIELDS, safe_zone

logger = logging.getLogger(__name__)

MIN_OURA_SECONDS = 600
MIN_PELOTON_SECONDS = 600
# Normalized (lowercase, letters and digits only). The router's
# AMBIENT_ACTIVITIES is the Oura spelling of the same three.
AMBIENT = frozenset({"walking", "housework", "yardwork"})
# Non-training Peloton classes (sleep meditations, 5-min post-ride stretches)
# stay visible in /api/workouts/list but don't inflate workout session counts.
NON_SESSION_PELOTON = frozenset({"meditation", "mindfulness", "stretching", "cooldown", "flexibility", "recovery"})
STRENGTH = frozenset({
    "strength", "strengthtraining", "traditionalstrengthtraining",
    "functionalstrengthtraining", "weightlifting", "weighttraining",
})
DEDUPE_MIN_SECONDS = 600
DEDUPE_FRACTION = 0.20
AVG_WEEKS = 8
TREND_WEEKS = 12


def activity_key(activity: Optional[str]) -> str:
    """One spelling per activity: "strength_training", "strengthTraining" and
    a HealthKit "traditional_strength_training" are all "strength"."""
    k = re.sub(r"[^a-z0-9]", "", (activity or DEFAULT_ACTIVITY).lower())
    return "strength" if k in STRENGTH else k


def is_ambient(activity: Optional[str]) -> bool:
    return activity_key(activity) in AMBIENT


@dataclass
class Session:
    id: str
    source: str                       # manual, healthkit, strong, oura
    name: str
    day: date
    activity_type: str
    start: Optional[datetime]         # aware
    duration_s: Optional[int]
    hard_sets: int = 0
    tonnage_kg: Optional[float] = None   # None: no set that counts
    row: dict = field(default_factory=dict)   # the UnifiedWorkout row

    @property
    def is_manual(self) -> bool:
        return self.source != "oura"

    @property
    def end(self) -> Optional[datetime]:
        if self.start is None or not self.duration_s:
            return None
        return self.start + timedelta(seconds=self.duration_s)

    @property
    def minutes(self) -> int:
        return int(round((self.duration_s or 0) / 60))

    @property
    def is_strength(self) -> bool:
        return activity_key(self.activity_type) == "strength"

    def sort_key(self):
        return (self.day, self.start or datetime.min.replace(tzinfo=timezone.utc))


# ─── Pure rules ────────────────────────────────────────────────────────────


def _aware(value: Any) -> Optional[datetime]:
    """A DB timestamp or an ISO string as an aware instant. A naive value is
    a legacy London one, as utils/workout_time reads it."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=safe_zone("Europe/London"))
    return value


def iso_utc(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def manual_local_day(start: Any, tz_name: Optional[str]) -> Optional[date]:
    """The day a manual session happened, where it happened. A 23:30 New
    York session is that New York date, whatever zone the viewer is in."""
    s = _aware(start)
    return s.astimezone(safe_zone(tz_name)).date() if s else None


def manual_session(r: dict) -> Optional[Session]:
    """A manual_workouts row (with its set aggregates) as a session, or None
    when it isn't one: not completed, or a walk."""
    if (r.get("status") or "completed") != "completed":
        return None
    activity = r.get("activity_type") or DEFAULT_ACTIVITY
    if is_ambient(activity):
        return None
    start = _aware(r.get("start_time"))
    day = manual_local_day(start, r.get("timezone"))
    if day is None:
        return None
    end = _aware(r.get("end_time"))
    dur = r.get("duration_seconds")
    if not dur and start and end:
        dur = int((end - start).total_seconds())
    hard = int(r.get("hard_sets") or 0)
    tonnage = float(r.get("tonnage_kg") or 0) if int(r.get("tonnage_sets") or 0) else None
    row = {
        "id": str(r["id"]),
        "source": r.get("source") or "manual",
        "date": day.isoformat(),
        "start_time": iso_utc(start),
        "end_time": iso_utc(end),
        "name": r.get("name") or "Workout",
        "duration_seconds": dur,
        "activity_type": activity,
        "calories": r.get("calories"),
        "distance": None,
        "exercise_count": int(r.get("exercise_count") or 0),
        "set_count": int(r.get("set_count") or 0),
        "total_volume": float(r.get("total_volume") or 0),
        "intensity": None,
        "average_heart_rate": r.get("average_heart_rate"),
        "max_heart_rate": r.get("max_heart_rate"),
        "status": "completed",
        "hard_sets": hard,
    }
    return Session(id=row["id"], source=row["source"], name=row["name"], day=day,
                   activity_type=activity, start=start, duration_s=dur, hard_sets=hard,
                   tonnage_kg=tonnage, row=row)


def oura_session(r: dict) -> Optional[Session]:
    """An oura_workouts row as a session, or None: a walk (or house or yard
    work), or under 10 minutes."""
    activity = r.get("activity")
    if is_ambient(activity):
        return None
    dur = r.get("duration")
    if dur is None or int(dur) < MIN_OURA_SECONDS:
        return None
    try:
        day = date.fromisoformat(str(r["day"])[:10])
    except (KeyError, ValueError):
        return None
    start = _aware(r.get("start_datetime"))
    name = r.get("label") or activity or "Workout"
    row = {
        "id": str(r["id"]),
        "source": "oura",
        "date": day.isoformat(),
        "start_time": r.get("start_datetime"),
        "end_time": r.get("end_datetime"),
        "name": name,
        "duration_seconds": int(dur),
        "activity_type": activity,
        "calories": r.get("calories"),
        "distance": r.get("distance"),
        "exercise_count": None,
        "set_count": None,
        "total_volume": None,
        "intensity": r.get("intensity"),
        "average_heart_rate": r.get("average_heart_rate"),
        "max_heart_rate": r.get("max_heart_rate"),
        "status": None,
        "hard_sets": 0,
    }
    return Session(id=row["id"], source="oura", name=name, day=day, activity_type=activity or "",
                   start=start, duration_s=int(dur), hard_sets=0, row=row)


def _overlap(a: Session, b: Session) -> bool:
    if a.start is None or b.start is None or a.end is None or b.end is None:
        return False
    return a.start < b.end and b.start < a.end


def _close_durations(a: Session, b: Session) -> bool:
    if not a.duration_s or not b.duration_s:
        return False
    diff = abs(a.duration_s - b.duration_s)
    return diff <= max(DEDUPE_MIN_SECONDS, DEDUPE_FRACTION * max(a.duration_s, b.duration_s))


def same_day_and_activity(manual: Session, oura: Session) -> bool:
    return (manual.day == oura.day
            and activity_key(manual.activity_type) == activity_key(oura.activity_type))


def same_session(manual: Session, oura: Session) -> bool:
    return (same_day_and_activity(manual, oura)
            and (_overlap(manual, oura) or _close_durations(manual, oura)))


def dedupe(sessions: Iterable[Session]) -> list[Session]:
    """Each manual session absorbs at most one Oura session that is the same
    session, the closest one first (overlapping, then nearest in length).
    Manual copies are kept; absorbed Oura copies are dropped."""
    sessions = list(sessions)
    manual = sorted((s for s in sessions if s.is_manual), key=Session.sort_key)
    oura = [s for s in sessions if not s.is_manual]
    absorbed: set[str] = set()
    for m in manual:
        if not m.duration_s:
            # No length to compare, which is the usual MCP-logged session
            # ("full body with Justas", no duration). With exactly one Oura
            # session of the same activity that day there is nothing else it
            # could be (trainer); with two or more, guessing could hide a real
            # second session, so both stay.
            same = [o for o in oura if o.id not in absorbed and same_day_and_activity(m, o)]
            if len(same) == 1:
                absorbed.add(same[0].id)
            continue
        candidates = [o for o in oura if o.id not in absorbed and same_session(m, o)]
        if not candidates:
            continue
        best = min(candidates, key=lambda o: (not _overlap(m, o),
                                              abs((m.duration_s or 0) - (o.duration_s or 0))))
        absorbed.add(best.id)
    return [s for s in sessions if s.is_manual or s.id not in absorbed]


def sessions_from_rows(
    manual_rows: Iterable[dict],
    oura_rows: Iterable[dict],
    peloton_rows: Iterable[dict] = (),
) -> list[Session]:
    """Build deduplicated sessions from manual/HealthKit, Oura, and Peloton rows.

    When Peloton rows are present, each Peloton workout absorbs its matched
    HealthKit and/or Oura copy first (via `peloton_matching.match_peloton_workouts`),
    then remaining manual/HealthKit and Oura rows go through the existing dedupe.
    """
    m_list = [dict(r) for r in manual_rows]
    o_list = [dict(r) for r in oura_rows]
    p_list = [dict(r) for r in peloton_rows]

    absorbed_hk: set[str] = set()
    absorbed_oura: set[str] = set()
    peloton_sessions: list[Session] = []

    if p_list:
        from .peloton_matching import build_unified_peloton_row, match_peloton_workouts
        hk_only = [r for r in m_list if (r.get("source") or "manual") == "healthkit"]
        matches = match_peloton_workouts(p_list, hk_only, o_list)
        for p in p_list:
            pid = str(p["peloton_workout_id"])
            m_hk = matches.get(pid, {}).get("healthkit")
            m_oura = matches.get(pid, {}).get("oura")
            if m_hk is not None:
                absorbed_hk.add(str(m_hk["id"]))
            if m_oura is not None:
                absorbed_oura.add(str(m_oura["id"]))
            act = p.get("activity_type") or p.get("fitness_discipline") or "cardio"
            if is_ambient(act) or activity_key(act) in NON_SESSION_PELOTON:
                continue
            dur = p.get("duration_seconds")
            if dur is not None and int(dur) < MIN_PELOTON_SECONDS:
                continue
            try:
                day = date.fromisoformat(str(p["day"])[:10])
            except (KeyError, ValueError):
                continue
            start = _aware(p.get("start_time"))
            row = build_unified_peloton_row(p, matched_hk=m_hk, matched_oura=m_oura)
            row["hard_sets"] = 0
            peloton_sessions.append(
                Session(
                    id=row["id"],
                    source="peloton",
                    name=row["name"],
                    day=day,
                    activity_type=act,
                    start=start,
                    duration_s=int(dur) if dur is not None else None,
                    hard_sets=0,
                    row=row,
                )
            )

    remaining_manual = [
        r for r in m_list
        if not ((r.get("source") or "manual") == "healthkit" and str(r.get("id")) in absorbed_hk)
    ]
    remaining_oura = [r for r in o_list if str(r.get("id")) not in absorbed_oura]

    out = [s for s in (manual_session(r) for r in remaining_manual) if s]
    out += [s for s in (oura_session(r) for r in remaining_oura) if s]
    deduped = dedupe(out)

    # If the user logged sets manually for a Peloton strength class (same day &
    # overlapping or matching duration), keep the manual strength session so it
    # isn't counted twice in weekly strength_sessions / last_strength.
    manual_strength = [s for s in deduped if s.source in ("manual", "strong") and s.is_strength]
    filtered_peloton: list[Session] = []
    for ps in peloton_sessions:
        if ps.is_strength and any(same_session(ms, ps) for ms in manual_strength):
            continue
        filtered_peloton.append(ps)
    return deduped + filtered_peloton


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def figures(sessions: list[Session], today: date) -> dict:
    """today / week / last_strength / recent from deduped sessions."""
    ordered = sorted(sessions, key=Session.sort_key, reverse=True)
    todays = [s for s in ordered if s.day == today]
    ws = week_start(today)
    this_week = [s for s in ordered if ws <= s.day <= ws + timedelta(days=6)]
    prior_from = ws - timedelta(weeks=AVG_WEEKS)
    prior = [s for s in ordered if prior_from <= s.day < ws]
    strength = next((s for s in ordered if s.is_strength), None)
    return {
        "today": {
            "date": today.isoformat(),
            "sessions": [{
                "id": s.id, "source": s.source, "name": s.name, "minutes": s.minutes,
                "hard_sets": s.hard_sets, "activity_type": s.activity_type,
                "start_time": s.row.get("start_time"),
            } for s in todays],
            "minutes": sum(s.minutes for s in todays),
            "hard_sets": sum(s.hard_sets for s in todays),
        },
        "week": {
            "sessions": len(this_week),
            "hard_sets": sum(s.hard_sets for s in this_week),
            # Empty weeks count: the mean is over all eight, not the weeks
            # that had something in them.
            "avg_sessions_8w": round(len(prior) / AVG_WEEKS, 1),
            "avg_hard_sets_8w": round(sum(s.hard_sets for s in prior) / AVG_WEEKS, 1),
            "week_start": ws.isoformat(),
        },
        "last_strength": None if strength is None else {
            "id": strength.id, "source": strength.source, "name": strength.name,
            "date": strength.day.isoformat(), "days_ago": (today - strength.day).days,
        },
        "recent": [s.row for s in ordered[:2]],
    }


def trend_weeks(sessions: list[Session], today: date,
                zone2_by_week: Optional[dict[str, int]] = None,
                zone2_goal: Optional[int] = None) -> list[dict]:
    """The 12 Monday weeks ending with this one, oldest first.

    `zone2_by_week` is services/zone2.weekly_minutes over the same window;
    None means zone 2 couldn't be read, and every week's zone 2 is null."""
    ws = week_start(today)
    starts = [ws - timedelta(weeks=TREND_WEEKS - 1 - i) for i in range(TREND_WEEKS)]
    out = []
    for start in starts:
        end = start + timedelta(days=6)
        strength = [s for s in sessions if s.is_strength and start <= s.day <= end]
        lifted = [s.tonnage_kg for s in strength if s.tonnage_kg is not None]
        if zone2_by_week is None:
            z2, met = None, None
        else:
            z2 = int(zone2_by_week.get(start.isoformat(), 0))
            met = zone2_goal is not None and z2 >= zone2_goal
        out.append({
            "week_start": start.isoformat(),
            "zone2_minutes": z2,
            "zone2_goal_met": met,
            "strength_sessions": len(strength),
            # Counted as week.hard_sets counts them, over the strength
            # sessions only.
            "hard_sets": sum(s.hard_sets for s in strength),
            "tonnage_kg": int(round(sum(lifted))) if lifted else None,
        })
    return out


# ─── Reading ───────────────────────────────────────────────────────────────

_HARD = ", ".join(f"'{t}'" for t in HARD_SET_TYPES)
_HAS_DATA = " OR ".join(f"ms.{c} IS NOT NULL" for c in SET_DATA_FIELDS)
# A hard set (as hard_sets counts it) with a weight and reps to multiply.
_TONNAGE_SET = (f"COALESCE(ms.set_type, 'working') IN ({_HARD}) "
                "AND NOT COALESCE(ms.is_warmup_exercise, FALSE) "
                "AND ms.weight_kg IS NOT NULL AND ms.reps IS NOT NULL")

# Every statement names the caller (S2), the sets join included: a set counts
# only when it is on the caller's workout and is itself the caller's.
MANUAL_SQL = f"""
    SELECT mw.id, COALESCE(mw.source, 'manual') AS source, mw.name, mw.status,
           mw.start_time, mw.end_time, COALESCE(mw.timezone, 'Europe/London') AS timezone,
           mw.duration_seconds, mw.activity_type, mw.calories,
           mw.average_heart_rate, mw.max_heart_rate,
           mw.source_app,
           COUNT(DISTINCT ms.exercise_name) AS exercise_count,
           COUNT(ms.id) FILTER (WHERE ms.set_type = 'working') AS set_count,
           COALESCE(SUM(CASE WHEN ms.set_type = 'working'
                THEN COALESCE(ms.weight_kg, 0) * COALESCE(ms.reps, 0) ELSE 0 END), 0) AS total_volume,
           COUNT(ms.id) FILTER (WHERE COALESCE(ms.set_type, 'working') IN ({_HARD})
                AND NOT COALESCE(ms.is_warmup_exercise, FALSE)
                AND ({_HAS_DATA})) AS hard_sets,
           COUNT(ms.id) FILTER (WHERE {_TONNAGE_SET}) AS tonnage_sets,
           COALESCE(SUM(ms.weight_kg * ms.reps) FILTER (WHERE {_TONNAGE_SET}), 0) AS tonnage_kg
    FROM manual_workouts mw
    LEFT JOIN manual_sets ms ON ms.workout_id = mw.id AND ms.user_id = mw.user_id
    WHERE mw.user_id = %s AND mw.status = 'completed' {{where}}
    GROUP BY mw.id
    {{tail}}
"""

# Lowercased so "houseWork" is excluded however Oura capitalizes it; the
# 10-minute floor and the same exclusion are applied again in Python.
OURA_SQL = """
    SELECT id, day, activity, label, start_datetime, end_datetime, duration,
           calories, distance, intensity, average_heart_rate, max_heart_rate
    FROM oura_workouts
    WHERE user_id = %s AND LOWER(COALESCE(activity, '')) NOT IN ('walking', 'housework', 'yardwork')
      AND COALESCE(duration, 0) >= 600 {where}
    {tail}
"""

PELOTON_SQL = """
    SELECT peloton_workout_id, day, start_time, end_time,
           COALESCE(timezone, 'Europe/London') AS timezone,
           duration_seconds, fitness_discipline, activity_type, title,
           instructor_name, workout_type, is_total_work_personal_record, is_outdoor,
           total_work_kj, avg_output_watts, max_output_watts,
           avg_cadence, max_cadence, avg_resistance, max_resistance,
           avg_speed_kmh, max_speed_kmh, distance_meters, calories,
           average_heart_rate, max_heart_rate,
           leaderboard_rank, total_leaderboard_users, strive_score
    FROM peloton_workouts
    WHERE user_id = %s
      AND LOWER(COALESCE(activity_type, '')) NOT IN ('walking', 'housework', 'yardwork', 'meditation', 'stretching')
      AND COALESCE(duration_seconds, 0) >= 600
      {where}
    {tail}
"""

_LOCAL_DAY = "(mw.start_time AT TIME ZONE COALESCE(mw.timezone, 'Europe/London'))::date"
_MANUAL_STRENGTH = ("(mw.activity_type IS NULL OR LOWER(REPLACE(mw.activity_type, '_', '')) IN ("
                    + ", ".join(f"'{k}'" for k in sorted(STRENGTH)) + "))")
_OURA_STRENGTH = ("LOWER(REPLACE(COALESCE(activity, ''), '_', '')) IN ("
                  + ", ".join(f"'{k}'" for k in sorted(STRENGTH)) + ")")
_PELOTON_STRENGTH = ("LOWER(REPLACE(COALESCE(activity_type, ''), '_', '')) IN ("
                     + ", ".join(f"'{k}'" for k in sorted(STRENGTH)) + ")")


def _manual(conn, user_id, where: str, params: tuple, tail: str = "") -> list:
    sql = MANUAL_SQL.format(where=where, tail=tail)
    return [dict(r) for r in conn.execute(sql, (user_id, *params)).fetchall()]


def _oura(conn, user_id, where: str, params: tuple, tail: str = "") -> list:
    sql = OURA_SQL.format(where=where, tail=tail)
    return [dict(r) for r in conn.execute(sql, (user_id, *params)).fetchall()]


def _peloton(conn, user_id, where: str, params: tuple, tail: str = "") -> list:
    sql = PELOTON_SQL.format(where=where, tail=tail)
    conn.execute("SAVEPOINT workout_home_peloton")
    try:
        rows = [dict(r) for r in conn.execute(sql, (user_id, *params)).fetchall()]
        conn.execute("RELEASE SAVEPOINT workout_home_peloton")
        return rows
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT workout_home_peloton")
            conn.execute("RELEASE SAVEPOINT workout_home_peloton")
        except Exception:
            pass
        return []


def _zone2_weeks(conn, user_id: int, start: date, today: date, tz_name: str):
    """(minutes by Monday, goal, band) over [start, today], or (None, goal,
    band) when the read fails. Inside a savepoint, so a failure here leaves
    the card's other figures standing: the card omits the zone 2 band rather
    than losing everything, and never draws zeros it didn't measure."""
    from . import zone2 as Z
    band, goal = Z.DEFAULT_ZONE2, Z.DEFAULT_GOAL
    conn.execute("SAVEPOINT workout_home_zone2")
    try:
        band, goal = Z.settings(conn, user_id)
        by_day = Z.minutes_by_day(conn, user_id, start, today, tz_name, band)
        by_week = Z.weekly_minutes(Z.daily(by_day, start, today))
        conn.execute("RELEASE SAVEPOINT workout_home_zone2")
    except Exception:
        logger.exception("workouts/home: zone 2 read failed for user %s", user_id)
        conn.execute("ROLLBACK TO SAVEPOINT workout_home_zone2")
        by_week = None
    return by_week, goal, {"min_bpm": band["min_bpm"], "max_bpm": band["max_bpm"]}


def daily_tonnage(conn, user_id: int, start: date, end: date) -> dict[str, int]:
    """Strength tonnage (kg) by local day over [start, end], counted as the
    dashboard's weekly tonnage counts it (strength sessions, hard sets with a
    weight and reps). Days without any are absent. HUD-560."""
    lo_ts = f"{(start - timedelta(days=1)).isoformat()} 00:00:00"
    hi_ts = f"{(end + timedelta(days=2)).isoformat()} 00:00:00"
    sessions = sessions_from_rows(
        _manual(
            conn,
            user_id,
            f"AND mw.start_time >= %s::timestamp AND mw.start_time < %s::timestamp AND {_LOCAL_DAY} BETWEEN %s AND %s",
            (lo_ts, hi_ts, start, end),
        ),
        [],
    )
    out: dict[str, float] = {}
    for s in sessions:
        if s.is_strength and s.tonnage_kg is not None and start <= s.day <= end:
            k = s.day.isoformat()
            out[k] = out.get(k, 0.0) + s.tonnage_kg
    return {k: int(round(v)) for k, v in out.items()}


def build_home(conn, user_id: int, today: date, tz_name: Optional[str] = None) -> dict:
    """`tz_name` is the person's current zone (utils.day.zone_now), which
    decides a zone 2 sample's day, as on /api/oura/zone2."""
    ws = week_start(today)
    # The trend's 12 weeks reach further back than the 8-week averages,
    # which filter their own range in `figures`.
    lo = ws - timedelta(weeks=max(AVG_WEEKS, TREND_WEEKS - 1))
    hi = ws + timedelta(days=6)
    # ±1d UTC buffer covers every IANA timezone offset (UTC-12..UTC+14) so
    # Postgres can range-scan idx_manual_workouts_user_start (user_id, start_time DESC)
    # instead of scanning the entire workout history for `_LOCAL_DAY` (HUD-536).
    lo_ts = f"{(lo - timedelta(days=1)).isoformat()} 00:00:00"
    hi_ts = f"{(hi + timedelta(days=2)).isoformat()} 00:00:00"
    older_hi_ts = f"{(lo + timedelta(days=1)).isoformat()} 00:00:00"
    sessions = sessions_from_rows(
        _manual(
            conn,
            user_id,
            f"AND mw.start_time >= %s::timestamp AND mw.start_time < %s::timestamp AND {_LOCAL_DAY} BETWEEN %s AND %s",
            (lo_ts, hi_ts, lo, hi),
        ),
        _oura(conn, user_id, "AND day >= %s AND day <= %s", (lo.isoformat(), hi.isoformat())),
        _peloton(conn, user_id, "AND day >= %s AND day <= %s", (lo.isoformat(), hi.isoformat())),
    )
    out = figures(sessions, today)
    has_any = bool(sessions)

    # Older history only when the window can't answer: fewer than two
    # sessions for the rows, or no strength session in nine weeks.
    if len(out["recent"]) < 2:
        older = sessions_from_rows(
            _manual(
                conn,
                user_id,
                f"AND mw.start_time < %s::timestamp AND {_LOCAL_DAY} < %s",
                (older_hi_ts, lo),
                "ORDER BY mw.start_time DESC LIMIT 10",
            ),
            _oura(conn, user_id, "AND day < %s", (lo.isoformat(),), "ORDER BY day DESC LIMIT 10"),
            _peloton(conn, user_id, "AND day < %s", (lo.isoformat(),), "ORDER BY day DESC LIMIT 10"),
        )
        has_any = has_any or bool(older)
        out["recent"] = figures(sessions + older, today)["recent"]
    if out["last_strength"] is None:
        older_strength = sessions_from_rows(
            _manual(
                conn,
                user_id,
                f"AND mw.start_time < %s::timestamp AND {_LOCAL_DAY} < %s AND {_MANUAL_STRENGTH}",
                (older_hi_ts, lo),
                "ORDER BY mw.start_time DESC LIMIT 5",
            ),
            _oura(conn, user_id, f"AND day < %s AND {_OURA_STRENGTH}", (lo.isoformat(),),
                  "ORDER BY day DESC LIMIT 5"),
            _peloton(conn, user_id, f"AND day < %s AND {_PELOTON_STRENGTH}", (lo.isoformat(),),
                     "ORDER BY day DESC LIMIT 5"),
        )
        has_any = has_any or bool(older_strength)
        out["last_strength"] = figures(older_strength, today)["last_strength"]

    from .workout_prune import prune_stale_workouts
    prune_stale_workouts(conn, user_id)
    active = conn.execute(
        "SELECT mw.id, mw.name, mw.start_time, "
        "COUNT(DISTINCT ms.exercise_name) AS exercise_count, "
        "COUNT(ms.id) AS set_count "
        "FROM manual_workouts mw "
        "LEFT JOIN manual_sets ms ON ms.workout_id = mw.id AND ms.user_id = mw.user_id "
        "WHERE mw.user_id = %s AND mw.status = 'in_progress' "
        "GROUP BY mw.id, mw.name, mw.start_time "
        "ORDER BY mw.start_time DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    oura = conn.execute(
        "SELECT 1 AS x FROM oauth_tokens WHERE service = 'oura' AND user_id = %s LIMIT 1",
        (user_id,),
    ).fetchone()
    peloton_tok = conn.execute(
        "SELECT 1 AS x FROM oauth_tokens WHERE service = 'peloton' AND user_id = %s LIMIT 1",
        (user_id,),
    ).fetchone()
    out["active"] = None if active is None else {
        "id": int(active["id"]), "name": active["name"],
        "start_time": iso_utc(_aware(active["start_time"])),
        "exercise_count": int(active["exercise_count"] or 0),
        "set_count": int(active["set_count"] or 0),
    }
    out["has_any"] = has_any
    out["oura_connected"] = oura is not None
    out["peloton_connected"] = peloton_tok is not None
    # Today's plans (HUD-355): planned workouts dated today in his zone. A
    # plan for a past day is shown nowhere here, and a future one only in the
    # workouts list.
    from .planned_workouts import planned_for_day
    out["planned_today"] = planned_for_day(conn, user_id, today)

    if tz_name is None:
        from ..utils.day import zone_now
        tz_name = str(zone_now(conn, user_id))
    trend_from = ws - timedelta(weeks=TREND_WEEKS - 1)
    by_week, goal, band = _zone2_weeks(conn, user_id, trend_from, today, tz_name)
    out["weeks"] = trend_weeks(sessions, today, by_week, goal)
    out["zone2_goal_minutes"] = goal
    out["zone2_range"] = band
    return out
