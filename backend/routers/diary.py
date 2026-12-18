"""Daily diary API router."""

from datetime import date, timedelta
from typing import Optional, List, Literal, Any
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel

from ..database import get_db_context
from ..auth.dependencies import require_auth, User
from ..utils.day import today_for
from ..utils.workout_time import iso_utc, local_date_expr, resolve_tz

router = APIRouter(prefix="/api/diary", tags=["diary"])

# Mood levels from best to worst (matching Daylio-style tracking)
MoodLevel = Literal['excellent', 'good', 'meh', 'bad', 'awful']
VALID_MOODS = {'excellent', 'good', 'meh', 'bad', 'awful'}


class DayWorkout(BaseModel):
    id: str
    source: str  # 'strong', 'manual', 'oura'
    name: Optional[str] = None
    activity: Optional[str] = None
    start_time: Optional[str] = None
    # IANA zone `start_time` should be read in. Manual workouts carry the zone
    # they were performed in; the imported sources have no zone of their own.
    timezone: Optional[str] = None
    duration_seconds: Optional[float] = None
    calories: Optional[float] = None
    distance_meters: Optional[float] = None
    average_heart_rate: Optional[float] = None
    total_volume_kg: Optional[float] = None


class DiaryEntry(BaseModel):
    entry_date: str
    content: str
    mood: Optional[MoodLevel] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    # Biometric snapshot for the day (all optional — populated when data exists).
    sleep_score: Optional[int] = None
    readiness_score: Optional[int] = None
    activity_score: Optional[int] = None
    resting_heart_rate: Optional[float] = None
    hrv: Optional[float] = None
    stress_high_minutes: Optional[float] = None
    weight_kg: Optional[float] = None
    workouts: List[DayWorkout] = []
    # HUD-320: the day's three gratitude lines; null when the journal is off
    # or nothing was written that day.
    gratitude: Optional[List[str]] = None


def _load_day_metrics(conn, user_id: str, target_date) -> dict[str, Any]:
    """Pull biometric + workout data for one day.

    Returns a dict ready to splat into DiaryEntry. Each field is None when
    no data is on file, so a caller can build a partial-data response
    without checking each source separately.
    """
    day_str = target_date.isoformat()

    sleep_row = conn.execute(
        "SELECT score FROM oura_daily_sleep WHERE user_id = %s AND day = %s",
        (user_id, day_str),
    ).fetchone()
    readiness_row = conn.execute(
        "SELECT score FROM oura_daily_readiness WHERE user_id = %s AND day = %s",
        (user_id, day_str),
    ).fetchone()
    activity_row = conn.execute(
        "SELECT score FROM oura_daily_activity WHERE user_id = %s AND day = %s",
        (user_id, day_str),
    ).fetchone()
    # Stress: oura returns `stress_high` in seconds; expose as minutes.
    stress_row = conn.execute(
        "SELECT stress_high FROM oura_daily_stress WHERE user_id = %s AND day = %s",
        (user_id, day_str),
    ).fetchone()

    # RHR + HRV: prefer the long_sleep session, else the longest session.
    session_row = conn.execute(
        """
        SELECT lowest_heart_rate, average_hrv
        FROM oura_sleep_sessions
        WHERE user_id = %s AND day = %s
        ORDER BY (CASE WHEN type = 'long_sleep' THEN 0 ELSE 1 END),
                 total_sleep_duration DESC NULLS LAST
        LIMIT 1
        """,
        (user_id, day_str),
    ).fetchone()

    weight_row = conn.execute(
        """
        SELECT weight FROM withings_measurements
        WHERE user_id = %s AND date = %s AND weight IS NOT NULL
          AND COALESCE(is_outlier, FALSE) = FALSE
        ORDER BY timestamp DESC LIMIT 1
        """,
        (user_id, day_str),
    ).fetchone()

    # Workouts — union across all four sources for this date.
    workouts: list[DayWorkout] = []

    strong = conn.execute(
        """
        SELECT id, name, start_time, duration_seconds, total_volume
        FROM strong_workouts
        WHERE user_id = %s AND date = %s
        ORDER BY start_time
        """,
        (user_id, day_str),
    ).fetchall()
    for r in strong:
        workouts.append(DayWorkout(
            id=str(r["id"]),
            source="strong",
            name=r["name"] or "Strength training",
            start_time=r["start_time"],
            duration_seconds=r["duration_seconds"],
            total_volume_kg=r["total_volume"],
        ))

    # "Which day was this workout on?" is a wall-clock question — ask it in
    # the zone the session was performed in, not the server's.
    manual = conn.execute(
        f"""
        SELECT id, name, start_time, timezone, duration_seconds, calories
        FROM manual_workouts
        WHERE user_id = %s AND {local_date_expr('start_time')} = %s
          AND COALESCE(status, '') <> 'planned'
        ORDER BY start_time
        """,
        (user_id, day_str),
    ).fetchall()
    for r in manual:
        # Manual sets carry the volume; sum it on the fly.
        vol = conn.execute(
            """
            SELECT COALESCE(SUM(CASE WHEN weight_kg IS NOT NULL AND reps IS NOT NULL
                                      THEN weight_kg * reps ELSE 0 END), 0) AS volume
            FROM manual_sets WHERE workout_id = %s AND set_type = 'working'
            """,
            (r["id"],),
        ).fetchone()
        workouts.append(DayWorkout(
            id=str(r["id"]),
            source="manual",
            name=r["name"],
            start_time=iso_utc(r["start_time"]),
            timezone=resolve_tz(r["timezone"]).key,
            duration_seconds=r["duration_seconds"],
            calories=r["calories"],
            total_volume_kg=vol["volume"] if vol and vol["volume"] else None,
        ))

    oura = conn.execute(
        """
        SELECT id, activity, start_datetime, duration, calories, distance, average_heart_rate
        FROM oura_workouts
        WHERE user_id = %s AND day = %s
        ORDER BY start_datetime
        """,
        (user_id, day_str),
    ).fetchall()
    for r in oura:
        workouts.append(DayWorkout(
            id=str(r["id"]),
            source="oura",
            activity=r["activity"],
            start_time=r["start_datetime"],
            duration_seconds=r["duration"],
            calories=r["calories"],
            distance_meters=r["distance"],
            average_heart_rate=r["average_heart_rate"],
        ))

    return {
        "sleep_score": sleep_row["score"] if sleep_row else None,
        "readiness_score": readiness_row["score"] if readiness_row else None,
        "activity_score": activity_row["score"] if activity_row else None,
        "resting_heart_rate": session_row["lowest_heart_rate"] if session_row else None,
        "hrv": session_row["average_hrv"] if session_row else None,
        "stress_high_minutes": (
            round(stress_row["stress_high"] / 60.0, 1)
            if stress_row and stress_row["stress_high"] is not None
            else None
        ),
        "weight_kg": (
            round(float(weight_row["weight"]), 2)
            if weight_row and weight_row["weight"] is not None
            else None
        ),
        "workouts": workouts,
    }


def _gratitude(conn, user_id, days) -> dict:
    """{date: three lines} for the given dates, empty while the person's
    gratitude journal is off (HUD-320)."""
    from ..services import gratitude as G
    days = list(days)
    if not days or not G.enabled(conn, user_id):
        return {}
    return {e["date"]: e["items"] for e in G.in_range(conn, user_id, min(days), max(days))}


class DiaryEntryCreate(BaseModel):
    content: str
    mood: Optional[MoodLevel] = None


class DiaryEntrySummary(BaseModel):
    """Summary for dashboard - just today's entry and recent count."""
    today_content: Optional[str] = None
    today_mood: Optional[MoodLevel] = None
    today_date: str
    entries_this_week: int
    streak: int


@router.get("/today", response_model=Optional[DiaryEntry])
def get_today_entry(user: User = Depends(require_auth)):
    """Get today's diary entry plus the day's biometric snapshot."""
    with get_db_context() as conn:
        # The diary page he is looking at is dated where he is standing. On the
        # server's UTC date, a morning in Tokyo still shows yesterday's entry.
        today = today_for(conn, user.user_id)

        cursor = conn.execute("""
            SELECT entry_date, content, mood, created_at, updated_at
            FROM daily_diary
            WHERE user_id = %s AND entry_date = %s
        """, (user.user_id, today))
        row = cursor.fetchone()

        if not row:
            return None

        metrics = _load_day_metrics(conn, user.user_id, today)
        metrics["gratitude"] = _gratitude(conn, user.user_id, [today]).get(today.isoformat())

        return DiaryEntry(
            entry_date=row['entry_date'].isoformat(),
            content=row['content'],
            mood=row['mood'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
            updated_at=row['updated_at'].isoformat() if row['updated_at'] else None,
            **metrics,
        )


@router.get("/summary", response_model=DiaryEntrySummary)
def get_diary_summary(user: User = Depends(require_auth)):
    """Get diary summary for dashboard."""
    with get_db_context() as conn:
        today = today_for(conn, user.user_id)
        week_start = today - timedelta(days=today.weekday())

        # Get today's entry
        cursor = conn.execute("""
            SELECT content, mood FROM daily_diary
            WHERE user_id = %s AND entry_date = %s
        """, (user.user_id, today))
        row = cursor.fetchone()
        today_content = row['content'] if row else None
        today_mood = row['mood'] if row else None

        # Count entries this week
        cursor = conn.execute("""
            SELECT COUNT(*) as cnt FROM daily_diary
            WHERE user_id = %s AND entry_date >= %s
        """, (user.user_id, week_start))
        entries_this_week = cursor.fetchone()['cnt']

        # Calculate streak (consecutive days with entries ending today or yesterday)
        cursor = conn.execute("""
            SELECT entry_date FROM daily_diary
            WHERE user_id = %s
            ORDER BY entry_date DESC
            LIMIT 60
        """, (user.user_id,))
        dates = [row['entry_date'] for row in cursor.fetchall()]

        streak = 0
        check_date = today
        # Allow streak to start from yesterday if no entry today yet
        if dates and dates[0] != today:
            check_date = today - timedelta(days=1)

        for d in dates:
            if d == check_date:
                streak += 1
                check_date -= timedelta(days=1)
            elif d < check_date:
                break

        return DiaryEntrySummary(
            today_content=today_content,
            today_mood=today_mood,
            today_date=today.isoformat(),
            entries_this_week=entries_this_week,
            streak=streak,
        )


@router.get("/range")
def get_entries_in_range(
    start_date: str,
    end_date: str,
    user: User = Depends(require_auth)
) -> List[DiaryEntry]:
    """Get diary entries within a date range, each with the day's biometrics."""
    with get_db_context() as conn:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)

        cursor = conn.execute("""
            SELECT entry_date, content, mood, created_at, updated_at
            FROM daily_diary
            WHERE user_id = %s AND entry_date BETWEEN %s AND %s
            ORDER BY entry_date DESC
        """, (user.user_id, start, end))

        out: List[DiaryEntry] = []
        rows = cursor.fetchall()
        gratitude = _gratitude(conn, user.user_id, [r['entry_date'] for r in rows])
        for row in rows:
            metrics = _load_day_metrics(conn, user.user_id, row['entry_date'])
            metrics["gratitude"] = gratitude.get(row['entry_date'].isoformat())
            out.append(DiaryEntry(
                entry_date=row['entry_date'].isoformat(),
                content=row['content'],
                mood=row['mood'],
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
                updated_at=row['updated_at'].isoformat() if row['updated_at'] else None,
                **metrics,
            ))
        return out


@router.get("/{entry_date}", response_model=Optional[DiaryEntry])
def get_entry(entry_date: str, user: User = Depends(require_auth)):
    """Get diary entry for a specific date plus the day's biometric snapshot."""
    with get_db_context() as conn:
        target_date = date.fromisoformat(entry_date)

        cursor = conn.execute("""
            SELECT entry_date, content, mood, created_at, updated_at
            FROM daily_diary
            WHERE user_id = %s AND entry_date = %s
        """, (user.user_id, target_date))
        row = cursor.fetchone()

        if not row:
            return None

        metrics = _load_day_metrics(conn, user.user_id, target_date)
        metrics["gratitude"] = _gratitude(conn, user.user_id, [target_date]).get(target_date.isoformat())

        return DiaryEntry(
            entry_date=row['entry_date'].isoformat(),
            content=row['content'],
            mood=row['mood'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
            updated_at=row['updated_at'].isoformat() if row['updated_at'] else None,
            **metrics,
        )


@router.put("/{entry_date}", response_model=DiaryEntry)
def save_entry(
    entry_date: str,
    entry: DiaryEntryCreate,
    user: User = Depends(require_auth)
):
    """Create or update diary entry for a specific date."""
    if entry.mood is not None and entry.mood not in VALID_MOODS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid mood. Must be one of: {', '.join(VALID_MOODS)}"
        )

    with get_db_context() as conn:
        target_date = date.fromisoformat(entry_date)

        # Don't allow future entries — measured against his date, not the
        # server's. On UTC this rejected the entry he was writing at 9am in
        # Tokyo, where "today" hadn't started yet as far as the server knew.
        if target_date > today_for(conn, user.user_id):
            raise HTTPException(status_code=400, detail="Cannot create entries for future dates")

        # Upsert the entry
        cursor = conn.execute("""
            INSERT INTO daily_diary (user_id, entry_date, content, mood)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (user_id, entry_date)
            DO UPDATE SET content = EXCLUDED.content, mood = EXCLUDED.mood, updated_at = CURRENT_TIMESTAMP
            RETURNING entry_date, content, mood, created_at, updated_at
        """, (user.user_id, target_date, entry.content.strip(), entry.mood))

        row = cursor.fetchone()
        conn.commit()

        return DiaryEntry(
            entry_date=row['entry_date'].isoformat(),
            content=row['content'],
            mood=row['mood'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
            updated_at=row['updated_at'].isoformat() if row['updated_at'] else None,
        )


@router.delete("/{entry_date}")
def delete_entry(entry_date: str, user: User = Depends(require_auth)):
    """Delete a diary entry."""
    with get_db_context() as conn:
        target_date = date.fromisoformat(entry_date)

        cursor = conn.execute("""
            DELETE FROM daily_diary
            WHERE user_id = %s AND entry_date = %s
            RETURNING id
        """, (user.user_id, target_date))

        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Entry not found")

        conn.commit()
        return {"status": "deleted"}
