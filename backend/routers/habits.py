"""Habits tracking API router."""

from datetime import date, timedelta
from typing import Optional, List
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel

from ..database import get_db_context
from ..auth.dependencies import require_auth, User
from ..utils.day import today_for
from ..services.habit_streaks import WINDOW_DAYS, weekly_streak

router = APIRouter(prefix="/api/habits", tags=["habits"])


# =============================================================================
# MODELS
# =============================================================================

class HabitCreate(BaseModel):
    name: str
    description: Optional[str] = None
    color: str = "#4F46E5"
    icon: str = "✓"
    frequency_type: str = "daily"  # daily, weekly, specific_days
    frequency_value: int = 1  # For weekly: times per week
    frequency_days: Optional[str] = None  # For specific_days: "0,1,2,3,4" (Mon-Fri)
    target_count: int = 1  # How many times to complete per day


class HabitUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    color: Optional[str] = None
    icon: Optional[str] = None
    frequency_type: Optional[str] = None
    frequency_value: Optional[int] = None
    frequency_days: Optional[str] = None
    target_count: Optional[int] = None
    position: Optional[int] = None


class HabitResponse(BaseModel):
    id: int
    name: str
    description: Optional[str]
    color: str
    icon: str
    frequency_type: str
    frequency_value: int
    frequency_days: Optional[str]
    target_count: int
    position: int
    created_at: str
    archived_at: Optional[str]
    # Computed fields
    current_streak: int = 0
    best_streak: int = 0
    completion_rate: float = 0.0
    completions_this_week: int = 0


class CompletionToggle(BaseModel):
    date: str  # ISO format: YYYY-MM-DD
    completed: bool
    count: int = 1


class HabitsSummary(BaseModel):
    total_habits: int
    active_habits: int
    completed_today: int
    total_completions_today: int
    current_streak_average: float
    habits_with_streaks: int


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

def calculate_streak_from_completions(completions: dict, frequency_type: str, frequency_value: int,
                                       frequency_days: Optional[str], target_count: int,
                                       today: Optional[date] = None) -> tuple[int, int]:
    """Calculate current and best streak for a habit from pre-fetched completions.

    Args:
        completions: Dict mapping date -> completed_count (already fetched)
        today: The day the streak is counted back from, in the user's own
            timezone. Callers pass `batch_fetch_habit_stats`'s value so the
            whole response agrees on one date. This function has no database
            connection of its own, so its fallback is the server's UTC date —
            which breaks a streak a day early anywhere east of UTC, where
            "today" has already begun and nothing is completed in it yet.
    """
    if not completions:
        return 0, 0

    today = today or date.today()
    current_streak = 0
    best_streak = 0
    streak = 0

    # For daily habits, check consecutive days
    if frequency_type == "daily":
        check_date = today
        while True:
            count = completions.get(check_date, 0)
            if count >= target_count:
                streak += 1
                check_date -= timedelta(days=1)
            else:
                # Allow today to be incomplete
                if check_date == today:
                    check_date -= timedelta(days=1)
                    continue
                break
        current_streak = streak

        # Calculate best streak over consecutive calendar days
        streak = 0
        prev_day: Optional[date] = None
        for d in sorted(completions.keys(), reverse=True):
            count = completions.get(d, 0)
            if count >= target_count:
                if prev_day is None or (prev_day - d).days == 1:
                    streak += 1
                else:
                    best_streak = max(best_streak, streak)
                    streak = 1
                prev_day = d
            else:
                best_streak = max(best_streak, streak)
                streak = 0
                prev_day = None
        best_streak = max(best_streak, streak, current_streak)

    # "N times a week" is a rolling 7 days, counted in days (HUD-481).
    elif frequency_type == "weekly":
        current_streak, best_streak = weekly_streak(completions, frequency_value, today)

    # For specific days, check if completed on those days
    elif frequency_type == "specific_days" and frequency_days:
        target_days = set(int(d) for d in frequency_days.split(",") if d)
        if target_days:
            check_date = today
            consecutive = 0
            earliest = min(completions.keys())
            while check_date >= earliest:
                if check_date.weekday() in target_days:
                    count = completions.get(check_date, 0)
                    if count >= target_count:
                        consecutive += 1
                        check_date -= timedelta(days=1)
                    else:
                        if check_date == today:
                            check_date -= timedelta(days=1)
                            continue
                        break
                else:
                    check_date -= timedelta(days=1)
            current_streak = consecutive

            # Best streak across full history of scheduled days
            run = 0
            d_iter = earliest
            while d_iter <= today:
                if d_iter.weekday() in target_days:
                    if completions.get(d_iter, 0) >= target_count:
                        run += 1
                        if run > best_streak:
                            best_streak = run
                    else:
                        run = 0
                d_iter += timedelta(days=1)
            best_streak = max(best_streak, current_streak)

    return current_streak, best_streak


def batch_fetch_habit_stats(conn, habit_ids: List[int], user_id: int) -> dict:
    """Fetch all habit stats in a single query to avoid N+1 problem.

    Returns dict mapping habit_id -> {completions, completion_rate, completions_this_week}
    """
    if not habit_ids:
        return {}

    # His today, not the server's. On a UTC "today" the 7-day window rolls
    # over at the wrong hour and a habit completed on a New York evening
    # counts toward the following day.
    today = today_for(conn, user_id)
    # "This week" is the 7 days ending today, not Monday to Sunday (HUD-481).
    week_start = today - timedelta(days=WINDOW_DAYS - 1)
    thirty_days_ago = today - timedelta(days=30)

    # Single query to get all completions for all habits (last 365 days for streak calc)
    year_ago = today - timedelta(days=365)
    placeholders = ','.join(['%s'] * len(habit_ids))

    cursor = conn.execute(f"""
        SELECT habit_id, completion_date, completed_count
        FROM habit_completions
        WHERE habit_id IN ({placeholders}) AND completion_date >= %s
        ORDER BY habit_id, completion_date DESC
    """, (*habit_ids, year_ago))

    # Build completions dict per habit
    completions_by_habit: dict = {hid: {} for hid in habit_ids}
    completions_last_30: dict = {hid: 0 for hid in habit_ids}
    completions_this_week: dict = {hid: 0 for hid in habit_ids}

    for row in cursor.fetchall():
        hid = row['habit_id']
        comp_date = row['completion_date']
        count = row['completed_count']

        completions_by_habit[hid][comp_date] = count

        if comp_date >= thirty_days_ago:
            completions_last_30[hid] += 1
        if comp_date >= week_start:
            completions_this_week[hid] += count

    return {
        'completions': completions_by_habit,
        'completion_rate': {hid: min(1.0, cnt / 30) for hid, cnt in completions_last_30.items()},
        'completions_this_week': completions_this_week,
        # Handed back so streak counting starts from the same date the windows
        # above were cut against, and doesn't re-derive it.
        'today': today,
    }


# =============================================================================
# ENDPOINTS
# =============================================================================

@router.get("/summary")
def get_habits_summary(user: User = Depends(require_auth)) -> HabitsSummary:
    """Get habits summary for dashboard - optimized single query."""
    with get_db_context() as conn:
        # "Completed today" has to mean his today. On UTC, an 8pm completion in
        # New York already counts as tomorrow and the card reads zero.
        today = today_for(conn, user.user_id)

        # Single query to get all summary stats at once
        cursor = conn.execute("""
            SELECT
                COUNT(*) as total,
                COUNT(*) FILTER (WHERE archived_at IS NULL) as active,
                (SELECT COUNT(DISTINCT hc.habit_id)
                 FROM habit_completions hc
                 JOIN habits h2 ON h2.id = hc.habit_id
                 WHERE h2.user_id = %s AND hc.completion_date = %s) as completed_today,
                (SELECT COALESCE(SUM(hc.completed_count), 0)
                 FROM habit_completions hc
                 JOIN habits h2 ON h2.id = hc.habit_id
                 WHERE h2.user_id = %s AND hc.completion_date = %s) as total_completions
            FROM habits WHERE user_id = %s
        """, (user.user_id, today, user.user_id, today, user.user_id))
        row = cursor.fetchone()
        total = row['total']
        active = row['active']
        completed_today = row['completed_today']
        total_completions = row['total_completions']

        # Get all active habits for streak calculation
        cursor = conn.execute("""
            SELECT id, frequency_type, frequency_value, frequency_days, target_count
            FROM habits WHERE user_id = %s AND archived_at IS NULL
        """, (user.user_id,))
        habits = cursor.fetchall()

        if not habits:
            return HabitsSummary(
                total_habits=total,
                active_habits=active,
                completed_today=completed_today,
                total_completions_today=total_completions,
                current_streak_average=0.0,
                habits_with_streaks=0
            )

        # Batch fetch all completions for streak calculation (1 query instead of N)
        habit_ids = [h['id'] for h in habits]
        stats = batch_fetch_habit_stats(conn, habit_ids, user.user_id)

        streaks = []
        for h in habits:
            hid = h['id']
            completions = stats['completions'].get(hid, {})
            current, _ = calculate_streak_from_completions(
                completions, h['frequency_type'], h['frequency_value'],
                h['frequency_days'], h['target_count'], stats['today']
            )
            streaks.append(current)

        avg_streak = sum(streaks) / len(streaks) if streaks else 0
        with_streaks = sum(1 for s in streaks if s > 0)

        return HabitsSummary(
            total_habits=total,
            active_habits=active,
            completed_today=completed_today,
            total_completions_today=total_completions,
            current_streak_average=round(avg_streak, 1),
            habits_with_streaks=with_streaks
        )


@router.get("/list")
def list_habits(
    include_archived: bool = False,
    user: User = Depends(require_auth)
) -> List[HabitResponse]:
    """List all habits for the user - optimized with batch stats fetch."""
    with get_db_context() as conn:
        query = """
            SELECT id, name, description, color, icon, frequency_type,
                   frequency_value, frequency_days, target_count, position,
                   created_at, archived_at
            FROM habits
            WHERE user_id = %s
        """
        params = [user.user_id]

        if not include_archived:
            query += " AND archived_at IS NULL"

        query += " ORDER BY position, created_at"

        cursor = conn.execute(query, params)
        rows = cursor.fetchall()

        if not rows:
            return []

        # Batch fetch all stats in 1 query instead of 3N queries
        habit_ids = [row['id'] for row in rows]
        stats = batch_fetch_habit_stats(conn, habit_ids, user.user_id)

        habits = []
        for row in rows:
            hid = row['id']
            completions = stats['completions'].get(hid, {})

            current_streak, best_streak = calculate_streak_from_completions(
                completions, row['frequency_type'], row['frequency_value'],
                row['frequency_days'], row['target_count'], stats['today']
            )

            habits.append(HabitResponse(
                id=hid,
                name=row['name'],
                description=row['description'],
                color=row['color'],
                icon=row['icon'],
                frequency_type=row['frequency_type'],
                frequency_value=row['frequency_value'],
                frequency_days=row['frequency_days'],
                target_count=row['target_count'],
                position=row['position'],
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
                archived_at=row['archived_at'].isoformat() if row['archived_at'] else None,
                current_streak=current_streak,
                best_streak=best_streak,
                completion_rate=stats['completion_rate'].get(hid, 0.0),
                completions_this_week=stats['completions_this_week'].get(hid, 0)
            ))

        return habits


@router.get("/{habit_id:int}")
def get_habit(
    habit_id: int,
    user: User = Depends(require_auth)
) -> HabitResponse:
    """Get a single habit with full-history best streak."""
    with get_db_context() as conn:
        cursor = conn.execute("""
            SELECT id, name, description, color, icon, frequency_type,
                   frequency_value, frequency_days, target_count, position,
                   created_at, archived_at
            FROM habits
            WHERE id = %s AND user_id = %s
        """, (habit_id, user.user_id))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Habit not found")

        today = today_for(conn, user.user_id)
        week_start = today - timedelta(days=WINDOW_DAYS - 1)
        thirty_days_ago = today - timedelta(days=30)

        comp_rows = conn.execute("""
            SELECT completion_date, completed_count
            FROM habit_completions
            WHERE habit_id = %s
            ORDER BY completion_date DESC
        """, (habit_id,)).fetchall()

        completions: dict = {}
        comp_30 = 0
        comp_week = 0
        for cr in comp_rows:
            d = cr['completion_date']
            cnt = cr['completed_count']
            completions[d] = cnt
            if d >= thirty_days_ago:
                comp_30 += 1
            if d >= week_start:
                comp_week += cnt

        current_streak, best_streak = calculate_streak_from_completions(
            completions, row['frequency_type'], row['frequency_value'],
            row['frequency_days'], row['target_count'], today
        )

        return HabitResponse(
            id=row['id'],
            name=row['name'],
            description=row['description'],
            color=row['color'],
            icon=row['icon'],
            frequency_type=row['frequency_type'],
            frequency_value=row['frequency_value'],
            frequency_days=row['frequency_days'],
            target_count=row['target_count'],
            position=row['position'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
            archived_at=row['archived_at'].isoformat() if row['archived_at'] else None,
            current_streak=current_streak,
            best_streak=best_streak,
            completion_rate=min(1.0, comp_30 / 30),
            completions_this_week=comp_week,
        )


@router.post("/")
def create_habit(habit: HabitCreate, user: User = Depends(require_auth)) -> HabitResponse:
    """Create a new habit."""
    with get_db_context() as conn:
        # Get max position
        cursor = conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM habits WHERE user_id = %s",
            (user.user_id,)
        )
        next_pos = cursor.fetchone()[0]

        cursor = conn.execute("""
            INSERT INTO habits (user_id, name, description, color, icon,
                               frequency_type, frequency_value, frequency_days,
                               target_count, position)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id, created_at
        """, (user.user_id, habit.name, habit.description, habit.color, habit.icon,
              habit.frequency_type, habit.frequency_value, habit.frequency_days,
              habit.target_count, next_pos))

        row = cursor.fetchone()
        conn.commit()

        return HabitResponse(
            id=row[0],
            name=habit.name,
            description=habit.description,
            color=habit.color,
            icon=habit.icon,
            frequency_type=habit.frequency_type,
            frequency_value=habit.frequency_value,
            frequency_days=habit.frequency_days,
            target_count=habit.target_count,
            position=next_pos,
            created_at=row[1].isoformat() if row[1] else None,
            archived_at=None,
            current_streak=0,
            best_streak=0,
            completion_rate=0.0,
            completions_this_week=0
        )


@router.put("/{habit_id:int}")
def update_habit(
    habit_id: int,
    habit: HabitUpdate,
    user: User = Depends(require_auth)
) -> HabitResponse:
    """Update a habit."""
    with get_db_context() as conn:
        # Verify ownership
        cursor = conn.execute(
            "SELECT id FROM habits WHERE id = %s AND user_id = %s",
            (habit_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Habit not found")

        # Build update query
        updates = []
        params = []
        for field, value in habit.model_dump(exclude_unset=True).items():
            if value is not None:
                updates.append(f"{field} = %s")
                params.append(value)

        if updates:
            params.append(habit_id)
            conn.execute(
                f"UPDATE habits SET {', '.join(updates)} WHERE id = %s",
                params
            )
            conn.commit()

        # Fetch updated habit
        cursor = conn.execute("""
            SELECT id, name, description, color, icon, frequency_type,
                   frequency_value, frequency_days, target_count, position,
                   created_at, archived_at
            FROM habits WHERE id = %s
        """, (habit_id,))
        row = cursor.fetchone()

        # Fetch stats for single habit
        stats = batch_fetch_habit_stats(conn, [row['id']], user.user_id)
        hid = row['id']
        completions = stats['completions'].get(hid, {})

        current_streak, best_streak = calculate_streak_from_completions(
            completions, row['frequency_type'], row['frequency_value'],
            row['frequency_days'], row['target_count'], stats['today']
        )

        return HabitResponse(
            id=hid,
            name=row['name'],
            description=row['description'],
            color=row['color'],
            icon=row['icon'],
            frequency_type=row['frequency_type'],
            frequency_value=row['frequency_value'],
            frequency_days=row['frequency_days'],
            target_count=row['target_count'],
            position=row['position'],
            created_at=row['created_at'].isoformat() if row['created_at'] else None,
            archived_at=row['archived_at'].isoformat() if row['archived_at'] else None,
            current_streak=current_streak,
            best_streak=best_streak,
            completion_rate=stats['completion_rate'].get(hid, 0.0),
            completions_this_week=stats['completions_this_week'].get(hid, 0)
        )


@router.delete("/{habit_id:int}")
def delete_habit(habit_id: int, user: User = Depends(require_auth)):
    """Delete a habit (or archive it)."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT id FROM habits WHERE id = %s AND user_id = %s",
            (habit_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Habit not found")

        # Soft delete by archiving
        conn.execute(
            "UPDATE habits SET archived_at = CURRENT_TIMESTAMP WHERE id = %s",
            (habit_id,)
        )
        conn.commit()

        return {"status": "archived"}


@router.post("/{habit_id:int}/toggle")
def toggle_completion(
    habit_id: int,
    toggle: CompletionToggle,
    user: User = Depends(require_auth)
):
    """Toggle habit completion for a specific date."""
    with get_db_context() as conn:
        # Verify ownership
        cursor = conn.execute(
            "SELECT id FROM habits WHERE id = %s AND user_id = %s",
            (habit_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Habit not found")

        completion_date = date.fromisoformat(toggle.date)

        if toggle.completed:
            # Insert or update completion
            conn.execute("""
                INSERT INTO habit_completions (habit_id, completion_date, completed_count)
                VALUES (%s, %s, %s)
                ON CONFLICT (habit_id, completion_date)
                DO UPDATE SET completed_count = %s
            """, (habit_id, completion_date, toggle.count, toggle.count))
        else:
            # Remove completion
            conn.execute(
                "DELETE FROM habit_completions WHERE habit_id = %s AND completion_date = %s",
                (habit_id, completion_date)
            )

        conn.commit()
        return {"status": "ok", "date": toggle.date, "completed": toggle.completed}


@router.get("/completions/range")
def get_all_completions(
    start_date: str,
    end_date: str,
    user: User = Depends(require_auth)
):
    """Get all completions for all habits within a date range."""
    with get_db_context() as conn:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)

        cursor = conn.execute("""
            SELECT hc.habit_id, hc.completion_date, hc.completed_count
            FROM habit_completions hc
            JOIN habits h ON h.id = hc.habit_id
            WHERE h.user_id = %s AND hc.completion_date BETWEEN %s AND %s
            ORDER BY hc.habit_id, hc.completion_date
        """, (user.user_id, start, end))

        # Return as a dict mapping habit_id -> {date -> count}
        result: dict = {}
        for row in cursor.fetchall():
            habit_id = row['habit_id']
            date_str = row['completion_date'].isoformat()
            count = row['completed_count']
            if habit_id not in result:
                result[habit_id] = {}
            result[habit_id][date_str] = count

        return result


@router.get("/{habit_id:int}/completions")
def get_completions(
    habit_id: int,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    all: bool = False,
    user: User = Depends(require_auth)
):
    """Get completions for a habit within a date range (or full history when all=true)."""
    with get_db_context() as conn:
        # Verify ownership
        cursor = conn.execute(
            "SELECT id FROM habits WHERE id = %s AND user_id = %s",
            (habit_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Habit not found")

        # Default to last 90 days, ending on his today rather than UTC's — a
        # completion logged this evening in Asia falls outside a UTC window.
        end = date.fromisoformat(end_date) if end_date else today_for(conn, user.user_id)
        if all and not start_date:
            cursor = conn.execute("""
                SELECT completion_date, completed_count, notes
                FROM habit_completions
                WHERE habit_id = %s AND completion_date <= %s
                ORDER BY completion_date
            """, (habit_id, end))
        else:
            start = date.fromisoformat(start_date) if start_date else end - timedelta(days=90)
            cursor = conn.execute("""
                SELECT completion_date, completed_count, notes
                FROM habit_completions
                WHERE habit_id = %s AND completion_date BETWEEN %s AND %s
                ORDER BY completion_date
            """, (habit_id, start, end))

        return [
            {
                "date": row['completion_date'].isoformat(),
                "count": row['completed_count'],
                "notes": row['notes']
            }
            for row in cursor.fetchall()
        ]


@router.post("/reorder")
def reorder_habits(
    habit_ids: List[int],
    user: User = Depends(require_auth)
):
    """Reorder habits by providing the new order of habit IDs."""
    with get_db_context() as conn:
        for position, habit_id in enumerate(habit_ids):
            conn.execute("""
                UPDATE habits SET position = %s
                WHERE id = %s AND user_id = %s
            """, (position, habit_id, user.user_id))
        conn.commit()
        return {"status": "ok"}
