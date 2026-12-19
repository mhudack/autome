"""Workout API endpoints (Strong + Oura data + Manual logging)."""

import logging

from fastapi import APIRouter, HTTPException, Query, Depends, Request
from pydantic import BaseModel, Field
from typing import Optional, Literal, List
from datetime import date, datetime, timedelta, timezone as dt_timezone

from ..database import get_db, get_db_context
from ..auth.dependencies import require_auth, User
from ..services import healthkit_workouts as hk
from ..services import peloton_matching as pm
from ..services import zone2 as zone2_svc
from ..services import planned_workouts as planned_svc
from ..services import workout_hr as whr
from ..services import units
from ..utils.day import today_for, zone_now
from ..utils.workout_time import (
    DEFAULT_TZ,
    as_aware as _as_aware,
    iso_utc as _iso_utc,
    local_date_expr as _local_date,
    parse_instant as _parse_instant,
    resolve_tz as _resolve_tz,
    utc_iso_expr as _utc_iso,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/workouts", tags=["workouts"])

from ..services.workout_prune import prune_stale_workouts
from ..services.exercise_names import (
    ALIAS_GROUPS as _EXERCISE_ALIAS_GROUPS,
    ExerciseNameError,
    Names,
    resolve_one,
)

# Build lookup: any name -> canonical name
_EXERCISE_CANONICAL: dict[str, str] = {}
# Build reverse lookup: canonical name -> all aliases
_EXERCISE_ALIASES: dict[str, list[str]] = {}
for _group in _EXERCISE_ALIAS_GROUPS:
    _canonical = _group[0]
    _EXERCISE_ALIASES[_canonical] = list(_group)
    for _name in _group:
        _EXERCISE_CANONICAL[_name] = _canonical
        # Also handle case-insensitive
        _EXERCISE_CANONICAL[_name.lower()] = _canonical


def _get_aliases(exercise_name: str) -> list[str]:
    """Get all aliases for an exercise name (including itself)."""
    canonical = _EXERCISE_CANONICAL.get(exercise_name) or _EXERCISE_CANONICAL.get(exercise_name.lower())
    if canonical:
        return _EXERCISE_ALIASES[canonical]
    return [exercise_name]


def _name_error_detail(e: ExerciseNameError) -> str:
    """What the person sees for a name that can't be stored as typed."""
    if e.matches:
        return "Did you mean " + " or ".join(e.matches) + "?"
    if e.suggestion:
        return f"Did you mean {e.suggestion}?"
    return f"exercise_name {e.message}"


class WorkoutSummary(BaseModel):
    total_workouts: int
    strong_workouts: int
    oura_workouts: int
    total_sets: int
    unique_exercises: int
    first_workout: Optional[str]
    last_workout: Optional[str]
    total_volume: float
    avg_duration_minutes: float
    total_calories: float


class UnifiedWorkout(BaseModel):
    id: str  # String to handle both int and UUID
    source: Literal['strong', 'oura', 'manual', 'healthkit', 'peloton']
    # A planned workout's date is the day it is planned for (HUD-355).
    date: str
    # Null while status is 'planned': the workout has not started.
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    name: str
    duration_seconds: Optional[int]
    activity_type: Optional[str]  # For Oura: walking, cycling, etc.
    calories: Optional[float]
    distance: Optional[float]
    # Strong/Manual-specific
    exercise_count: Optional[int]
    set_count: Optional[int]
    total_volume: Optional[float]
    # Oura-specific
    intensity: Optional[str]
    average_heart_rate: Optional[float]
    max_heart_rate: Optional[int]
    # Manual-specific
    status: Optional[str] = None
    # /list only (HUD-227): minutes in the person's zone 2 inside the
    # session's window; None without heart-rate data for it.
    zone2_minutes: Optional[int] = None
    # Planned workouts only (HUD-355): exercise_count/set_count above count
    # every planned row; null on everything else.
    plan_date: Optional[str] = None
    # Peloton & cross-source match metadata (HUD-572).
    matched_sources: Optional[list[str]] = None
    matched_healthkit_id: Optional[int] = None
    matched_oura_id: Optional[str] = None
    peloton: Optional[dict] = None


class WorkoutSet(BaseModel):
    id: int
    workout_id: int
    exercise_name: str
    set_order: Optional[str]
    weight_kg: Optional[float]
    reps: Optional[int]
    rpe: Optional[float]
    distance_meters: Optional[float]
    duration_seconds: Optional[float]
    notes: Optional[str]


class StrongWorkoutDetail(BaseModel):
    workout: UnifiedWorkout
    sets: list[WorkoutSet]
    exercises: list[dict]


class OuraWorkoutDetail(BaseModel):
    workout: UnifiedWorkout


class ExerciseStats(BaseModel):
    exercise_name: str
    total_sets: int
    total_reps: int
    max_weight: Optional[float]
    total_volume: float
    first_performed: str
    last_performed: str
    workout_count: int


@router.get("/summary")
def get_workout_summary(user: User = Depends(require_auth)):
    """Get summary statistics for all workouts."""
    with get_db_context() as conn:
        # Count manual and imported sessions together. Exclude warmups and failure sets.
        strong_count = 0
        total_sets = 0
        unique_exercises = 0
        strong_dates = {'first': None, 'last': None}
        total_volume = 0
        strong_avg_duration = 0
        try:
            row = conn.execute("""
                SELECT COUNT(*) AS n,
                       MIN(start_time)::date::text AS first,
                       MAX(start_time)::date::text AS last,
                       AVG(duration_seconds) / 60.0 AS avg_minutes
                FROM manual_workouts
                WHERE user_id = ? AND status = 'completed'
            """, (user.user_id,)).fetchone()
            strong_count = row['n'] or 0
            strong_dates = {'first': row['first'], 'last': row['last']}
            strong_avg_duration = row['avg_minutes'] or 0

            row = conn.execute("""
                SELECT COUNT(*) AS sets,
                       COUNT(DISTINCT ms.exercise_name) AS exercises,
                       COALESCE(SUM(CASE WHEN ms.set_type = 'working'
                            THEN ms.weight_kg * ms.reps ELSE 0 END), 0) AS volume
                FROM manual_sets ms
                JOIN manual_workouts mw ON mw.id = ms.workout_id
                WHERE mw.user_id = ? AND mw.status = 'completed'
            """, (user.user_id,)).fetchone()
            total_sets = row['sets'] or 0
            unique_exercises = row['exercises'] or 0
            total_volume = row['volume'] or 0
        except Exception:
            pass

        # Oura stats (skip if table doesn't exist)
        oura_count = 0
        oura_dates = {'first': None, 'last': None}
        total_calories = 0
        oura_avg_duration = 0
        try:
            oura_count = conn.execute(
                "SELECT COUNT(*) FROM oura_workouts WHERE user_id = ?",
                (user.user_id,)
            ).scalar(0)

            oura_dates = conn.execute("""
                SELECT MIN(day) as first, MAX(day) as last FROM oura_workouts WHERE user_id = ?
            """, (user.user_id,)).fetchone()

            total_calories = conn.execute(
                "SELECT SUM(calories) FROM oura_workouts WHERE user_id = ?",
                (user.user_id,)
            ).scalar(0)

            oura_avg_duration = conn.execute(
                "SELECT AVG(duration) / 60.0 FROM oura_workouts WHERE user_id = ? AND duration IS NOT NULL",
                (user.user_id,)
            ).scalar(0)
        except Exception:
            pass

        # The strength figures above already cover the whole log, archive
        # included, so there is no second set to add — adding one is how the
        # merge would have doubled every number on this page. `source` still
        # says where each workout came from, for anyone who wants the split.
        strength_by_source = {}
        try:
            for r in conn.execute("""
                SELECT source, COUNT(*) AS n FROM manual_workouts
                WHERE user_id = ? AND status = 'completed'
                GROUP BY source
            """, (user.user_id,)).fetchall():
                strength_by_source[r['source']] = r['n']
        except Exception:
            pass

        peloton_count = 0
        peloton_dates = {'first': None, 'last': None}
        try:
            conn.execute("SAVEPOINT summary_peloton")
            peloton_count = conn.execute(
                "SELECT COUNT(*) FROM peloton_workouts WHERE user_id = %s",
                (user.user_id,),
            ).scalar(0)
            pr = conn.execute(
                "SELECT MIN(day) AS first, MAX(day) AS last FROM peloton_workouts WHERE user_id = %s",
                (user.user_id,),
            ).fetchone()
            if pr:
                peloton_dates = {'first': pr['first'], 'last': pr['last']}
            conn.execute("RELEASE SAVEPOINT summary_peloton")
        except Exception:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT summary_peloton")
                conn.execute("RELEASE SAVEPOINT summary_peloton")
            except Exception:
                pass

        first_workout = min(
            strong_dates['first'] or '9999',
            oura_dates['first'] or '9999',
            peloton_dates['first'] or '9999',
        )
        last_workout = max(
            strong_dates['last'] or '0000',
            oura_dates['last'] or '0000',
            peloton_dates['last'] or '0000',
        )

        total_count = strong_count + oura_count + (peloton_count if (strong_count == 0 and oura_count == 0) else 0)
        avg_duration = 0
        if (strong_count + oura_count) > 0:
            avg_duration = (
                (strong_avg_duration or 0) * strong_count
                + (oura_avg_duration or 0) * oura_count
            ) / (strong_count + oura_count)

        return {
            "total_workouts": total_count,
            # Kept for the response shape; both now come from the one log.
            "strong_workouts": strength_by_source.get('strong', 0),
            "manual_workouts": strength_by_source.get('manual', 0),
            "strength_workouts": strong_count,
            "oura_workouts": oura_count,
            "peloton_workouts": peloton_count,
            "total_sets": total_sets or 0,
            "unique_exercises": unique_exercises,
            "first_workout": first_workout if first_workout != '9999' else None,
            "last_workout": last_workout if last_workout != '0000' else None,
            "total_volume": total_volume or 0,
            "avg_duration_minutes": avg_duration,
            "total_calories": total_calories,
        }


@router.get("/list", response_model=list[UnifiedWorkout])
def get_workouts(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    source: Optional[Literal['strong', 'oura', 'manual', 'healthkit', 'peloton', 'all']] = 'all',
    activity_type: Optional[str] = None,
    q: Optional[str] = Query(None, max_length=120),
    since: Optional[datetime] = Query(
        None, description="Only manual/HealthKit workouts updated after this instant (HUD-408)."),
    user: User = Depends(require_auth),
):
    """Get unified list of workouts from all sources.

    `since` (ISO-8601 instant; no zone means UTC) narrows the manual and
    HealthKit rows to those whose `updated_at` is later, so the phone's push
    to Health sends what changed rather than the latest 500. Oura rows carry
    no update time and are left out when it is set.

    `q` searches what you would actually remember about a session: what it was
    called, what kind of thing it was, and — for a strength session — which
    lifts are in it. That last one is the reason this is a server-side filter
    and not a filter over the page you can already see: "the session where I
    squatted" is not answerable from a list of workout names, and it is the
    way you look for one.
    """
    if not isinstance(since, datetime):
        # Called directly (tests, other routers) the Query default is not None.
        since = None
    with get_db_context() as conn:
        results = []
        like = f"%{q.strip()}%" if q and q.strip() else None

        if source in ('oura', 'all') and since is None:
            # Oura logs many short "Walking" sessions per day; collapse them into
            # one synthetic per-day entry (id "walking:<day>") that links to the
            # day's aggregated view. Other activities stay per session. (#58)
            want_walking = activity_type is None or activity_type == 'walking'
            want_other = activity_type != 'walking'
            if want_other:
                try:
                    oura_query = """
                        SELECT id, 'oura' as source, day as date, start_datetime as start_time,
                            end_datetime as end_time,
                            COALESCE(label, activity) as name, duration as duration_seconds,
                            activity as activity_type, calories, distance,
                            NULL as exercise_count, NULL as set_count, NULL as total_volume,
                            intensity, average_heart_rate, max_heart_rate,
                            NULL as status
                        FROM oura_workouts WHERE user_id = ? AND activity != 'walking'
                    """
                    oura_params = [user.user_id]
                    if start_date:
                        oura_query += " AND day >= ?"
                        oura_params.append(start_date)
                    if end_date:
                        oura_query += " AND day <= ?"
                        oura_params.append(end_date)
                    if activity_type:
                        oura_query += " AND activity = ?"
                        oura_params.append(activity_type)
                    if like:
                        # An Oura session has no name of its own beyond its
                        # label, so the activity is most of what there is.
                        oura_query += " AND (COALESCE(label, activity) ILIKE ? OR activity ILIKE ?)"
                        oura_params.extend([like, like])
                    results.extend([dict(r) for r in conn.execute(oura_query, oura_params).fetchall()])
                except Exception:
                    pass
            if want_walking:
                try:
                    walk_query = """
                        SELECT 'walking:' || day as id, 'oura' as source, day as date,
                            MIN(start_datetime) as start_time,
                            CASE WHEN COUNT(*) > 1 THEN 'Walking (' || COUNT(*) || ')' ELSE 'Walking' END as name,
                            SUM(duration) as duration_seconds,
                            'walking' as activity_type,
                            SUM(calories) as calories, SUM(distance) as distance,
                            NULL as exercise_count, NULL as set_count, NULL as total_volume,
                            NULL as intensity,
                            ROUND(AVG(average_heart_rate)) as average_heart_rate,
                            MAX(max_heart_rate) as max_heart_rate,
                            NULL as status
                        FROM oura_workouts WHERE user_id = ? AND activity = 'walking'
                    """
                    walk_params = [user.user_id]
                    if start_date:
                        walk_query += " AND day >= ?"
                        walk_params.append(start_date)
                    if end_date:
                        walk_query += " AND day <= ?"
                        walk_params.append(end_date)
                    if like:
                        # Filtered before the GROUP BY: a day is only a
                        # walking day if its sessions are walks.
                        walk_query += " AND (COALESCE(label, activity) ILIKE ? OR activity ILIKE ?)"
                        walk_params.extend([like, like])
                    walk_query += " GROUP BY day"
                    results.extend([dict(r) for r in conn.execute(walk_query, walk_params).fetchall()])
                except Exception:
                    pass

        if source in ('manual', 'healthkit', 'all'):
            try:
                manual_query = f"""
                    SELECT
                        CAST(mw.id AS TEXT) as id,
                        COALESCE(mw.source, 'manual') as source,
                        {_local_date('mw.start_time')}::text as date,
                        {_utc_iso('mw.start_time')} as start_time,
                        {_utc_iso('mw.end_time')} as end_time,
                        COALESCE(mw.timezone, '{DEFAULT_TZ}') as timezone,
                        mw.name, mw.duration_seconds,
                        -- Not hardcoded any more. This table held only lifts
                        -- until HealthKit imports arrived; a Peloton ride
                        -- coming out labelled strength training lands in the
                        -- wrong charts and totals while looking ordinary in a
                        -- list. NULL keeps the old answer for the old rows,
                        -- all of which really were lifts.
                        COALESCE(mw.activity_type, 'strength_training') as activity_type,
                        mw.calories, NULL as distance,
                        COUNT(DISTINCT ms.exercise_name) as exercise_count,
                        COUNT(CASE WHEN ms.set_type = 'working' THEN 1 END) as set_count,
                        COALESCE(SUM(CASE WHEN ms.set_type = 'working' THEN COALESCE(ms.weight_kg, 0) * COALESCE(ms.reps, 0) ELSE 0 END), 0) as total_volume,
                        NULL as intensity,
                        mw.average_heart_rate, mw.max_heart_rate,
                        mw.status, mw.auto_closed, mw.source_app
                    FROM manual_workouts mw
                    LEFT JOIN manual_sets ms ON mw.id = ms.workout_id
                    WHERE mw.user_id = %s AND mw.status = 'completed'
                """
                manual_params = [user.user_id]
                # Appended together, or the placeholder and its value end up
                # in different orders and the filter silently matches a date.
                if source in ('manual', 'healthkit'):
                    manual_query += " AND COALESCE(mw.source, 'manual') = %s"
                    manual_params.append(source)
                if like:
                    # The EXISTS is the useful half: it finds the session by
                    # something that happened inside it. It reads manual_sets
                    # rather than the LEFT JOIN already in the query because
                    # filtering the join would drop the other exercises from
                    # the session's own counts — you would find the squat day
                    # and be told it contained one exercise.
                    manual_query += """ AND (mw.name ILIKE %s OR mw.activity_type ILIKE %s
                        OR EXISTS (SELECT 1 FROM manual_sets ms2
                                   WHERE ms2.workout_id = mw.id
                                     AND ms2.user_id = mw.user_id
                                     AND ms2.exercise_name ILIKE %s))"""
                    manual_params.extend([like, like, like])
                if since is not None:
                    manual_query += " AND mw.updated_at > %s"
                    manual_params.append(
                        since.astimezone(dt_timezone.utc).replace(tzinfo=None)
                        if since.tzinfo else since)
                if start_date:
                    manual_query += f" AND {_local_date('mw.start_time')} >= %s"
                    manual_params.append(start_date)
                if end_date:
                    manual_query += f" AND {_local_date('mw.start_time')} <= %s"
                    manual_params.append(end_date)
                manual_query += (" GROUP BY mw.id, mw.start_time, mw.end_time, mw.timezone,"
                                 " mw.name, mw.duration_seconds, mw.status, mw.calories, mw.auto_closed, mw.source_app")
                manual_results = conn.execute(manual_query, manual_params).fetchall()
                results.extend([dict(r) for r in manual_results])
            except Exception:
                # Logged, not silent. A bare `pass` here means a broken query
                # renders as "you have no workouts", which is the same shape of
                # failure that hid the HealthKit import for a day.
                logger.exception("workout list: manual branch failed")

        if source in ('manual', 'all') and activity_type in (None, 'strength_training'):
            # Planned workouts (HUD-355): not training done, so no times,
            # volume or calories; `date` is the planned day. Every planned
            # workout is returned, past-dated ones included, so a stale plan
            # can be found and deleted.
            try:
                planned_query = """
                    SELECT CAST(mw.id AS TEXT) AS id, 'manual' AS source,
                           mw.plan_date::text AS date, NULL AS start_time, NULL AS end_time,
                           mw.name, NULL AS duration_seconds,
                           'strength_training' AS activity_type, NULL AS calories,
                           NULL AS distance,
                           COUNT(DISTINCT ms.exercise_name) AS exercise_count,
                           COUNT(CASE WHEN ms.set_type = 'working' THEN 1 END) AS set_count, NULL AS total_volume,
                           NULL AS intensity, NULL AS average_heart_rate,
                           NULL AS max_heart_rate, mw.status, mw.plan_date::text AS plan_date
                    FROM manual_workouts mw
                    LEFT JOIN manual_sets ms ON ms.workout_id = mw.id AND ms.user_id = mw.user_id
                    WHERE mw.user_id = %s AND mw.status = 'planned' AND mw.plan_date IS NOT NULL
                """
                planned_params = [user.user_id]
                if like:
                    planned_query += """ AND (mw.name ILIKE %s
                        OR EXISTS (SELECT 1 FROM manual_sets ms2
                                   WHERE ms2.workout_id = mw.id AND ms2.user_id = mw.user_id
                                     AND ms2.exercise_name ILIKE %s))"""
                    planned_params.extend([like, like])
                if start_date:
                    planned_query += " AND mw.plan_date >= %s"
                    planned_params.append(start_date)
                if end_date:
                    planned_query += " AND mw.plan_date <= %s"
                    planned_params.append(end_date)
                planned_query += " GROUP BY mw.id, mw.plan_date, mw.name, mw.status"
                results.extend([dict(r) for r in conn.execute(planned_query, planned_params).fetchall()])
            except Exception:
                logger.exception("workout list: planned branch failed")

        # Peloton workouts (HUD-572): synced from Peloton API and matched to
        # imported Apple Health & Oura sessions so each ride renders once.
        # Omit `performance_graph_json` here (can be megabytes across hundreds of
        # rides); `_attach_zone2` loads it lazily only for uncovered page rows.
        if source in ('peloton', 'all') and since is None:
            peloton_rows: list[dict] = []
            try:
                conn.execute("SAVEPOINT workout_list_peloton")
                p_query = """
                    SELECT peloton_workout_id, day, start_time, end_time,
                           COALESCE(timezone, %s) AS timezone,
                           duration_seconds, fitness_discipline, activity_type, title,
                           instructor_name, workout_type,
                           is_total_work_personal_record, is_outdoor,
                           total_work_kj, avg_output_watts, max_output_watts,
                           avg_cadence, max_cadence, avg_resistance, max_resistance,
                           avg_speed_kmh, max_speed_kmh, distance_meters, calories,
                           average_heart_rate, max_heart_rate,
                           leaderboard_rank, total_leaderboard_users, strive_score
                    FROM peloton_workouts
                    WHERE user_id = %s
                """
                p_params: list = [DEFAULT_TZ, user.user_id]
                if start_date:
                    p_query += " AND day >= %s"
                    p_params.append(start_date)
                if end_date:
                    p_query += " AND day <= %s"
                    p_params.append(end_date)
                if activity_type:
                    p_query += " AND (activity_type = %s OR fitness_discipline = %s)"
                    p_params.extend([activity_type, activity_type])
                if like:
                    p_query += (" AND (title ILIKE %s OR COALESCE(instructor_name, '') ILIKE %s "
                                "OR fitness_discipline ILIKE %s OR activity_type ILIKE %s)")
                    p_params.extend([like, like, like, like])
                peloton_rows = [dict(r) for r in conn.execute(p_query, p_params).fetchall()]
                conn.execute("RELEASE SAVEPOINT workout_list_peloton")
            except Exception:
                try:
                    conn.execute("ROLLBACK TO SAVEPOINT workout_list_peloton")
                    conn.execute("RELEASE SAVEPOINT workout_list_peloton")
                except Exception:
                    pass
                peloton_rows = []

            if peloton_rows:
                # When `source == 'all'` AND neither `like` nor `activity_type`
                # filtered out partner rows, reuse `results` directly. Otherwise
                # (including search `q="Wilpers"` or `source='peloton'`), load
                # nearby unfiltered HealthKit & Oura rows over the Peloton date
                # span so matched biometrics, HR, and provenance stay intact.
                if source == 'all' and not like and not activity_type:
                    hk_candidates = [r for r in results if r.get("source") == "healthkit"]
                    oura_candidates = [
                        r for r in results
                        if r.get("source") == "oura" and not str(r.get("id", "")).startswith("walking:")
                    ]
                else:
                    days = [str(p["day"])[:10] for p in peloton_rows if p.get("day")]
                    lo_d = (date.fromisoformat(min(days)) - timedelta(days=1)).isoformat()
                    hi_d = (date.fromisoformat(max(days)) + timedelta(days=1)).isoformat()
                    hk_candidates = [
                        dict(r) for r in conn.execute(
                            f"""
                            SELECT CAST(id AS TEXT) AS id, 'healthkit' AS source,
                                   {_local_date('start_time')}::text AS date,
                                   {_utc_iso('start_time')} AS start_time,
                                   {_utc_iso('end_time')} AS end_time,
                                   COALESCE(timezone, '{DEFAULT_TZ}') AS timezone,
                                   name, duration_seconds, activity_type, calories,
                                   average_heart_rate, max_heart_rate, source_app
                            FROM manual_workouts
                            WHERE user_id = %s AND source = 'healthkit' AND status = 'completed'
                              AND {_local_date('start_time')} BETWEEN %s::date AND %s::date
                            """,
                            (user.user_id, lo_d, hi_d),
                        ).fetchall()
                    ]
                    oura_candidates = [
                        dict(r) for r in conn.execute(
                            """
                            SELECT id, 'oura' AS source, day AS date, start_datetime AS start_time,
                                   end_datetime AS end_time, duration AS duration_seconds,
                                   activity AS activity_type, calories, distance, intensity,
                                   average_heart_rate, max_heart_rate
                            FROM oura_workouts
                            WHERE user_id = %s AND activity != 'walking' AND day BETWEEN %s AND %s
                            """,
                            (user.user_id, lo_d, hi_d),
                        ).fetchall()
                    ]

                matches = pm.match_peloton_workouts(peloton_rows, hk_candidates, oura_candidates)
                absorbed_hk: set[str] = set()
                absorbed_oura: set[str] = set()
                unified_peloton: list[dict] = []

                for p in peloton_rows:
                    pid = str(p["peloton_workout_id"])
                    m_hk = matches.get(pid, {}).get("healthkit")
                    m_oura = matches.get(pid, {}).get("oura")
                    if m_hk is not None:
                        absorbed_hk.add(str(m_hk["id"]))
                    if m_oura is not None:
                        absorbed_oura.add(str(m_oura["id"]))
                    unified_peloton.append(
                        pm.build_unified_peloton_row(p, matched_hk=m_hk, matched_oura=m_oura)
                    )

                if source == 'all':
                    results = [
                        r for r in results
                        if not (
                            (r.get("source") == "healthkit" and str(r.get("id")) in absorbed_hk)
                            or (r.get("source") == "oura" and str(r.get("id")) in absorbed_oura)
                        )
                    ]
                results.extend(unified_peloton)

        results.sort(key=lambda x: (x['date'], x['start_time'] or ''), reverse=True)
        page = results[offset:offset + limit]
        _attach_zone2(conn, user.user_id, page)
        return page


def _session_end(row: dict):
    """A row's end: its own, else start + duration."""
    if row.get('end_time'):
        return row['end_time']
    start = zone2_svc._instant(row.get('start_time'))
    if start is None or not row.get('duration_seconds'):
        return None
    return start + timedelta(seconds=int(row['duration_seconds']))


def _attach_zone2(
    conn,
    user_id: int,
    page: list[dict],
    peloton_graph_by_id: Optional[dict[str, Optional[str]]] = None,
) -> None:
    """Set `zone2_minutes` on each row of a page, batched (HUD-227). A
    failure leaves every row at None rather than failing the list."""
    for row in page:
        row['zone2_minutes'] = None
    if not page:
        return
    try:
        windows: dict = {}
        peloton_hr: dict = {}
        walk_days = [r['date'] for r in page if str(r['id']).startswith('walking:')]
        walks: dict = {}
        if walk_days:
            marks = ", ".join(["%s"] * len(walk_days))
            for w in conn.execute(f"""
                SELECT day, start_datetime, end_datetime FROM oura_workouts
                WHERE user_id = %s AND activity = 'walking' AND day IN ({marks})
            """, (user_id, *walk_days)).fetchall():
                walks.setdefault(w['day'], []).append((w['start_datetime'], w['end_datetime'], None))
        for i, row in enumerate(page):
            if row.get('status') == 'planned':
                windows[i] = []          # not training yet: no window to measure
            elif str(row['id']).startswith('walking:'):
                windows[i] = walks.get(row['date'], [])
            elif row['source'] == 'peloton':
                hk_id = row.get('matched_healthkit_id')
                windows[i] = [(row.get('start_time'), _session_end(row), hk_id)]
                if peloton_graph_by_id and str(row['id']) in peloton_graph_by_id:
                    samples = pm.extract_peloton_hr_samples({
                        "start_time": row.get("start_time"),
                        "performance_graph_json": peloton_graph_by_id[str(row['id'])],
                    })
                    if samples:
                        peloton_hr[i] = samples
            else:
                manual_id = int(row['id']) if row['source'] != 'oura' and str(row['id']).isdigit() else None
                windows[i] = [(row.get('start_time'), _session_end(row), manual_id)]

        def _load_missing_peloton_hr(missing_keys: list) -> dict:
            need_rows = [
                (idx, str(page[idx]['id']))
                for idx in missing_keys
                if page[idx].get('source') == 'peloton'
            ]
            if not need_rows:
                return {}
            pids = sorted({pid for _, pid in need_rows})
            marks = ", ".join(["%s"] * len(pids))
            graphs: dict[str, Optional[str]] = {}
            for gr in conn.execute(
                f"""
                SELECT peloton_workout_id, performance_graph_json
                FROM peloton_workouts
                WHERE user_id = %s AND peloton_workout_id IN ({marks})
                  AND performance_graph_json IS NOT NULL
                """,
                (user_id, *pids),
            ).fetchall():
                graphs[str(gr['peloton_workout_id'])] = gr['performance_graph_json']
            loaded: dict = {}
            for idx, pid in need_rows:
                raw_graph = graphs.get(pid)
                if not raw_graph:
                    continue
                samples = pm.extract_peloton_hr_samples({
                    "start_time": page[idx].get("start_time"),
                    "performance_graph_json": raw_graph,
                })
                if samples:
                    loaded[idx] = samples
            return loaded

        band, _ = zone2_svc.settings(conn, user_id)
        minutes = zone2_svc.minutes_per_workout(
            conn,
            user_id,
            windows,
            band,
            peloton_hr=peloton_hr or None,
            peloton_hr_loader=_load_missing_peloton_hr if peloton_graph_by_id is None else None,
        )
        for i, row in enumerate(page):
            row['zone2_minutes'] = minutes.get(i)
    except Exception:
        logger.exception("workout list: zone 2 minutes failed")


@router.get("/count")
def get_workout_count(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    source: Optional[Literal['strong', 'oura', 'manual', 'healthkit', 'peloton', 'all']] = 'all',
    user: User = Depends(require_auth),
):
    """Get total count of workouts."""
    with get_db_context() as conn:
        total = 0

        if source in ('oura', 'all'):
            query = "SELECT COUNT(*) FROM oura_workouts WHERE user_id = ?"
            params = [user.user_id]
            if start_date:
                query += " AND day >= ?"
                params.append(start_date)
            if end_date:
                query += " AND day <= ?"
                params.append(end_date)
            total += conn.execute(query, params).scalar(0)

        if source in ('manual', 'healthkit', 'all'):
            # start_time is a timestamp here, not a date string like the other
            # two tables — compare on its date part.
            query = ("SELECT COUNT(*) FROM manual_workouts WHERE user_id = ? "
                     "AND COALESCE(status, '') <> 'planned'")
            params = [user.user_id]
            if start_date:
                query += " AND start_time::date >= ?::date"
                params.append(start_date)
            if end_date:
                query += " AND start_time::date <= ?::date"
                params.append(end_date)
            total += conn.execute(query, params).scalar(0)

        if source == 'peloton' or (source == 'all' and total == 0):
            try:
                conn.execute("SAVEPOINT count_peloton")
                query = "SELECT COUNT(*) FROM peloton_workouts WHERE user_id = %s"
                params = [user.user_id]
                if start_date:
                    query += " AND day >= %s"
                    params.append(start_date)
                if end_date:
                    query += " AND day <= %s"
                    params.append(end_date)
                total += conn.execute(query, params).scalar(0)
                conn.execute("RELEASE SAVEPOINT count_peloton")
            except Exception:
                try:
                    conn.execute("ROLLBACK TO SAVEPOINT count_peloton")
                    conn.execute("RELEASE SAVEPOINT count_peloton")
                except Exception:
                    pass

        return {"count": total}


def _exercise_notes(conn, workout_id: int) -> dict:
    """Per-exercise notes for a workout, keyed by exercise name.

    These have been writable from the logger since m031 and readable by
    nothing, so the "+ Add notes" field wrote into a place no view showed
    back. Same for manual_sets.notes, which the API returns on every set and
    no page rendered.
    """
    rows = conn.execute(
        "SELECT exercise_name, notes FROM manual_exercise_notes "
        "WHERE workout_id = %s AND notes <> ''",
        (workout_id,),
    ).fetchall()
    return {r["exercise_name"]: r["notes"] for r in rows}


@router.get("/detail/strong/{workout_id}")
def get_strong_workout_detail(workout_id: int, user: User = Depends(require_auth)):
    """Get detailed information about a Strong workout."""
    with get_db_context() as conn:
        # Kept so links made before the merge still resolve: the row lives in
        # manual_workouts now, with external_id holding its archive id.
        workout = conn.execute(
            "SELECT * FROM manual_workouts "
            "WHERE source = 'strong' AND external_id = ? AND user_id = ?",
            (workout_id, user.user_id)
        ).fetchone()

        if not workout:
            raise HTTPException(status_code=404, detail="Workout not found")

        sets = conn.execute(
            "SELECT * FROM manual_sets WHERE workout_id = ? ORDER BY set_order, id",
            (workout['id'],)).fetchall()

        exercises = {}
        for s in sets:
            # Rest Timer rows didn't survive the merge — they were never sets.
            if s['set_type'] == 'rest':
                continue
            ex_name = s['exercise_name']
            if ex_name not in exercises:
                exercises[ex_name] = {'name': ex_name, 'sets': [], 'total_volume': 0, 'max_weight': None}
            exercises[ex_name]['sets'].append(dict(s))
            if s['weight_kg'] and s['reps']:
                exercises[ex_name]['total_volume'] += s['weight_kg'] * s['reps']
            if s['weight_kg']:
                if exercises[ex_name]['max_weight'] is None or s['weight_kg'] > exercises[ex_name]['max_weight']:
                    exercises[ex_name]['max_weight'] = s['weight_kg']

        notes_by_exercise = _exercise_notes(conn, workout['id'])
        for ex_name, block in exercises.items():
            block['notes'] = notes_by_exercise.get(ex_name)

        working = [x for x in sets if x['set_type'] == 'working']
        unified = {
            "id": str(workout['id']), "source": "strong",
            "date": str(workout['start_time'])[:10],
            "start_time": str(workout['start_time']), "name": workout['name'] or 'Workout',
            "duration_seconds": workout['duration_seconds'], "activity_type": "strength_training",
            "calories": workout.get('calories'), "distance": None,
            "exercise_count": len(exercises),
            "set_count": len(working),
            "total_volume": sum((x['weight_kg'] or 0) * (x['reps'] or 0) for x in working),
            "intensity": None, "average_heart_rate": None, "max_heart_rate": None,
            # Pre-merge links land here, and a workout note is a workout note
            # whichever table it was first written into.
            "notes": workout.get('notes'),
        }

        return {"workout": unified, "sets": [dict(s) for s in sets], "exercises": list(exercises.values())}


@router.get("/detail/manual/{workout_id}")
def get_manual_workout_detail(workout_id: int, user: User = Depends(require_auth)):
    """Get detailed info about a manual workout in the same shape the
    /detail/{source} endpoints use for strong/oura. Powers the
    wikilink [[workout:manual:<id>]] detail page."""
    with get_db_context() as conn:
        workout = conn.execute(
            "SELECT * FROM manual_workouts WHERE id = %s AND user_id = %s",
            (workout_id, user.user_id),
        ).fetchone()
        if not workout:
            raise HTTPException(status_code=404, detail="Workout not found")

        sets = conn.execute(
            """
            SELECT id, exercise_name, set_order, set_type, weight_kg, reps,
                   rpe, distance_meters, duration_seconds, notes,
                   is_warmup_exercise, completed_at,
                   target_weight_kg, target_reps, target_rpe,
                   target_duration_seconds, target_distance_meters
            FROM manual_sets
            WHERE workout_id = %s AND user_id = %s
            ORDER BY is_warmup_exercise DESC NULLS LAST, set_order, id
            """,
            (workout_id, user.user_id),
        ).fetchall()

        exercises: dict[str, dict] = {}
        total_volume = 0.0
        for s in sets:
            ex_name = s["exercise_name"]
            if ex_name not in exercises:
                exercises[ex_name] = {
                    "name": ex_name, "sets": [], "total_volume": 0.0, "max_weight": None,
                }
            exercises[ex_name]["sets"].append(dict(s))
            if s["set_type"] == "working" and s["weight_kg"] and s["reps"]:
                vol = s["weight_kg"] * s["reps"]
                exercises[ex_name]["total_volume"] += vol
                total_volume += vol
            if s["weight_kg"]:
                cur = exercises[ex_name]["max_weight"]
                if cur is None or s["weight_kg"] > cur:
                    exercises[ex_name]["max_weight"] = s["weight_kg"]

        notes_by_exercise = _exercise_notes(conn, workout_id)
        for ex_name, block in exercises.items():
            block['notes'] = notes_by_exercise.get(ex_name)

        # Date and time-of-day are wall-clock questions: answer them where the
        # session happened, not where the server is.
        tz = _resolve_tz(workout.get("timezone"))
        start_time = _as_aware(workout["start_time"])
        local_start = start_time.astimezone(tz) if start_time else None
        date = local_start.date().isoformat() if local_start else None

        unified = {
            "id": str(workout["id"]),
            # Not hardcoded. This table holds imported cardio now, and saying
            # "manual" / "strength_training" for a Peloton ride is how the
            # unified list came to file one as a lift.
            "source": workout.get("source") or "manual",
            "date": str(workout["plan_date"]) if workout.get("status") == "planned" and workout.get("plan_date") else date,
            "start_time": None if workout.get("status") == "planned" else _iso_utc(start_time),
            "end_time": _iso_utc(workout.get("end_time")),
            "timezone": tz.key,
            "name": workout["name"] or "Workout",
            "duration_seconds": workout["duration_seconds"],
            "activity_type": workout.get("activity_type") or "strength_training",
            # Which app recorded it, for an imported one. Null otherwise.
            "source_app": workout.get("source_app"),
            "calories": workout.get("calories"), "distance": None,
            "exercise_count": len(exercises),
            "set_count": sum(1 for s in sets if s["set_type"] == "working"),
            "total_volume": total_volume,
            "intensity": None,
            "average_heart_rate": workout.get("average_heart_rate"),
            "max_heart_rate": workout.get("max_heart_rate"),
            "notes": workout.get("notes"),
            "status": workout.get("status"),
            "auto_closed": bool(workout.get("auto_closed")),
            "plan_date": str(workout["plan_date"]) if workout.get("plan_date") else None,
            "has_plan": workout.get("plan_json") is not None,
        }
        matched_peloton = (
            _find_matched_peloton(conn, user.user_id, unified, "healthkit")
            if unified["source"] == "healthkit"
            else None
        )
        return {
            "workout": unified,
            "sets": [dict(s) for s in sets],
            "exercises": list(exercises.values()),
            "matched_peloton": matched_peloton,
        }


@router.get("/detail/healthkit/{workout_id}")
def get_healthkit_workout_detail(workout_id: int, user: User = Depends(require_auth)):
    """Alias for HealthKit workouts (stored in manual_workouts) so `/workouts/healthkit/{id}` resolves."""
    return get_manual_workout_detail(workout_id, user=user)


@router.get("/detail/oura/{workout_id}")
def get_oura_workout_detail(workout_id: str, user: User = Depends(require_auth)):
    """Get detailed information about an Oura workout."""
    with get_db_context() as conn:
        workout = conn.execute(
            "SELECT * FROM oura_workouts WHERE id = ? AND user_id = ?", (workout_id, user.user_id)
        ).fetchone()

        if not workout:
            raise HTTPException(status_code=404, detail="Workout not found")

        unified = {
            "id": workout['id'], "source": "oura", "date": workout['day'],
            "start_time": workout['start_datetime'], "name": workout['label'] or workout['activity'],
            "duration_seconds": workout['duration'], "activity_type": workout['activity'],
            "calories": workout['calories'], "distance": workout['distance'],
            "exercise_count": None, "set_count": None, "total_volume": None,
            "intensity": workout['intensity'], "average_heart_rate": workout['average_heart_rate'],
            "max_heart_rate": workout['max_heart_rate'],
        }

        matched_peloton = _find_matched_peloton(conn, user.user_id, dict(workout), "oura")
        return {"workout": unified, "matched_peloton": matched_peloton}


def _find_matched_peloton(conn, user_id: int, other_row: dict, other_kind: str) -> Optional[dict]:
    """Find a matching Peloton workout for an Apple Health or Oura row (HUD-572)."""
    day_str = str(other_row.get("day") or other_row.get("date") or "")[:10]
    if not day_str:
        return None
    try:
        d = date.fromisoformat(day_str)
    except ValueError:
        return None
    lo_d = (d - timedelta(days=1)).isoformat()
    hi_d = (d + timedelta(days=1)).isoformat()
    conn.execute("SAVEPOINT match_peloton_lookup")
    try:
        p_rows = [
            dict(r) for r in conn.execute(
                """
                SELECT peloton_workout_id, day, start_time, end_time, timezone,
                       duration_seconds, fitness_discipline, activity_type, title,
                       instructor_name, workout_type,
                       is_total_work_personal_record, is_outdoor,
                       total_work_kj, avg_output_watts, max_output_watts,
                       avg_cadence, max_cadence, avg_resistance, max_resistance,
                       avg_speed_kmh, max_speed_kmh, distance_meters, calories,
                       average_heart_rate, max_heart_rate,
                       leaderboard_rank, total_leaderboard_users, strive_score
                FROM peloton_workouts
                WHERE user_id = %s AND day BETWEEN %s AND %s
                """,
                (user_id, lo_d, hi_d),
            ).fetchall()
        ]
        conn.execute("RELEASE SAVEPOINT match_peloton_lookup")
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT match_peloton_lookup")
            conn.execute("RELEASE SAVEPOINT match_peloton_lookup")
        except Exception:
            pass
        return None

    if not p_rows:
        return None
    best_p = None
    best_score = None
    for p in p_rows:
        sc = pm.match_score(p, other_row, other_kind=other_kind)
        if sc is not None and (best_score is None or sc < best_score):
            best_score = sc
            best_p = p
    return pm.peloton_summary_block(best_p) if best_p else None


@router.get("/detail/peloton/{peloton_workout_id}")
def get_peloton_workout_detail(peloton_workout_id: str, user: User = Depends(require_auth)):
    """Unified detail view for a Peloton workout merged with any matched
    Apple HealthKit workout (and Apple Watch HR) and/or Oura workout (HUD-572)."""
    import json as _json

    with get_db_context() as conn:
        row = conn.execute(
            "SELECT * FROM peloton_workouts WHERE peloton_workout_id = %s AND user_id = %s",
            (peloton_workout_id, user.user_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Peloton workout not found")
        p_row = dict(row)

        day_str = str(p_row["day"])[:10]
        d = date.fromisoformat(day_str)
        lo_d = (d - timedelta(days=1)).isoformat()
        hi_d = (d + timedelta(days=1)).isoformat()

        hk_candidates = [
            dict(r) for r in conn.execute(
                f"""
                SELECT id, 'healthkit' AS source,
                       {_local_date('start_time')}::text AS date,
                       {_utc_iso('start_time')} AS start_time,
                       {_utc_iso('end_time')} AS end_time,
                       COALESCE(timezone, '{DEFAULT_TZ}') AS timezone,
                       name, duration_seconds, activity_type, calories,
                       average_heart_rate, max_heart_rate, source_app
                FROM manual_workouts
                WHERE user_id = %s AND source = 'healthkit' AND status = 'completed'
                  AND {_local_date('start_time')} BETWEEN %s::date AND %s::date
                """,
                (user.user_id, lo_d, hi_d),
            ).fetchall()
        ]
        oura_candidates = [
            dict(r) for r in conn.execute(
                """
                SELECT id, day, activity, label, start_datetime, end_datetime, duration,
                       calories, distance, intensity, average_heart_rate, max_heart_rate
                FROM oura_workouts
                WHERE user_id = %s AND activity != 'walking' AND day BETWEEN %s AND %s
                """,
                (user.user_id, lo_d, hi_d),
            ).fetchall()
        ]

        matches = pm.match_peloton_workouts([p_row], hk_candidates, oura_candidates)
        m_hk = matches.get(str(p_row["peloton_workout_id"]), {}).get("healthkit")
        m_oura = matches.get(str(p_row["peloton_workout_id"]), {}).get("oura")

        unified = pm.build_unified_peloton_row(p_row, matched_hk=m_hk, matched_oura=m_oura)

        # Parse performance graph JSON
        perf_graph = None
        if p_row.get("performance_graph_json"):
            try:
                perf_graph = _json.loads(p_row["performance_graph_json"])
            except Exception:
                perf_graph = None

        # Compute Zone 2 + pick the best HR time-series for the unified chart
        p_start = zone2_svc._instant(p_row.get("start_time"))
        p_end = zone2_svc._instant(_session_end(unified))
        hk_id = unified.get("matched_healthkit_id")
        peloton_hr_samples = pm.extract_peloton_hr_samples(p_row)

        band, _ = zone2_svc.settings(conn, user.user_id)
        z2_map = zone2_svc.minutes_per_workout(
            conn,
            user.user_id,
            {0: [(p_row.get("start_time"), _session_end(unified), hk_id)]},
            band,
            peloton_hr={0: peloton_hr_samples} if peloton_hr_samples else None,
        )
        unified["zone2_minutes"] = z2_map.get(0)

        # Gather per-source HR series inside the workout window for integrated charting
        hr_series = None
        hk_sample_count = 0
        if p_start and p_end:
            oura_hr: list[tuple[datetime, int]] = []
            for hr in conn.execute(
                "SELECT timestamp, bpm FROM oura_heart_rate "
                "WHERE user_id = %s AND source = 'workout' AND day BETWEEN %s AND %s",
                (user.user_id, lo_d, hi_d),
            ).fetchall():
                ts = zone2_svc._instant(hr["timestamp"])
                if ts is not None and hr["bpm"] is not None and p_start <= ts <= p_end:
                    oura_hr.append((ts, int(hr["bpm"])))

            hk_hr: list[tuple[datetime, int]] = []
            if hk_id is not None:
                for hr in conn.execute(
                    "SELECT ts_utc, bpm FROM workout_hr_samples "
                    "WHERE user_id = %s AND workout_id = %s ORDER BY ts_utc",
                    (user.user_id, hk_id),
                ).fetchall():
                    ts = zone2_svc._instant(hr["ts_utc"])
                    if ts is not None and hr["bpm"] is not None and p_start <= ts <= p_end:
                        hk_hr.append((ts, int(hr["bpm"])))
                hk_sample_count = len(hk_hr)

            # Sensor accuracy hierarchy matching KPI tiles: Peloton HRM > Apple Watch > Oura.
            best_src = None
            best_pts: list[tuple[datetime, int]] = []
            for src_label, pts in (("peloton", peloton_hr_samples), ("apple_health", hk_hr), ("oura", oura_hr)):
                if len(pts) >= 2:
                    best_src = src_label
                    best_pts = pts
                    break

            if best_src and best_pts:
                best_pts.sort(key=lambda x: x[0])
                # Align workout Avg/Max HR with the plotted HR source when missing
                if unified.get("average_heart_rate") is None:
                    unified["average_heart_rate"] = round(sum(b for _, b in best_pts) / len(best_pts), 1)
                if unified.get("max_heart_rate") is None:
                    unified["max_heart_rate"] = max(b for _, b in best_pts)
                step = max(1, (len(best_pts) + 239) // 240)
                hr_series = {
                    "source": best_src,
                    "samples": [
                        {
                            "second": max(0, int(round((ts - p_start).total_seconds()))),
                            "bpm": bpm,
                        }
                        for ts, bpm in best_pts[::step]
                    ],
                }

        matched_hk_detail = None
        if m_hk is not None:
            matched_hk_detail = {
                "id": int(m_hk["id"]),
                "name": m_hk.get("name"),
                "source_app": m_hk.get("source_app") or "Apple Health",
                "start_time": m_hk.get("start_time"),
                "end_time": m_hk.get("end_time"),
                "duration_seconds": m_hk.get("duration_seconds"),
                "calories": m_hk.get("calories"),
                "average_heart_rate": m_hk.get("average_heart_rate"),
                "max_heart_rate": m_hk.get("max_heart_rate"),
                "hr_sample_count": hk_sample_count,
            }

        matched_oura_detail = None
        if m_oura is not None:
            matched_oura_detail = {
                "id": str(m_oura["id"]),
                "day": m_oura.get("day"),
                "activity": m_oura.get("activity"),
                "start_time": m_oura.get("start_datetime"),
                "end_time": m_oura.get("end_datetime"),
                "duration_seconds": m_oura.get("duration"),
                "calories": m_oura.get("calories"),
                "distance": m_oura.get("distance"),
                "intensity": m_oura.get("intensity"),
                "average_heart_rate": m_oura.get("average_heart_rate"),
                "max_heart_rate": m_oura.get("max_heart_rate"),
            }

        return {
            "workout": unified,
            "peloton": pm.peloton_summary_block(p_row),
            "performance_graph": perf_graph,
            "matched_sources": unified["matched_sources"],
            "matched_healthkit": matched_hk_detail,
            "matched_oura": matched_oura_detail,
            "heart_rate_series": hr_series,
            "zone2_range": {"min_bpm": band["min_bpm"], "max_bpm": band["max_bpm"]},
        }


@router.get("/oura-walking/{day}")
def get_oura_walking_day(day: str, user: User = Depends(require_auth)):
    """All Oura walking sessions for a day, plus totals — the aggregated view
    behind a consolidated "Walking" entry in the workout list (#58)."""
    with get_db_context() as conn:
        rows = conn.execute(
            """
            SELECT id, day, start_datetime, end_datetime, duration, calories,
                   distance, average_heart_rate, max_heart_rate, intensity
            FROM oura_workouts
            WHERE user_id = ? AND activity = 'walking' AND day = ?
            ORDER BY start_datetime
            """,
            (user.user_id, day),
        ).fetchall()
        if not rows:
            raise HTTPException(status_code=404, detail="No walking sessions for that day")
        sessions = [dict(r) for r in rows]
        return {
            "day": day,
            "totals": {
                "sessions": len(sessions),
                "duration_seconds": sum(s["duration"] or 0 for s in sessions),
                "calories": sum(s["calories"] or 0 for s in sessions),
                "distance": sum(s["distance"] or 0 for s in sessions),
            },
            "sessions": sessions,
        }


@router.get("/activity-types")
def get_activity_types(user: User = Depends(require_auth)):
    """Get list of all Oura activity types with counts."""
    with get_db_context() as conn:
        activities = conn.execute("""
            SELECT activity, COUNT(*) as count FROM oura_workouts
            WHERE user_id = ? GROUP BY activity ORDER BY count DESC
        """, (user.user_id,)).fetchall()

        return [{"activity": a['activity'], "count": a['count']} for a in activities]


@router.get("/exercises", response_model=list[ExerciseStats])
def get_exercises(search: Optional[str] = None, limit: int = Query(100, ge=1, le=500), user: User = Depends(require_auth)):
    """Get list of all exercises with stats (combined from Strong + manual logs, with alias merging)."""
    with get_db_context() as conn:
        # One log. Unioning strong_* and manual_* here would count the
        # archive twice now that it lives in manual_*, and warmups are
        # excluded so a light first set can't set a "max".
        query = """
            SELECT exercise_name, COUNT(*) as total_sets, SUM(COALESCE(reps, 0)) as total_reps,
                MAX(weight_kg) as max_weight, SUM(COALESCE(weight_kg, 0) * COALESCE(reps, 0)) as total_volume,
                MIN(date) as first_performed, MAX(date) as last_performed, COUNT(DISTINCT workout_id) as workout_count
            FROM (
                SELECT ms.exercise_name, ms.weight_kg, ms.reps,
                       mw.start_time::date::text as date, ms.workout_id
                FROM manual_sets ms
                JOIN manual_workouts mw ON mw.id = ms.workout_id
                WHERE ms.user_id = %s AND ms.set_type NOT IN ('rest', 'warmup')
                  AND COALESCE(mw.status, '') <> 'planned'
            ) combined
        """
        params: list = [user.user_id]
        if search:
            query += " WHERE exercise_name ILIKE %s"
            params.append(f"%{search}%")
        query += " GROUP BY exercise_name ORDER BY workout_count DESC LIMIT %s"
        params.append(limit)
        raw_exercises = conn.execute(query, params).fetchall()

        # Merge aliased exercises
        merged: dict[str, dict] = {}
        for e in raw_exercises:
            e = dict(e)
            canonical = _EXERCISE_CANONICAL.get(e['exercise_name']) or _EXERCISE_CANONICAL.get(e['exercise_name'].lower()) or e['exercise_name']
            if canonical in merged:
                m = merged[canonical]
                m['total_sets'] += e['total_sets']
                m['total_reps'] += e['total_reps']
                m['max_weight'] = max(m['max_weight'] or 0, e['max_weight'] or 0)
                m['total_volume'] += e['total_volume']
                m['first_performed'] = min(m['first_performed'], e['first_performed']) if m['first_performed'] and e['first_performed'] else m['first_performed'] or e['first_performed']
                m['last_performed'] = max(m['last_performed'], e['last_performed']) if m['last_performed'] and e['last_performed'] else m['last_performed'] or e['last_performed']
                m['workout_count'] += e['workout_count']
            else:
                e['exercise_name'] = canonical
                merged[canonical] = e

        result = sorted(merged.values(), key=lambda x: x['workout_count'], reverse=True)
        return result[:limit]


@router.get("/exercise/{exercise_name}/history")
def get_exercise_history(exercise_name: str, limit: int = Query(50, ge=1, le=200), user: User = Depends(require_auth)):
    """History for one exercise, across the whole log, following aliases."""
    aliases = _get_aliases(exercise_name)
    placeholders = ','.join(['%s'] * len(aliases))
    with get_db_context() as conn:
        workouts = conn.execute(f"""
            SELECT mw.id as workout_id, {_local_date('mw.start_time')}::text as date,
                mw.name as workout_name,
                ARRAY_AGG(ms.weight_kg ORDER BY ms.set_order, ms.id) as set_weights,
                ARRAY_AGG(ms.reps ORDER BY ms.set_order, ms.id) as set_reps,
                MAX(ms.weight_kg) as max_weight,
                SUM(COALESCE(ms.weight_kg, 0) * COALESCE(ms.reps, 0)) as volume,
                COUNT(*) as set_count
            FROM manual_sets ms JOIN manual_workouts mw ON ms.workout_id = mw.id
            WHERE ms.user_id = %s AND ms.exercise_name IN ({placeholders})
                AND ms.set_type NOT IN ('rest', 'warmup') AND ms.weight_kg IS NOT NULL
                AND COALESCE(mw.status, '') <> 'planned'
            GROUP BY mw.id, mw.start_time, mw.name
            ORDER BY date DESC LIMIT %s
        """, [user.user_id] + aliases + [limit]).fetchall()

        lifting = units.units_for(conn, user.user_id)["units.lifting"]

    canonical = _EXERCISE_CANONICAL.get(exercise_name) or exercise_name
    return {"exercise_name": canonical, "history": [_history_row(w, lifting) for w in workouts],
            "total_workouts": len(workouts)}


def _history_row(row, lifting: str) -> dict:
    """One workout of an exercise's history, its sets_summary ("80kg x 5,
    ...") in the person's lifting unit (HUD-425). The same fields as
    before; the per-set arrays it's built from are not returned."""
    out = dict(row)
    weights, reps = out.pop("set_weights", None) or [], out.pop("set_reps", None) or []
    out["sets_summary"] = units.sets_summary(list(zip(weights, reps)), lifting)
    return out


@router.get("/detail/{source}/{workout_id}/backlinks")
def get_workout_backlinks(
    source: str,
    workout_id: str,
    limit: int = Query(50, ge=1, le=200),
    user: User = Depends(require_auth),
):
    """Wiki blocks anywhere in the user's wiki that link to
    [[workout:<source>:<id>]]. Uses the trigram GIN index on
    wiki_blocks.content from m038."""
    import re as _re
    if source not in {"strong", "manual", "oura", "peloton", "healthkit"}:
        raise HTTPException(status_code=404, detail="Unknown workout source")
    # Match the canonical insert form exactly. Workout IDs from oura
    # are UUIDs containing dashes; strong/manual are integers.
    # Regex-escape to handle any source.
    pattern = r"\[\[workout:" + _re.escape(f"{source}:{workout_id}") + r"\]\]"
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT p.title AS page_title, b.id AS block_id, b.content
            FROM wiki_blocks b
            JOIN wiki_pages p ON p.id = b.page_id
            WHERE b.user_id = %s
              AND b.content ~* %s
            ORDER BY b.updated_at DESC, b.id DESC
            LIMIT %s
            """,
            (user.user_id, pattern, limit),
        )
        return {
            "source": source,
            "workout_id": workout_id,
            "backlinks": [
                {"page_title": r["page_title"], "block_id": r["block_id"], "content": r["content"]}
                for r in cursor.fetchall()
            ],
        }


@router.post("/refresh-exercise-cache")
def refresh_exercise_cache(user: User = Depends(require_auth)):
    """Rebuild the per-user exercise autocomplete cache. Normally
    runs on workout completion; this endpoint is the escape hatch for
    ad-hoc rebuilds (e.g. after a Strong CSV import)."""
    from ..services.exercise_cache import refresh_user_exercise_cache
    n = refresh_user_exercise_cache(user.user_id)
    return {"refreshed_exercises": n}


@router.get("/exercise/{exercise_name}/backlinks")
def get_exercise_backlinks(
    exercise_name: str,
    limit: int = Query(50, ge=1, le=200),
    user: User = Depends(require_auth),
):
    """Wiki blocks anywhere in the user's wiki that link to [[exercise:NAME]].
    Powered by the trigram GIN index on wiki_blocks.content (m038)."""
    import re
    canonical = _EXERCISE_CANONICAL.get(exercise_name) or _EXERCISE_CANONICAL.get(exercise_name.lower()) or exercise_name
    # Build a regex matching `[[exercise:NAME]]` case-insensitively,
    # escaping any regex metachars in the canonical name (e.g. parens
    # in "Bench Press (Barbell)").
    pattern = r'\[\[exercise:' + re.escape(canonical) + r'\]\]'
    with get_db_context() as conn:
        cursor = conn.execute(
            """
            SELECT p.title AS page_title, b.id AS block_id, b.content
            FROM wiki_blocks b
            JOIN wiki_pages p ON p.id = b.page_id
            WHERE b.user_id = %s
              AND b.content ~* %s
            ORDER BY b.updated_at DESC, b.id DESC
            LIMIT %s
            """,
            (user.user_id, pattern, limit),
        )
        return {
            "exercise_name": canonical,
            "backlinks": [
                {
                    "page_title": r["page_title"],
                    "block_id": r["block_id"],
                    "content": r["content"],
                }
                for r in cursor.fetchall()
            ],
        }


@router.get("/exercise/{exercise_name}/progress")
def get_exercise_progress(exercise_name: str, user: User = Depends(require_auth)):
    """Progress data for charting one exercise over the whole log."""
    aliases = _get_aliases(exercise_name)
    placeholders = ','.join(['%s'] * len(aliases))
    # One table, so one set of params. This read used to be a UNION over
    # manual_sets and strong_sets, each half taking its own email + aliases;
    # the merge collapsed the halves and left the second copy of the params
    # behind, so every call raised "not all arguments converted" and the
    # charts fell through to their empty state.
    with get_db_context() as conn:
        data = conn.execute(f"""
            SELECT mw.id as workout_id,
                {_local_date('mw.start_time')}::text as date,
                MAX(ms.weight_kg) as max_weight,
                SUM(COALESCE(ms.weight_kg, 0) * COALESCE(ms.reps, 0)) as volume,
                MAX(ms.reps) as max_reps
            FROM manual_sets ms JOIN manual_workouts mw ON ms.workout_id = mw.id
            WHERE ms.user_id = %s AND ms.exercise_name IN ({placeholders})
                AND ms.set_type NOT IN ('rest', 'warmup') AND ms.weight_kg IS NOT NULL
                AND COALESCE(mw.status, '') <> 'planned'
            GROUP BY mw.id, mw.start_time
            ORDER BY date ASC
        """, [user.user_id] + aliases).fetchall()

        # What was written about this lift, carried alongside the numbers. A
        # note explains the shape of the line — "first bench session in ~7
        # weeks, US gym, plate weights" is the reason for a dip that otherwise
        # reads as lost strength — and it was only findable by opening that
        # one workout.
        points = [dict(d) for d in data]
        ids = [p['workout_id'] for p in points]
        notes_by_workout: dict = {}
        if ids:
            id_ph = ','.join(['%s'] * len(ids))
            for r in conn.execute(f"""
                SELECT id, notes, 'workout' AS kind FROM manual_workouts
                WHERE id IN ({id_ph}) AND notes IS NOT NULL AND notes <> ''
                UNION ALL
                SELECT workout_id, notes, 'exercise' FROM manual_exercise_notes
                WHERE workout_id IN ({id_ph}) AND exercise_name IN ({placeholders})
                  AND notes <> ''
                UNION ALL
                SELECT workout_id, notes, 'set' FROM manual_sets
                WHERE workout_id IN ({id_ph}) AND exercise_name IN ({placeholders})
                  AND notes IS NOT NULL AND notes <> ''
            """, ids + ids + aliases + ids + aliases).fetchall():
                # The same set note is often repeated across every set of an
                # exercise ("Pause at the bottom for warmup sets" x3). One
                # note said three times is still one note.
                bucket = notes_by_workout.setdefault(r['id'], [])
                if not any(n['text'] == r['notes'] for n in bucket):
                    bucket.append({"kind": r['kind'], "text": r['notes']})

        for pt in points:
            pt['notes'] = notes_by_workout.get(pt['workout_id'], [])

        canonical = _EXERCISE_CANONICAL.get(exercise_name) or exercise_name
        return {"exercise_name": canonical, "data": points}


@router.get("/recent")
def get_recent_workouts(days: int = Query(30, ge=1, le=365), user: User = Depends(require_auth)):
    """Get workouts from the last N days."""
    with get_db_context() as conn:
        # Counted back from his today. On UTC the window starts a day late
        # east of London, so the oldest session in a 30-day view goes missing.
        cutoff = (today_for(conn, user.user_id) - timedelta(days=days)).isoformat()

        strong = conn.execute("""
            SELECT CAST(mw.id AS TEXT) as id, COALESCE(mw.source, 'manual') as source,
                mw.start_time::date::text as date, mw.start_time::text as start_time,
                mw.name, mw.duration_seconds, 'strength_training' as activity_type,
                COUNT(DISTINCT ms.exercise_name) as exercise_count,
                COUNT(*) FILTER (WHERE ms.set_type = 'working') as set_count,
                COALESCE(SUM(CASE WHEN ms.set_type = 'working'
                    THEN ms.weight_kg * ms.reps ELSE 0 END), 0) as total_volume
            FROM manual_workouts mw
            LEFT JOIN manual_sets ms ON ms.workout_id = mw.id
            WHERE mw.user_id = ? AND mw.status = 'completed'
              AND mw.start_time::date >= ?::date
            GROUP BY mw.id
        """, (user.user_id, cutoff)).fetchall()

        oura = conn.execute("""
            SELECT id, 'oura' as source, day as date, start_datetime as start_time,
                COALESCE(label, activity) as name, duration as duration_seconds,
                activity as activity_type, NULL as exercise_count, NULL as set_count, NULL as total_volume
            FROM oura_workouts WHERE user_id = ? AND day >= ?
        """, (user.user_id, cutoff)).fetchall()

        # Include deliberate training alongside auto-detected activities.
        manual = conn.execute("""
            SELECT CAST(mw.id AS TEXT) as id, 'manual' as source,
                mw.start_time::date::text as date, mw.start_time::text as start_time,
                mw.name, mw.duration_seconds, 'strength_training' as activity_type,
                COUNT(DISTINCT ms.exercise_name) as exercise_count,
                COUNT(ms.id) as set_count,
                COALESCE(SUM(ms.weight_kg * ms.reps), 0) as total_volume
            FROM manual_workouts mw
            LEFT JOIN manual_sets ms ON ms.workout_id = mw.id
            WHERE mw.user_id = ? AND mw.start_time::date >= ?::date
              AND COALESCE(mw.status, '') <> 'planned'
            GROUP BY mw.id, mw.start_time, mw.name, mw.duration_seconds
        """, (user.user_id, cutoff)).fetchall()

        results = [dict(r) for r in strong] + [dict(r) for r in oura] + [dict(r) for r in manual]
        results.sort(key=lambda x: (x['date'], x['start_time'] or ''), reverse=True)

        return {"workouts": results, "count": len(results), "days": days}


# Exclude incidental activities from training stats but retain them in activity views.
#
# A denylist rather than a list of real sports on purpose: when Oura adds a
# sport we've never logged, it should appear, not silently vanish.
AMBIENT_ACTIVITIES = ('walking', 'houseWork', 'yardwork')


@router.get("/stats/daily")
def get_daily_stats(days: int = Query(90, ge=1, le=365), user: User = Depends(require_auth)):
    """Get daily workout statistics across strength and Oura workouts."""
    with get_db_context() as conn:
        strong_data = conn.execute("""
            SELECT mw.start_time::date::text as day,
                COUNT(*) as workout_count,
                SUM(mw.duration_seconds) / 60.0 as total_minutes,
                COALESCE(SUM(s.volume), 0) as total_volume
            FROM manual_workouts mw
            LEFT JOIN (
                SELECT workout_id,
                       SUM(CASE WHEN set_type = 'working'
                           THEN weight_kg * reps ELSE 0 END) as volume
                FROM manual_sets
                GROUP BY workout_id
            ) s ON s.workout_id = mw.id
            WHERE mw.user_id = ? AND mw.status = 'completed'
              AND mw.start_time::date >= CURRENT_DATE - (CAST(? AS INT) * INTERVAL '1 day')
            GROUP BY mw.start_time::date
        """, (user.user_id, days)).fetchall()

        oura_data = conn.execute("""
            SELECT day::date::text as day,
                COUNT(*) as workout_count,
                SUM(duration) / 60.0 as total_minutes,
                SUM(calories) as total_calories
            FROM oura_workouts
            WHERE user_id = ? AND day::date >= CURRENT_DATE - (CAST(? AS INT) * INTERVAL '1 day')
              AND activity NOT IN ?
            GROUP BY day::date
        """, (user.user_id, days, AMBIENT_ACTIVITIES)).fetchall()

        days_dict = {}
        for row in strong_data:
            day = row['day']
            days_dict[day] = {
                'day': day,
                'strong_count': row['workout_count'],
                'oura_count': 0,
                'manual_count': 0,
                'total_count': row['workout_count'],
                'total_minutes': row['total_minutes'] or 0,
                'total_volume': row['total_volume'] or 0,
                'total_calories': 0,
            }

        for row in oura_data:
            day = row['day']
            if day in days_dict:
                days_dict[day]['oura_count'] = row['workout_count']
                days_dict[day]['total_count'] += row['workout_count']
                days_dict[day]['total_minutes'] += row['total_minutes'] or 0
                days_dict[day]['total_calories'] = row['total_calories'] or 0
            else:
                days_dict[day] = {
                    'day': day,
                    'strong_count': 0,
                    'oura_count': row['workout_count'],
                    'manual_count': 0,
                    'total_count': row['workout_count'],
                    'total_minutes': row['total_minutes'] or 0,
                    'total_volume': 0,
                    'total_calories': row['total_calories'] or 0,
                }

        return sorted(days_dict.values(), key=lambda x: x['day'], reverse=True)


def _iso_week_monday(iso_week: str, fallback: str) -> str:
    """ISO Monday (YYYY-MM-DD) for an 'IYYY-"W"IW' week label."""
    try:
        year_s, week_s = iso_week.split("-W")
        return date.fromisocalendar(int(year_s), int(week_s), 1).isoformat()
    except (ValueError, TypeError):
        return str(fallback)


@router.get("/stats/weekly")
def get_weekly_stats(weeks: int = Query(12, ge=1, le=520), user: User = Depends(require_auth)):
    """Get weekly workout statistics."""
    with get_db_context() as conn:
        # One strength log; aggregate working sets per workout first (same fix
        # as get_monthly_stats so equal-duration sessions aren't collapsed by
        # SUM(DISTINCT duration_seconds)).
        strong_data = conn.execute("""
            SELECT to_char(mw.start_time::date, 'IYYY-"W"IW') as week,
                MIN(mw.start_time::date)::text as week_start,
                COUNT(*) as workout_count,
                SUM(mw.duration_seconds) / 60.0 as total_minutes,
                COALESCE(SUM(s.volume), 0) as total_volume
            FROM manual_workouts mw
            LEFT JOIN (
                SELECT workout_id,
                       SUM(CASE WHEN set_type = 'working'
                           THEN weight_kg * reps ELSE 0 END) as volume
                FROM manual_sets
                GROUP BY workout_id
            ) s ON s.workout_id = mw.id
            WHERE mw.user_id = ? AND mw.status = 'completed'
              AND mw.start_time::date >= CURRENT_DATE - (CAST(? AS INT) * INTERVAL '1 week')
            GROUP BY to_char(mw.start_time::date, 'IYYY-"W"IW')
        """, (user.user_id, weeks)).fetchall()

        oura_data = conn.execute("""
            SELECT to_char((day)::date, 'IYYY-"W"IW') as week, MIN(day) as week_start,
                COUNT(*) as workout_count, SUM(duration) / 60.0 as total_minutes,
                SUM(calories) as total_calories
            FROM oura_workouts
            WHERE user_id = ? AND day::date >= CURRENT_DATE - (CAST(? AS INT) * INTERVAL '1 week')
              AND activity NOT IN ?
            GROUP BY to_char((day)::date, 'IYYY-"W"IW')
        """, (user.user_id, weeks, AMBIENT_ACTIVITIES)).fetchall()

        weeks_dict = {}
        for row in strong_data:
            week = row['week']
            weeks_dict[week] = {
                'week': week,
                'week_start': _iso_week_monday(week, row['week_start']),
                'strong_count': row['workout_count'],
                'oura_count': 0, 'total_count': row['workout_count'],
                'total_minutes': row['total_minutes'] or 0, 'total_volume': row['total_volume'] or 0, 'total_calories': 0,
            }

        for row in oura_data:
            week = row['week']
            if week in weeks_dict:
                weeks_dict[week]['oura_count'] = row['workout_count']
                weeks_dict[week]['total_count'] += row['workout_count']
                weeks_dict[week]['total_minutes'] += row['total_minutes'] or 0
                weeks_dict[week]['total_calories'] = row['total_calories'] or 0
            else:
                weeks_dict[week] = {
                    'week': week,
                    'week_start': _iso_week_monday(week, row['week_start']),
                    'strong_count': 0,
                    'oura_count': row['workout_count'], 'total_count': row['workout_count'],
                    'total_minutes': row['total_minutes'] or 0, 'total_volume': 0, 'total_calories': row['total_calories'] or 0,
                }

        # manual_count is now the same log as strong_count; kept at zero so
        # the response shape doesn't change under any older client.
        for w in weeks_dict.values():
            w.setdefault('manual_count', 0)

        return sorted(weeks_dict.values(), key=lambda x: x['week'], reverse=True)


@router.get("/stats/monthly")
def get_monthly_stats(months: int = Query(12, ge=1, le=240), user: User = Depends(require_auth)):
    """Get monthly workout statistics across all sources (Strong, Oura, manual)."""
    with get_db_context() as conn:
        def _empty(month: str) -> dict:
            return {
                'month': month,
                'strong_count': 0, 'oura_count': 0, 'manual_count': 0,
                'total_count': 0, 'total_minutes': 0, 'total_volume': 0,
                'total_sets': 0, 'total_calories': 0,
            }

        months_dict: dict[str, dict] = {}

        # The whole strength log, archive included.
        # Sets are aggregated per workout FIRST, then joined. Joining the two
        # tables directly multiplies each workout row by its set count, and
        # `SUM(duration_seconds)` over that is the duration counted once per
        # set. The previous fix for that was SUM(DISTINCT duration_seconds),
        # which fixes the multiplication by discarding real data: two sessions
        # that both ran 45 minutes collapse into one. December 2025 reported
        # 521 minutes against an actual 1041 — almost exactly half, because
        # most sessions land on the same round durations.
        strong_data = conn.execute("""
            SELECT to_char(mw.start_time::date, 'YYYY-MM') as month,
                COUNT(*) as workout_count,
                SUM(mw.duration_seconds) / 60.0 as total_minutes,
                COALESCE(SUM(s.volume), 0) as total_volume,
                COALESCE(SUM(s.working_sets), 0) as total_sets
            FROM manual_workouts mw
            LEFT JOIN (
                SELECT workout_id,
                       SUM(CASE WHEN set_type = 'working'
                           THEN weight_kg * reps ELSE 0 END) as volume,
                       COUNT(*) FILTER (WHERE set_type = 'working') as working_sets
                FROM manual_sets
                GROUP BY workout_id
            ) s ON s.workout_id = mw.id
            WHERE mw.user_id = ? AND mw.status = 'completed'
              AND mw.start_time::date >= CURRENT_DATE - (CAST(? AS INT) * INTERVAL '1 month')
            GROUP BY to_char(mw.start_time::date, 'YYYY-MM')
        """, (user.user_id, months)).fetchall()
        for row in strong_data:
            m = months_dict.setdefault(row['month'], _empty(row['month']))
            m['strong_count'] += row['workout_count']
            m['total_count'] += row['workout_count']
            m['total_minutes'] += row['total_minutes'] or 0
            m['total_volume'] += row['total_volume'] or 0
            m['total_sets'] += row['total_sets'] or 0


        # Oura
        oura_data = conn.execute("""
            SELECT strftime('%Y-%m', day) as month, COUNT(*) as workout_count,
                SUM(duration) / 60.0 as total_minutes, SUM(calories) as total_calories
            FROM oura_workouts
            WHERE user_id = ? AND day::date >= CURRENT_DATE - (CAST(? AS INT) * INTERVAL '1 month')
              AND activity NOT IN ?
            GROUP BY strftime('%Y-%m', day)
        """, (user.user_id, months, AMBIENT_ACTIVITIES)).fetchall()
        for row in oura_data:
            m = months_dict.setdefault(row['month'], _empty(row['month']))
            m['oura_count'] += row['workout_count']
            m['total_count'] += row['workout_count']
            m['total_minutes'] += row['total_minutes'] or 0
            m['total_calories'] += row['total_calories'] or 0

        return sorted(months_dict.values(), key=lambda x: x['month'], reverse=True)


@router.get("/muscle-heatmap")
def get_muscle_heatmap(user: User = Depends(require_auth)):
    """Rolling 7-day and 14-day musculature heatmap across strength and cardio sessions (HUD-535)."""
    from ..services import muscle_heatmap
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        return muscle_heatmap.build_muscle_heatmap(conn, user.user_id, today)


@router.get("/insights-brief")
def get_workouts_insights_brief(
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    """Return the persisted plain-English Fitness Brief (workouts, strength,
    muscles, cardio & recovery, body composition, nutrition) plus staleness,
    engine availability, and live multi-domain coverage (HUD-540)."""
    from ..services import fitness_insights_brief as FIB

    brief = FIB.get_stored_fitness_brief(conn, user.user_id)
    ctx = FIB.collect_fitness_brief_context(conn, user.user_id)
    has_ready = bool(brief and brief.get("status") == "ready" and (brief.get("summary_md") or "").strip())
    if has_ready:
        current_hash = FIB.get_cached_inputs_hash(conn, user.user_id, context=ctx)
        stale = bool(brief.get("inputs_hash") != current_hash)
    else:
        stale = False
    status = brief["status"] if brief else "none"
    return {
        "brief": brief if (brief and (brief.get("summary_md") or "").strip()) else None,
        "status": status,
        "error": brief.get("error") if brief else None,
        "stale": stale,
        "agy_available": FIB.is_agy_available(),
        "can_generate": FIB.can_generate_fitness_brief(),
        "coverage": ctx["coverage"],
    }


@router.post("/insights-brief/generate")
def generate_workouts_insights_brief(
    request: Request,
    sync: bool = Query(False, description="Wait for synthesis to finish before returning"),
    user: User = Depends(require_auth),
    conn=Depends(get_db),
):
    """Trigger generation or refresh of the multi-domain Fitness Brief (HUD-540)."""
    from ..middleware.rate_limit import hit_user
    from ..services import fitness_insights_brief as FIB
    from ..services.genome_brief import (
        BriefAlreadyGeneratingError,
        BriefError,
        BriefUnavailableError,
    )
    from .genome_brief import _check_csrf

    _check_csrf(request)

    allowed, retry_after = hit_user(user.user_id, "POST", "/api/workouts/insights-brief/generate")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many brief generation requests. Try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )

    ctx = FIB.collect_fitness_brief_context(conn, user.user_id)
    if not ctx["coverage"].get("has_any_data"):
        raise HTTPException(status_code=422, detail="no_data")

    try:
        if sync:
            brief = FIB.generate_and_store_fitness_brief(conn, user.user_id)
            return {
                "brief": brief,
                "status": brief.get("status", "ready"),
                "error": brief.get("error"),
                "stale": False,
                "agy_available": FIB.is_agy_available(),
                "can_generate": FIB.can_generate_fitness_brief(),
                "coverage": brief.get("coverage") or ctx["coverage"],
            }
        existing = FIB.get_stored_fitness_brief(conn, user.user_id)
        result = FIB.start_fitness_brief_generation(conn, user.user_id)
        return {
            "brief": existing if (existing and (existing.get("summary_md") or "").strip()) else None,
            "status": result["status"],
            "error": None,
            "stale": False,
            "agy_available": result["agy_available"],
            "can_generate": FIB.can_generate_fitness_brief(),
            "coverage": ctx["coverage"],
        }
    except BriefAlreadyGeneratingError:
        raise HTTPException(status_code=409, detail="Brief generation is already in progress")
    except BriefUnavailableError as exc:
        raise HTTPException(status_code=503, detail=exc.code)
    except BriefError as exc:
        raise HTTPException(status_code=502, detail=exc.code)


# =============================================================================
# MANUAL WORKOUT LOGGING (Strong-style)
# =============================================================================



# Mount logging, library, templates, HealthKit import, and estimation routes
# and re-export handlers/models imported directly by tests.
from .workouts_logging import (  # noqa: E402, F401
    router as _logging_router,
    ExerciseLibraryItem,
    WorkoutTemplateExercise,
    WorkoutTemplate,
    WorkoutTemplateCreate,
    ManualSetCreate,
    ManualSetUpdate,
    ManualSetResponse,
    ManualWorkoutCreate,
    ManualWorkoutUpdate,
    ManualWorkoutResponse,
    ExerciseCreate,
    ExerciseNotesBody,
    HealthKitWorkout,
    HealthKitWorkoutsBody,
    HeartRateSample,
    HeartRateSeriesBody,
    WorkoutEstimateBody,
    WorkoutSaveBody,
    get_exercise_library,
    get_exercise_categories,
    get_equipment_types,
    add_custom_exercise,
    get_workout_templates,
    create_workout_template,
    delete_workout_template,
    start_workout,
    get_active_workout,
    get_manual_workout,
    start_planned_workout,
    update_workout,
    finish_workout,
    delete_workout,
    add_set,
    update_set,
    delete_set,
    set_exercise_notes,
    toggle_exercise_warmup,
    get_previous_sets,
    _recalc_completed_calories,
    _get_workout_response,
    _naive_utc,
    import_healthkit_workouts,
    import_workout_heart_rate,
    get_workouts_home,
    get_fitness_brief,
    estimate_workout,
    save_workout,
)

from .workout_videos import router as _videos_router  # noqa: E402

router.include_router(_logging_router)
router.include_router(_videos_router)
