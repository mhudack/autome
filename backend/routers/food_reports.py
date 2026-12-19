"""Food summaries, caffeine/alcohol reports, balance, export, and goals.

Mounted on backend.routers.food.router (prefix /api/food).
"""

import logging
from datetime import date, datetime, time, timedelta
from typing import Literal, Optional
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel

from ..services.renpho import SCALE_READINGS
from ..auth.dependencies import require_auth, User


def get_db_context():
    # Delegate through parent router module so tests patching
    # backend.routers.food.* automatically apply here too.
    from . import food as _parent
    return _parent.get_db_context()


def today_for(conn, user_id):
    from . import food as _parent
    return _parent.today_for(conn, user_id)


def today_iso(conn, user_id):
    from . import food as _parent
    return _parent.today_iso(conn, user_id)


def zone_now(conn, user_id):
    from . import food as _parent
    return _parent.zone_now(conn, user_id)


def _call_now_in(zone):
    from . import food as _parent
    return _parent._now_in(zone)
from ..services import nutrition_imported as NI
from ..services import planned_burn
from ..services.protein_goal import (
    MAX_PROTEIN_G_PER_KG,
    cap_protein_goal,
    latest_weight_sql,
    protein_cap_g,
    weight_from_row,
)
from .food_models import (
    DEFAULT_WEEKLY_ALCOHOL_GOAL,
    DailyNutrition,
    CaffeineEntry,
    CaffeineReport,
    AlcoholEntry,
    AlcoholDay,
    AlcoholReport,
    _logged_at,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/summary")
def get_daily_summary(
    log_date: str = Query(None, description="Date in YYYY-MM-DD format (defaults to today)"),
    user: User = Depends(require_auth)
) -> DailyNutrition:
    """Get daily nutrition summary."""
    with get_db_context() as conn:
        # See /log: the default day has to be his day, or the summary and the
        # goal it is read against belong to different dates.
        if not log_date:
            log_date = today_iso(conn, user.user_id)

        # Single scan of food_log grouped by (meal, granularity) computes both
        # day totals and per-meal breakdown (excluding imported day totals from
        # meals), halving food_log round-trips on GET /api/food/summary (HUD-536).
        cursor = conn.execute("""
            SELECT meal,
                   granularity,
                   COALESCE(SUM(calories * servings), 0) as total_calories,
                   COALESCE(SUM(protein * servings), 0) as total_protein,
                   COALESCE(SUM(carbs * servings), 0) as total_carbs,
                   COALESCE(SUM(fat * servings), 0) as total_fat,
                   COALESCE(SUM(fiber * servings), 0) as total_fiber,
                   COALESCE(SUM(sugar * servings), 0) as total_sugar,
                   COALESCE(SUM(sodium * servings), 0) as total_sodium,
                   COALESCE(SUM(caffeine * servings), 0) as total_caffeine,
                   COALESCE(SUM(alcohol_drinks * servings), 0) as total_alcohol_drinks,
                   COUNT(*) AS n_rows,
                   COUNT(*) FILTER (WHERE caffeine IS NOT NULL OR source = 'fulldna') AS caffeine_rows,
                   COUNT(*) FILTER (WHERE alcohol_drinks IS NOT NULL OR source = 'fulldna') AS alcohol_rows,
                   ARRAY_AGG(DISTINCT source) AS sources
            FROM food_log
            WHERE user_id = %s AND log_date = %s
            GROUP BY meal, granularity
        """, (user.user_id, log_date))

        groups = cursor.fetchall()
        tot_cal = tot_pro = tot_carb = tot_fat = 0.0
        tot_fib = tot_sug = tot_sod = tot_caf = tot_alc = 0.0
        n_rows = caffeine_rows = alcohol_rows = 0
        sources_set: set[str] = set()
        meals: dict[str, dict[str, float]] = {}
        for g in groups:
            c = g['total_calories'] or 0
            p = g['total_protein'] or 0
            cb = g['total_carbs'] or 0
            f = g['total_fat'] or 0
            tot_cal += c
            tot_pro += p
            tot_carb += cb
            tot_fat += f
            tot_fib += g['total_fiber'] or 0
            tot_sug += g['total_sugar'] or 0
            tot_sod += g['total_sodium'] or 0
            tot_caf += g['total_caffeine'] or 0
            tot_alc += float(g['total_alcohol_drinks'] or 0)
            n_rows += int(g['n_rows'] or 0)
            caffeine_rows += int(g['caffeine_rows'] or 0)
            alcohol_rows += int(g['alcohol_rows'] or 0)
            for s in (g['sources'] or []):
                if s:
                    sources_set.add(s)
            if g['granularity'] != 'day':
                m = g['meal']
                bucket = meals.get(m)
                if bucket is None:
                    meals[m] = {'calories': c, 'protein': p, 'carbs': cb, 'fat': f}
                else:
                    bucket['calories'] += c
                    bucket['protein'] += p
                    bucket['carbs'] += cb
                    bucket['fat'] += f

        row = {
            'total_calories': tot_cal,
            'total_protein': tot_pro,
            'total_carbs': tot_carb,
            'total_fat': tot_fat,
            'total_fiber': tot_fib,
            'total_sugar': tot_sug,
            'total_sodium': tot_sod,
            'total_caffeine': tot_caf,
            'total_alcohol_drinks': tot_alc,
            'n_rows': n_rows,
            'caffeine_rows': caffeine_rows,
            'alcohol_rows': alcohol_rows,
            'sources': sorted(sources_set),
        }
        rec = _import_recorded(conn, user.user_id, [log_date])[log_date]
        imported = NI.imported_by_day(conn, user.user_id, log_date, log_date).get(log_date, [])
        imp = NI.totals(imported)
        rec['caffeine'] = rec['caffeine'] or imp['caffeine_mg'] is not None
        rec['alcohol'] = rec['alcohol'] or imp['alcohol_drinks'] is not None

        # Calorie goal for this specific day, derived under the configured
        # mode (fixed / activity / deficit) from that day's Oura figures, so
        # historical days show their own adjusted target — not just today.
        # Falls back to the 2000 default when no goals are configured.
        goal_row = conn.execute("""
            SELECT calorie_goal, protein_goal, carbs_goal, fat_goal, fiber_goal,
                   activity_adjustment, goal_mode, calorie_deficit
            FROM food_goals WHERE user_id = %s LIMIT 1
        """, (user.user_id,)).fetchone()
        base_goal = goal_row['calorie_goal'] if goal_row else 2000
        goal_mode = _normalize_goal_mode(
            goal_row['goal_mode'] if goal_row else None,
            goal_row['activity_adjustment'] if goal_row else True,
        )
        calorie_deficit = (goal_row['calorie_deficit'] or 0) if goal_row else 0
        raw_protein_goal = (
            goal_row['protein_goal']
            if goal_row and goal_row.get('protein_goal') is not None
            else 150
        )
        protein_goal, _weight_kg = _read_protein_goal(conn, user.user_id, raw_protein_goal)
        carbs_goal = (
            goal_row['carbs_goal']
            if goal_row and goal_row.get('carbs_goal') is not None
            else 250
        )
        fat_goal = (
            goal_row['fat_goal']
            if goal_row and goal_row.get('fat_goal') is not None
            else 44
        )
        fiber_goal = (
            goal_row['fiber_goal']
            if goal_row and goal_row.get('fiber_goal') is not None
            else 30
        )
        day_goal = _day_goal(
            conn, user.user_id, base_goal, goal_mode, calorie_deficit, for_date=log_date
        )

        return DailyNutrition(
            date=log_date,
            total_calories=(row['total_calories'] or 0) + round(imp['calories'] or 0),
            total_protein=(row['total_protein'] or 0) + (imp['protein_g'] or 0),
            total_carbs=(row['total_carbs'] or 0) + (imp['carbs_g'] or 0),
            total_fat=(row['total_fat'] or 0) + (imp['fat_g'] or 0),
            total_fiber=(row['total_fiber'] or 0) + (imp['fiber_g'] or 0),
            total_sugar=(row['total_sugar'] or 0) + (imp['sugar_g'] or 0),
            total_sodium=(row['total_sodium'] or 0) + (imp['sodium_mg'] or 0),
            total_caffeine=(row['total_caffeine'] or 0) + (imp['caffeine_mg'] or 0),
            total_alcohol_drinks=round(float(row['total_alcohol_drinks'] or 0) + float(imp['alcohol_drinks'] or 0), 1),
            imported=imported,
            both_sources=bool(imported) and bool(row['n_rows']),
            meals=meals,
            # An empty day claims nothing; a day only another app filled in
            # recorded what that app wrote (a null is "not recorded").
            caffeine_recorded=(not row['n_rows'] and not imported) or bool(row['caffeine_rows']) or rec['caffeine'],
            alcohol_recorded=(not row['n_rows'] and not imported) or bool(row['alcohol_rows']) or rec['alcohol'],
            sources=sorted(s for s in (row['sources'] or []) if s),
            calorie_goal=base_goal,
            goal_mode=goal_mode,
            adjusted_calorie_goal=day_goal['adjusted_calorie_goal'],
            active_calories=day_goal['active_calories'],
            burned_calories=day_goal['total_calories'],
            goals={
                'calorie_goal': base_goal,
                'adjusted_calorie_goal': day_goal['adjusted_calorie_goal'],
                'protein_goal': protein_goal,
                'carbs_goal': carbs_goal,
                'fat_goal': fat_goal,
                'fiber_goal': fiber_goal,
                'goal_mode': goal_mode,
                'calorie_deficit': calorie_deficit,
            },
        )


def _import_recorded(conn, user_id, days: list) -> dict:
    """Per day: whether an import that owns it had a caffeine / alcohol
    column (HUD-27, M1). A blank cell under the column is NULL in food_log,
    but the day did record it; a file without the column didn't."""
    out = {d: {"caffeine": False, "alcohol": False} for d in days}
    if not days:
        return out
    try:
        rows = conn.execute(
            "SELECT log_date, caffeine_recorded, alcohol_recorded FROM nutrition_import_days "
            "WHERE user_id = %s AND log_date >= %s AND log_date <= %s",
            (user_id, min(days), max(days))).fetchall()
    except Exception:  # noqa: BLE001 — before m166 there is no such table
        conn.rollback()
        return out
    for r in rows:
        d = r['log_date'].isoformat() if hasattr(r['log_date'], 'isoformat') else str(r['log_date'])[:10]
        if d in out:
            out[d]["caffeine"] |= bool(r['caffeine_recorded'])
            out[d]["alcohol"] |= bool(r['alcohol_recorded'])
    return out


@router.get("/caffeine", response_model=CaffeineReport)
def get_caffeine_report(
    log_date: str = Query(None, description="Date in YYYY-MM-DD format (defaults to today)"),
    user: User = Depends(require_auth)
) -> CaffeineReport:
    """Caffeine ingested on a given day: each caffeinated entry with its
    timestamp and mg (already scaled by servings), plus the daily total."""
    with get_db_context() as conn:
        if not log_date:
            log_date = today_iso(conn, user.user_id)

        cursor = conn.execute("""
            SELECT id, food_name, meal,
                   COALESCE(caffeine, 0) * servings AS caffeine_mg,
                   created_at, source, granularity
            FROM food_log
            WHERE user_id = %s AND log_date = %s
              AND caffeine IS NOT NULL AND caffeine > 0
            ORDER BY created_at
        """, (user.user_id, log_date))

        entries: list[CaffeineEntry] = []
        total = 0.0
        for row in cursor.fetchall():
            mg = round(float(row['caffeine_mg']), 1)
            total += mg
            entries.append(CaffeineEntry(
                id=row['id'],
                food_name=row['food_name'],
                caffeine=mg,
                logged_at=row['created_at'].isoformat() if row['created_at'] else log_date,
                meal=row['meal'],
                granularity=row.get('granularity'),
                source=row.get('source') or 'fulldna',
                timed=row.get('granularity') in (None, 'entry'),
            ))

        imported = [
            {'source_bundle': i['source_bundle'], 'source_name': i['source_name'],
             'caffeine_mg': round(float(i['caffeine_mg']), 1)}
            for i in NI.imported_by_day(conn, user.user_id, log_date, log_date).get(log_date, [])
            if i['caffeine_mg'] is not None]
        total += sum(i['caffeine_mg'] for i in imported)
        return CaffeineReport(date=log_date, total_caffeine=round(total, 1), entries=entries,
                              imported=imported)


def _imp_sum(items: list, key: str):
    """Sum of one nutrient across a day's imported items; None if no app wrote it."""
    vals = [i[key] for i in items if i.get(key) is not None]
    return sum(vals) if vals else None


def _alcohol_week_by_day(rows, end_day: date) -> list[AlcoholDay]:
    """Seven days ending on `end_day`, oldest first, with the gaps filled in.

    A day missing from `rows` had nothing logged at all, which is `tracked:
    False` rather than zero drinks. The distinction is the whole point: not
    logging a day is not the same as not drinking on it, and a chart that
    draws both as an empty bar is claiming something it doesn't know.
    """
    by_day = {str(r["log_date"]): r for r in rows}
    out: list[AlcoholDay] = []
    for offset in range(6, -1, -1):
        day = (end_day - timedelta(days=offset)).isoformat()
        row = by_day.get(day)
        out.append(AlcoholDay(
            date=day,
            drinks=round(float(row["drinks"] or 0), 1) if row else 0.0,
            tracked=bool(row and row["logged"]),
        ))
    return out


@router.get("/alcohol", response_model=AlcoholReport)
def get_alcohol_report(
    log_date: str = Query(None, description="Date in YYYY-MM-DD format (defaults to today)"),
    user: User = Depends(require_auth)
) -> AlcoholReport:
    """Alcohol drunk on a given day: each alcoholic entry with its timestamp and
    US standard drinks (already scaled by servings), the daily total, and the rolling
    7-day total to read against the 14-drink weekly guideline."""
    with get_db_context() as conn:
        if not log_date:
            log_date = today_iso(conn, user.user_id)

        cursor = conn.execute("""
            SELECT id, food_name, meal,
                   COALESCE(alcohol_drinks, 0) * servings AS drinks,
                   created_at, source, granularity
            FROM food_log
            WHERE user_id = %s AND log_date = %s
              AND alcohol_drinks IS NOT NULL AND alcohol_drinks > 0
            ORDER BY created_at
        """, (user.user_id, log_date))

        entries: list[AlcoholEntry] = []
        total = 0.0
        for row in cursor.fetchall():
            drinks = round(float(row['drinks']), 1)
            total += drinks
            entries.append(AlcoholEntry(
                id=row['id'],
                food_name=row['food_name'],
                alcohol_drinks=drinks,
                logged_at=row['created_at'].isoformat() if row['created_at'] else log_date,
                meal=row['meal'],
                granularity=row.get('granularity'),
                source=row.get('source') or 'fulldna',
                timed=row.get('granularity') in (None, 'entry'),
            ))

        # Rolling 7 days ending on log_date, inclusive — the window the weekly
        # guideline is expressed over.
        week_row = conn.execute("""
            SELECT COALESCE(SUM(COALESCE(alcohol_drinks, 0) * servings), 0) AS drinks
            FROM food_log
            WHERE user_id = %s
              AND log_date <= %s
              AND log_date > (CAST(%s AS DATE) - INTERVAL '7 days')
        """, (user.user_id, log_date, log_date)).fetchone()

        # The same window, day by day. Counting rows as well as summing drinks
        # separates "logged the day, drank nothing" from "logged nothing".
        day_rows = conn.execute("""
            SELECT log_date,
                   COALESCE(SUM(COALESCE(alcohol_drinks, 0) * servings), 0) AS drinks,
                   -- A day of only imported rows with no alcohol column
                   -- (MyFitnessPal) didn't record alcohol: untracked, not dry.
                   COUNT(*) FILTER (WHERE alcohol_drinks IS NOT NULL OR source = 'fulldna') AS logged
            FROM food_log
            WHERE user_id = %s
              AND log_date <= %s
              AND log_date > (CAST(%s AS DATE) - INTERVAL '7 days')
            GROUP BY log_date
        """, (user.user_id, log_date, log_date)).fetchall()
        # A day whose import had an alcohol column recorded it, blanks and all.
        end_day = date.fromisoformat(log_date)
        week = [(end_day - timedelta(days=i)).isoformat() for i in range(7)]
        rec = _import_recorded(conn, user.user_id, week)
        day_rows = [dict(r) for r in day_rows]
        for r in day_rows:
            d = r['log_date'].isoformat() if hasattr(r['log_date'], 'isoformat') else str(r['log_date'])[:10]
            if rec.get(d, {}).get('alcohol'):
                r['logged'] = max(int(r['logged'] or 0), 1)
        # HUD-26: an app that wrote an alcohol value tracked the day, and its
        # drinks add to the day.
        imp_week = NI.imported_by_day(conn, user.user_id, week[-1], log_date)
        imp_alc = {d: _imp_sum(items, 'alcohol_drinks') for d, items in imp_week.items()}
        by_d = {(r['log_date'].isoformat() if hasattr(r['log_date'], 'isoformat')
                 else str(r['log_date'])[:10]): r for r in day_rows}
        for d, v in imp_alc.items():
            if v is None:
                continue
            r = by_d.get(d)
            if r is None:
                r = {'log_date': d, 'drinks': 0, 'logged': 0}
                day_rows.append(r)
            r['drinks'] = float(r['drinks'] or 0) + v
            r['logged'] = max(int(r['logged'] or 0), 1)
        week_by_day = _alcohol_week_by_day(day_rows, end_day)
        imported = [
            {'source_bundle': i['source_bundle'], 'source_name': i['source_name'],
             'alcohol_drinks': round(float(i['alcohol_drinks']), 1)}
            for i in imp_week.get(log_date, []) if i['alcohol_drinks'] is not None]
        total += sum(i['alcohol_drinks'] for i in imported)

        goal_row = conn.execute(
            "SELECT alcohol_weekly_goal FROM food_goals WHERE user_id = %s",
            (user.user_id,),
        ).fetchone()
        weekly_goal = (float(goal_row["alcohol_weekly_goal"])
                       if goal_row and goal_row["alcohol_weekly_goal"] is not None
                       else DEFAULT_WEEKLY_ALCOHOL_GOAL)

        return AlcoholReport(
            date=log_date,
            weekly_guideline=weekly_goal,
            total_alcohol_drinks=round(total, 1),
            week_drinks=round(float(week_row['drinks'] or 0) + sum(v for v in imp_alc.values() if v), 1),
            entries=entries,
            week_by_day=week_by_day,
            imported=imported,
        )


@router.get("/summary/week")
def get_weekly_summary(
    log_date: str = Query(None, description="End date of the week (defaults to today)"),
    user: User = Depends(require_auth)
) -> dict:
    """Get weekly nutrition summary."""
    with get_db_context() as conn:
        if not log_date:
            end_date = today_for(conn, user.user_id)
        else:
            end_date = date.fromisoformat(log_date)

        start_date = end_date - timedelta(days=6)

        cursor = conn.execute("""
            SELECT
                log_date,
                COALESCE(SUM(calories * servings), 0) as total_calories,
                COALESCE(SUM(protein * servings), 0) as total_protein,
                COALESCE(SUM(carbs * servings), 0) as total_carbs,
                COALESCE(SUM(fat * servings), 0) as total_fat,
                COALESCE(SUM(fiber * servings), 0) as total_fiber,
                COALESCE(SUM(sugar * servings), 0) as total_sugar,
                COALESCE(SUM(sodium * servings), 0) as total_sodium,
                COALESCE(SUM(caffeine * servings), 0) as total_caffeine,
                COALESCE(SUM(alcohol_drinks * servings), 0) as total_alcohol_drinks,
                COUNT(*) FILTER (WHERE caffeine IS NOT NULL OR source = 'fulldna') AS caffeine_rows,
                COUNT(*) FILTER (WHERE alcohol_drinks IS NOT NULL OR source = 'fulldna') AS alcohol_rows
            FROM food_log
            WHERE user_id = %s AND log_date BETWEEN %s AND %s
            GROUP BY log_date
            ORDER BY log_date
        """, (user.user_id, start_date.isoformat(), end_date.isoformat()))

        daily_data = {}
        for row in cursor.fetchall():
            daily_data[row['log_date'].isoformat()] = {
                'total_calories': row['total_calories'],
                'total_protein': row['total_protein'],
                'total_carbs': row['total_carbs'],
                'total_fat': row['total_fat'],
                'total_fiber': row['total_fiber'],
                'total_sugar': row['total_sugar'],
                'total_sodium': row['total_sodium'],
                'total_caffeine': row['total_caffeine'],
                'total_alcohol_drinks': row['total_alcohol_drinks'],
                'caffeine_recorded': bool(row['caffeine_rows']),
                'alcohol_recorded': bool(row['alcohol_rows']),
            }
        week_days = [(start_date + timedelta(days=i)).isoformat() for i in range(7)]
        week_rec = _import_recorded(conn, user.user_id, week_days)
        for d_key, rec_d in week_rec.items():
            if d_key in daily_data:
                daily_data[d_key]['caffeine_recorded'] |= rec_d['caffeine']
                daily_data[d_key]['alcohol_recorded'] |= rec_d['alcohol']

        # Calculate averages
        # HUD-26: other apps' Apple Health nutrition joins the day's totals.
        imported_week = NI.imported_by_day(
            conn, user.user_id, start_date.isoformat(), end_date.isoformat())
        _keys = {'total_calories': 'calories', 'total_protein': 'protein_g',
                 'total_carbs': 'carbs_g', 'total_fat': 'fat_g', 'total_fiber': 'fiber_g',
                 'total_sugar': 'sugar_g', 'total_sodium': 'sodium_mg',
                 'total_caffeine': 'caffeine_mg', 'total_alcohol_drinks': 'alcohol_drinks'}
        for d_key, items in imported_week.items():
            imp = NI.totals(items)
            day_rec = daily_data.get(d_key)
            both = day_rec is not None
            has_cal = both or imp['calories'] is not None
            if day_rec is None:
                day_rec = daily_data[d_key] = {k: 0 for k in _keys}
                day_rec['caffeine_recorded'] = day_rec['alcohol_recorded'] = False
            for k, n in _keys.items():
                add = (imp[n] or 0)
                day_rec[k] = (day_rec[k] or 0) + (round(add) if n == 'calories' else add)
            day_rec['caffeine_recorded'] |= imp['caffeine_mg'] is not None
            day_rec['alcohol_recorded'] |= imp['alcohol_drinks'] is not None
            day_rec['imported'] = items
            day_rec['both_sources'] = both
            day_rec['_cal'] = has_cal
        for day_rec in daily_data.values():
            day_rec.setdefault('_cal', True)
            day_rec.setdefault('imported', [])
            day_rec.setdefault('both_sources', False)

        # A day an app filled in with no calories (caffeine only) is not a
        # food day: it counts in the caffeine/alcohol averages, not in these.
        cal_days = [d for d in daily_data.values() if d.pop('_cal')]
        days_with_data = len(cal_days)
        if daily_data:
            avg_calories = sum(d['total_calories'] for d in cal_days) / days_with_data if cal_days else 0
            avg_protein = sum(d['total_protein'] for d in cal_days) / days_with_data if cal_days else 0
            avg_carbs = sum(d['total_carbs'] for d in cal_days) / days_with_data if cal_days else 0
            avg_fat = sum(d['total_fat'] for d in cal_days) / days_with_data if cal_days else 0
            # Only days that recorded the value count: a day from an app with
            # no caffeine column is "not recorded", not a zero.
            caf_days = [d for d in daily_data.values() if d['caffeine_recorded']]
            alc_days = [d for d in daily_data.values() if d['alcohol_recorded']]
            avg_caffeine = sum(d['total_caffeine'] for d in caf_days) / len(caf_days) if caf_days else 0
            avg_alcohol = sum(d['total_alcohol_drinks'] or 0 for d in alc_days) / len(alc_days) if alc_days else 0
            week_alcohol = sum(d['total_alcohol_drinks'] or 0 for d in daily_data.values())
        else:
            avg_calories = avg_protein = avg_carbs = avg_fat = avg_caffeine = 0
            avg_alcohol = week_alcohol = 0

        return {
            'start_date': start_date.isoformat(),
            'end_date': end_date.isoformat(),
            'daily': daily_data,
            'averages': {
                'calories': round(avg_calories, 1),
                'protein': round(avg_protein, 1),
                'carbs': round(avg_carbs, 1),
                'fat': round(avg_fat, 1),
                'caffeine': round(avg_caffeine, 1),
                'alcohol_drinks': round(avg_alcohol, 1),
            },
            # Alcohol guidance is weekly (14 US standard drinks), so the week's total is
            # the number to read — a daily average buries a heavy night.
            'week_alcohol_drinks': round(week_alcohol, 1),
            'weekly_alcohol_guideline': 14.0,
            'days_logged': days_with_data,
        }


# Days with fewer than this many calories logged are treated as untracked and
# omitted from the deficit/surplus chart (issue #31).
MIN_BALANCE_CALORIES = 100

# When that day's burn is known, also require the logged intake to be at least
# this fraction of it — a day where you logged under a quarter of what you
# burned almost certainly just wasn't fully tracked (issue #36).
MIN_BALANCE_BURN_FRACTION = 0.25


def _preload_oura_activity(conn, user_id: int, start: date, end: date) -> dict[str, tuple[int, int]]:
    """Fetch (active_calories, total_calories) per day for [start, end] in one query."""
    rows = conn.execute("""
        SELECT day, active_calories, total_calories
        FROM oura_daily_activity
        WHERE user_id = %s AND day >= %s AND day <= %s
    """, (user_id, start.isoformat(), end.isoformat())).fetchall()
    return {
        str(r['day'])[:10]: (
            int(r['active_calories']) if r['active_calories'] else 0,
            int(r['total_calories']) if r['total_calories'] else 0,
        )
        for r in rows
    }


def _parse_balance_end(end_date: Optional[str], today: date) -> date:
    if not end_date:
        return today
    try:
        return date.fromisoformat(end_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid end_date; expected YYYY-MM-DD")


def _preload_balance_goals(conn, user_id: int, start: date, end: date, goal_mode: str, today_s: str):
    act_by_day = _preload_oura_activity(conn, user_id, start, end)
    typical = None
    typical_days = 0
    if goal_mode == 'deficit' and end.isoformat() >= today_s:
        typical, typical_days = planned_burn.typical_with_count(
            t for t, _ in _window_burn(conn, user_id, today_s))
    return act_by_day, (typical, typical_days)


@router.get("/balance")
def get_calorie_balance(
    days: int = Query(30, ge=1, le=430, description="Number of days back from end_date"),
    end_date: str = Query(None, description="Last day of the window (defaults to today, in the user's current timezone)"),
    user: User = Depends(require_auth)
) -> dict:
    """Daily energy balance for a deficit/surplus chart.

    For each day in the window returns calories consumed (food log), calories
    burned (Oura total daily expenditure), and that day's calorie goal (derived
    under the configured fixed/activity/deficit mode). Two balances, both
    `consumed - reference` so a negative value is a *deficit* and positive a
    *surplus*:
      - `net_burn` vs actual burn — the true energy balance (drives weight),
        null on days with no Oura burn data.
      - `net_goal` vs the day's calorie goal — how you did against target.
    Both nets are null on barely-tracked days — under MIN_BALANCE_CALORIES
    logged, or (when burn is known) under MIN_BALANCE_BURN_FRACTION of it,
    the latter applied only to days that are over — so
    the chart skips them rather than plotting them as huge deficits."""
    with get_db_context() as conn:
        # The window has to end on his today. Ending it on London's (or UTC's)
        # drops the day he is currently logging into whenever he is west of
        # home, so the chart is missing its most recent bar.
        today = today_for(conn, user.user_id)
        end = _parse_balance_end(end_date, today)
        start = end - timedelta(days=days - 1)

        consumed_rows = conn.execute("""
            SELECT log_date,
                   COALESCE(SUM(calories * servings), 0) as consumed,
                   COALESCE(SUM(protein * servings), 0) as protein,
                   COALESCE(SUM(carbs * servings), 0) as carbs,
                   COALESCE(SUM(fat * servings), 0) as fat,
                   COALESCE(SUM(fiber * servings), 0) as fiber
            FROM food_log
            WHERE user_id = %s AND log_date BETWEEN %s AND %s
            GROUP BY log_date
        """, (user.user_id, start.isoformat(), end.isoformat())).fetchall()
        imported_by_day = NI.imported_by_day(
            conn, user.user_id, start.isoformat(), end.isoformat())
        imported_tot = {d: NI.totals(items) for d, items in imported_by_day.items()}
        consumed_by_day = {
            r['log_date'].isoformat(): round(r['consumed'] or 0)
            for r in consumed_rows
        }
        food_log_days = set(consumed_by_day)
        for d, t in imported_tot.items():
            consumed_by_day[d] = round((consumed_by_day.get(d, 0) or 0) + (t['calories'] or 0))
        # Macros ride along on the same scan so a protein/macro chart over the
        # window doesn't need a second round trip per day.
        macros_by_day = {
            r['log_date'].isoformat(): {
                'protein': r['protein'] or 0,
                'carbs': r['carbs'] or 0,
                'fat': r['fat'] or 0,
                'fiber': r['fiber'] or 0,
            }
            for r in consumed_rows
        }
        for d, t in imported_tot.items():
            m = macros_by_day.setdefault(d, {'protein': 0, 'carbs': 0, 'fat': 0, 'fiber': 0})
            m['protein'] += t['protein_g'] or 0
            m['carbs'] += t['carbs_g'] or 0
            m['fat'] += t['fat_g'] or 0
            m['fiber'] += t['fiber_g'] or 0
        macros_by_day = {d: {k: round(v, 1) for k, v in m.items()} for d, m in macros_by_day.items()}

        # Goal config, loaded once; the per-day goal (and that day's burn) come
        # from the shared _day_goal helper so this matches /summary exactly.
        goal_row = conn.execute("""
            SELECT calorie_goal, activity_adjustment, goal_mode, calorie_deficit,
                   protein_goal, carbs_goal, fat_goal, fiber_goal
            FROM food_goals WHERE user_id = %s LIMIT 1
        """, (user.user_id,)).fetchone()
        base_goal = goal_row['calorie_goal'] if goal_row else 2000
        goal_mode = _normalize_goal_mode(
            goal_row['goal_mode'] if goal_row else None,
            goal_row['activity_adjustment'] if goal_row else True,
        )
        calorie_deficit = (goal_row['calorie_deficit'] or 0) if goal_row else 0
        # Same cap as /goals (#41, HUD-128): this figure is the dashboard's
        # protein floor, and it has to match the target the macro bars show.
        protein_goal, _ = _read_protein_goal(
            conn, user.user_id, goal_row['protein_goal'] if goal_row else 150)

        daily = []
        day = start
        today_s = today_iso(conn, user.user_id)
        act_by_day, pre_typical = _preload_balance_goals(conn, user.user_id, start, end, goal_mode, today_s)
        while day <= end:
            key = day.isoformat()
            consumed = consumed_by_day.get(key, 0)
            dg = _day_goal(conn, user.user_id, base_goal, goal_mode, calorie_deficit, for_date=key, today=today_s, estimates=False, preloaded_activity=act_by_day.get(key, (0, 0)), preloaded_typical=pre_typical)
            burned = dg['total_calories'] or None
            goal = dg['adjusted_calorie_goal']
            # A day with only a stray item or two isn't really tracked, so omit
            # it: under 100 calories absolute (issue #31), or — when we know the
            # day's burn — under 25% of it (issue #36).
            logged = consumed >= MIN_BALANCE_CALORIES
            # The burn-fraction test asks "was this day ever properly logged",
            # and that is a judgment about a day that is OVER. Today is
            # incomplete by definition: breakfast is honestly less than a
            # quarter of the day's burn, and calling it untracked blanked the
            # protein, fiber and macro bands while the calorie bar — which is
            # not gated — went on showing the same food. Hence a day with
            # intake visible in one chart and absent from the three below it.
            if key != today.isoformat():
                if burned and consumed < MIN_BALANCE_BURN_FRACTION * burned:
                    logged = False
            macros = macros_by_day.get(key)
            daily.append({
                'date': key,
                'consumed': consumed,
                'burned': burned,
                'goal': goal,
                'net_burn': (consumed - burned) if (logged and burned) else None,
                'net_goal': (consumed - goal) if logged else None,
                # Null rather than 0 on untracked days, so charts skip them
                # instead of drawing a real-looking zero-protein day.
                'protein': macros['protein'] if (logged and macros) else None,
                'carbs': macros['carbs'] if (logged and macros) else None,
                'fat': macros['fat'] if (logged and macros) else None,
                'fiber': macros['fiber'] if (logged and macros) else None,
                # HUD-26: Apple Health nutrition from other apps is in
                # `consumed` and the macros; this says whose.
                'imported_sources': [i['source_name'] for i in imported_by_day.get(key, [])],
                'both_sources': key in imported_by_day and key in food_log_days,
            })
            day += timedelta(days=1)

    return {
        'start_date': start.isoformat(),
        'end_date': end.isoformat(),
        'daily': daily,
        # Flat targets for the chart's reference lines. The calorie goal is
        # per-day (it moves with activity) and already on each row; these don't.
        'protein_goal': protein_goal,
        'carbs_goal': goal_row['carbs_goal'] if goal_row else 250,
        'fat_goal': goal_row['fat_goal'] if goal_row else 44,
        'fiber_goal': goal_row['fiber_goal'] if goal_row else 30,
    }


# =============================================================================
# FOOD GOALS
# =============================================================================

class FoodGoals(BaseModel):
    """Goal update payload.

    Percentages are the source of truth for macros: gram targets are
    derived as `grams = calorie_goal × pct/100 / kcal_per_g` (4 kcal/g
    for protein and carbs, 9 kcal/g for fat). That way bumping
    calorie_goal automatically bumps the macro grams in lockstep, which
    is what users expect — the prior "five independent gram fields"
    model meant a calorie change silently desynced the macros.

    Fiber stays as an absolute grams target — it's a minimum-intake
    recommendation, not a share of calories.

    `goal_mode` picks how the daily calorie target is derived:
      - 'fixed'    → calorie_goal as-is
      - 'activity' → calorie_goal + that day's Oura active calories
      - 'deficit'  → that day's Oura *total* calories − calorie_deficit
    `activity_adjustment` is kept as a derived mirror (true iff mode is
    'activity') for backward compatibility.
    """
    calorie_goal: int = 2000
    # Weekly US standard drinks. None means "use the guideline", so a user who
    # never opens this setting keeps the behaviour they had.
    alcohol_weekly_goal: Optional[float] = None
    protein_pct: float = 30.0
    carbs_pct: float = 50.0
    fat_pct: float = 20.0
    fiber_goal: int = 30
    activity_adjustment: bool = True
    goal_mode: Optional[Literal['fixed', 'activity', 'deficit']] = None
    calorie_deficit: int = 0
    food_region: str = 'US'


def _derive_macros(calorie_goal: int, protein_pct: float,
                   carbs_pct: float, fat_pct: float) -> dict:
    """Return the gram targets that match the given calorie + percent
    split. Pcts that overshoot 100% are allowed — the UI flags it but
    the storage doesn't enforce a sum, so legacy rows whose macros
    didn't add up to their calorie goal still round-trip cleanly."""
    return {
        'protein_goal': max(0, round(calorie_goal * protein_pct / 100 / 4)),
        'carbs_goal':   max(0, round(calorie_goal * carbs_pct   / 100 / 4)),
        'fat_goal':     max(0, round(calorie_goal * fat_pct     / 100 / 9)),
    }


# Deficit mode can't recommend an unsafely low intake; floor the target.
MIN_DEFICIT_GOAL = planned_burn.MIN_DEFICIT_GOAL


# Protein has an upper bound regardless of the macro percentage split (#41).
# The constant and the cap live in services/protein_goal.py, shared with the
# MCP server, so no reader of a protein goal can drift from the others
# (HUD-128). MAX_PROTEIN_G_PER_KG is re-exported here for /goals' response.


def _latest_weight_kg(conn, user_id: str) -> Optional[float]:
    """Most recent plausible Withings body weight in kg, or None. A reading
    outside 30-300 kg (a child on the scale, wrong units) is skipped."""
    row = conn.execute(latest_weight_sql("%s"), (user_id,)).fetchone()
    return weight_from_row(row)


def _cap_protein_goal(protein_goal: int, weight_kg: Optional[float]) -> int:
    """Top out the protein target at MAX_PROTEIN_G_PER_KG of body weight.
    Returns the goal unchanged when body weight isn't known."""
    return cap_protein_goal(protein_goal, weight_kg)


def _read_protein_goal(conn, user_id: str, stored: int) -> tuple[int, Optional[float]]:
    """The protein target as every read endpoint reports it: the stored grams,
    capped against the latest weight. Returns (goal, weight_kg).

    Capped at read time so it tracks the latest Withings weight even if the
    stored gram target was derived against an older one. /goals and /balance
    both come through here; before HUD-128 only /goals did, and the dashboard's
    protein floor showed the uncapped figure beside a capped macro bar."""
    weight_kg = _latest_weight_kg(conn, user_id)
    return _cap_protein_goal(stored, weight_kg), weight_kg


def _normalize_goal_mode(goal_mode, activity_adjustment: bool) -> str:
    """Pick the effective goal mode. Prefer an explicit goal_mode; otherwise
    fall back to the legacy activity_adjustment boolean."""
    if goal_mode in ('fixed', 'activity', 'deficit'):
        return goal_mode
    return 'activity' if activity_adjustment else 'fixed'


def _window_burn(conn, user_id: str, today: str) -> list:
    """[(total, active)] for the days a typical figure for `today` is taken over."""
    start, end = planned_burn.window(today)
    return [(r['total_calories'], r['active_calories']) for r in conn.execute(
        "SELECT total_calories, active_calories FROM oura_daily_activity "
        "WHERE user_id = %s AND day >= %s AND day < %s",
        (user_id, start, end),
    ).fetchall()]


def _now_in(zone) -> datetime:
    return datetime.now(zone)


def _end_of_day_estimates(conn, user_id: str, today: str, burn: int, active: int,
                          typical: int, window_days: list, deficit: int) -> tuple:
    """Today's (end of day burn estimate, End of Day Goal Estimate), HUD-458."""
    zone = zone_now(conn, user_id)

    def load_met():
        start, end = planned_burn.window(today)
        return [(r['total_calories'], r['raw_json']) for r in conn.execute(
            "SELECT total_calories, raw_json FROM oura_daily_activity "
            "WHERE user_id = %s AND day >= %s AND day < %s",
            (user_id, start, end),
        ).fetchall()]

    def load_sleep():
        start, end = planned_burn.sleep_range(today)
        return [(r['day'], r['bedtime_start'], r['bedtime_end']) for r in conn.execute(
            "SELECT day, bedtime_start, bedtime_end FROM oura_sleep_sessions "
            "WHERE user_id = %s AND type = 'long_sleep' AND day >= %s AND day <= %s",
            (user_id, start, end),
        ).fetchall()]

    def load_today_raw():
        row = conn.execute(
            "SELECT raw_json FROM oura_daily_activity WHERE user_id = %s AND day = %s",
            (user_id, today),
        ).fetchone()
        return row['raw_json'] if row else None

    return planned_burn.end_of_day_estimates(
        user_id, _call_now_in(zone), zone, today, burn, active, typical, window_days,
        deficit, load_met, load_sleep, load_today_raw)


def _day_goal(conn, user_id: str, base_goal: int, goal_mode: str,
              calorie_deficit: int, for_date: str = None, today: str = None,
              estimates: bool = True,
              preloaded_activity: Optional[tuple[int, int]] = None,
              preloaded_typical: Optional[tuple[Optional[int], int]] = None) -> dict:
    """Compute the calorie goal for a single day under the chosen mode, plus
    the Oura figures it was derived from.

    Returns {adjusted_calorie_goal, active_calories, total_calories,
    planning_burn, typical_burn, typical_days, burn_basis, floored,
    end_of_day_burn_estimate, end_of_day_goal_estimate}.
    A caller looping over days passes `today` once and `estimates=False`: the
    estimates are the only thing that reads MET data or sleep.

    `for_date` defaults to today in the zone he is actually in — Oura labels
    days locally while the server runs in UTC, and a London default put the
    goal a day ahead of the food log every evening he spent in the Americas,
    so intake and target were being compared across two different days.
    In deficit mode a finished day's goal comes from that day's burn and
    today's from the burn so far, and a later day plans from a typical full
    day's burn. The two estimates say where today will end up
    (HUD-458, services/planned_burn.py).
    """
    day = for_date or today_iso(conn, user_id)
    if preloaded_activity is not None:
        active_calories, total_calories = preloaded_activity
    else:
        row = conn.execute(
            "SELECT active_calories, total_calories FROM oura_daily_activity "
            "WHERE user_id = %s AND day = %s",
            (user_id, day),
        ).fetchone()
        active_calories = int(row['active_calories']) if row and row['active_calories'] else 0
        total_calories = int(row['total_calories']) if row and row['total_calories'] else 0

    typical = None
    typical_days = 0
    basis = None
    planning = None
    floored = False
    eod_burn = eod_goal = None
    if goal_mode == 'deficit':
        # Only deficit mode needs today; the history endpoints call this per day.
        today = today or (day if not for_date else today_iso(conn, user_id))
        norm = planned_burn.normalize_day(day)
        phase = planned_burn.day_phase(norm, today)
        window_days = []
        if phase != 'past':
            if preloaded_typical is not None:
                typical, typical_days = preloaded_typical
            else:
                window_days = _window_burn(conn, user_id, today)
                typical, typical_days = planned_burn.typical_with_count(t for t, _ in window_days)
        dg = planned_burn.deficit_goal(total_calories, typical, calorie_deficit,
                                       base_goal, phase)
        adjusted, basis, planning = dg['goal'], dg['basis'], dg['planning_burn']
        floored = dg['floored']
        if estimates and phase == 'today' and typical:
            eod_burn, eod_goal = _end_of_day_estimates(
                conn, user_id, today, total_calories, active_calories, typical,
                window_days, calorie_deficit)
    elif goal_mode == 'activity':
        adjusted = base_goal + active_calories
    else:  # 'fixed'
        adjusted = base_goal

    return {
        'adjusted_calorie_goal': adjusted,
        'active_calories': active_calories,
        'total_calories': total_calories,
        'planning_burn': planning,
        'typical_burn': typical,
        'typical_days': typical_days,
        'burn_basis': basis,
        'floored': floored,
        'end_of_day_burn_estimate': eod_burn,
        'end_of_day_goal_estimate': eod_goal,
    }


# Katch-McArdle: BMR = 370 + 21.6 x lean body mass (kg). It's the formula to
# use when body composition is known, because it asks the one question that
# actually drives resting burn — how much of you is not fat — instead of
# inferring it from height, age and sex. Withings measures fat-free mass
# directly, so no body-fat estimate stands between the scale and the number.
KATCH_MCARDLE_CONSTANT = 370
KATCH_MCARDLE_PER_KG_LBM = 21.6


def _katch_mcardle_bmr(lean_mass_kg):
    """Resting burn from lean mass, or None when body composition is unknown."""
    if not lean_mass_kg:
        return None
    return round(KATCH_MCARDLE_CONSTANT + KATCH_MCARDLE_PER_KG_LBM * lean_mass_kg)


# When a meal happened, if the entry doesn't say. HealthKit stores an instant,
# not a date, and a day's food all stamped midnight charts as a single spike
# at the wrong end of the day.
_MEAL_HOURS = {"breakfast": 8, "lunch": 13, "dinner": 19, "snacks": 16}


def _export_is_complete(since: Optional[str], count: int, limit: int) -> bool:
    """Is this response the WHOLE food log, rather than a window of it?

    The device uses this to decide whether to delete anything it holds that
    the response does not mention — the only way to clear entries deleted
    before tombstones were recorded. Which makes a wrong `True` the most
    destructive value in this file: it would erase a person's nutrition
    history from Apple Health.

    So both conditions have to hold, and it is computed here rather than
    passed in by the caller:

      since is None   a windowed request says nothing about what lies outside
                      the window, and everything outside it would be deleted
      count < limit   a response that filled its limit was probably truncated,
                      and the rows that did not fit would be deleted

    `count < limit` rather than `<=`: a log that is exactly `limit` long is
    indistinguishable from one that was cut off at `limit`, and the safe
    reading of an ambiguous case is "not complete".
    """
    return since is None and count < limit


def _export_revision(entry: dict) -> str:
    """A short content hash of everything HealthKit is given for one entry.

    Deliberately excludes `export_id`: the revision answers "have the values
    changed", and mixing the identity into it would make every row's hash
    unique by construction.
    """
    import hashlib
    import json

    material = {k: v for k, v in entry.items() if k != "export_id"}
    blob = json.dumps(material, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


@router.get("/export/nutrition")
def nutrition_for_export(
    since: Optional[str] = Query(None, description="ISO date; entries on or after it"),
    deleted_since: Optional[str] = Query(
        None, description="ISO instant; tombstones recorded at or after it"),
    limit: int = Query(500, ge=1, le=2000),
    user: User = Depends(require_auth),
):
    """Food-log entries shaped for writing into Apple Health.

    Every value here is already multiplied by `servings` — the columns store
    per-serving figures, and handing the phone a per-serving number to write
    as a total is the single easiest way to make this wrong.

    Times are resolved in the zone the day was actually spent in, so a dinner
    eaten in New York is stamped 7pm Eastern rather than 7pm London. Where the
    entry was logged on the day it describes, its own `created_at` is used;
    otherwise a meal-typical hour stands in, because HealthKit stores an
    instant and midnight would pile a day's eating into one spike.

    Only rows logged here (`source = 'fulldna'`). MyFitnessPal, Cronometer
    and MacroFactor write to HealthKit themselves, so exporting their
    imported rows would count that food twice (HUD-27).

    Returns three things beyond the entries:

      revision  per entry, a hash of the values written, so the device can
                tell "already sent" from "already sent, since edited"
      deleted   export ids to remove, because a push cannot express an absence
      complete  whether `entries` is the whole log rather than a window, which
                is what makes it safe for the device to remove anything the
                response does not mention
    """
    from ..utils.day import wall_time_to_utc
    from datetime import time as time_type

    out = []
    with get_db_context() as conn:
        sql = """
            SELECT id, log_date::text AS log_date, meal, food_name, servings,
                   calories, protein, carbs, fat, fiber, sugar, sodium,
                   caffeine, alcohol_drinks, created_at
            FROM food_log WHERE user_id = %s AND source = 'fulldna'
        """
        params = [user.user_id]
        if since:
            sql += " AND log_date >= %s::date"
            params.append(since)
        sql += " ORDER BY log_date DESC, id DESC LIMIT %s"
        params.append(limit)

        for r in conn.execute(sql, params).fetchall():
            servings = float(r["servings"] or 1)

            created = r["created_at"]
            if created is not None and str(created)[:10] == r["log_date"]:
                eaten_utc = created
            else:
                hour = _MEAL_HOURS.get((r["meal"] or "").lower(), 12)
                eaten_utc = wall_time_to_utc(conn, user.user_id, r["log_date"],
                                             time_type(hour, 0))

            def total(col):
                v = r[col]
                return round(float(v) * servings, 3) if v is not None else None

            entry = {
                # Stable, so the device can skip what it already wrote.
                "export_id": f"food-{r['id']}",
                "name": r["food_name"],
                "meal": r["meal"],
                "eaten_at": eaten_utc.isoformat() if hasattr(eaten_utc, "isoformat") else str(eaten_utc),
                "calories": total("calories"),
                "protein_g": total("protein"),
                "carbs_g": total("carbs"),
                "fat_g": total("fat"),
                "fiber_g": total("fiber"),
                "sugar_g": total("sugar"),
                "sodium_mg": total("sodium"),
                "caffeine_mg": total("caffeine"),
                # Already US standard drinks as of m094, which is the unit
                # HealthKit's numberOfAlcoholicBeverages counts.
                "alcohol_drinks": total("alcohol_drinks"),
            }
            # What the device compares against to decide "already written and
            # unchanged" versus "already written but since edited".
            #
            # `export_id` alone cannot tell those apart: it is the row id, so
            # correcting a portion keeps it identical and the phone skipped
            # the entry as a duplicate — Health went on showing the first
            # numbers ever typed. A hash of the values actually written is the
            # right key precisely because it ignores edits Health never sees:
            # renaming a meal or fixing a typo in a note changes nothing here,
            # so nothing is rewritten.
            entry["revision"] = _export_revision(entry)
            out.append(entry)

        # Entries the phone was given once and must now remove. Filtered on
        # when the deletion happened, not on the meal's date: a lunch from
        # March deleted this morning has to travel, and a window over
        # `log_date` would never carry it.
        dsql = "SELECT food_log_id FROM food_log_deletions WHERE user_id = %s"
        dparams = [user.user_id]
        if deleted_since:
            dsql += " AND deleted_at >= %s"
            dparams.append(deleted_since)
        dsql += " ORDER BY deleted_at DESC LIMIT 5000"
        deleted = [f"food-{r['food_log_id']}"
                   for r in conn.execute(dsql, dparams).fetchall()]

    return {"entries": out, "count": len(out), "deleted": deleted,
            "complete": _export_is_complete(since, len(out), limit)}


@router.get("/energy-balance")
def get_energy_balance(log_date: str = None, user: User = Depends(require_auth)):
    """Every number behind the day's calorie target, and where each came from.

    The page shows a single goal figure, which hides the fact that it is
    derived — from Oura's burn, a stored deficit, and a mode chosen in
    settings. This returns the whole chain so the arithmetic can be read
    rather than trusted, including the Katch-McArdle resting estimate as an
    independent check on Oura's.

    A deliberate honesty in the shape of this: the goal is computed from
    Oura's *total* burn, not from the Katch-McArdle BMR. The two sit side by
    side so a disagreement is visible, but only one of them is load-bearing,
    and the response says which.
    """
    with get_db_context() as conn:
        # Same day as /summary and /log, or the page shows a goal derived from
        # one date next to intake from another.
        day = log_date or today_iso(conn, user.user_id)

        # Same 5-day half-life EWMA trend as Dashboard, Food Goals, and Body comp
        # (/scales) so /food's "The Math" never shows a conflicting body fat %.
        from ..services.body_trend import body_composition_trend
        body_rows = conn.execute(f"""
            SELECT date::date::text AS measured_on, weight, fat_free_mass, fat_ratio
            FROM {SCALE_READINGS}
            WHERE user_id = %s AND date::date <= %s::date
              AND COALESCE(is_outlier, FALSE) = FALSE
              AND (weight IS NOT NULL OR fat_ratio IS NOT NULL OR fat_free_mass IS NOT NULL)
            ORDER BY date ASC
        """, (user.user_id, day)).fetchall()
        body = body_composition_trend(body_rows)

        lean_mass = body['lean_mass_kg']
        bmr = _katch_mcardle_bmr(lean_mass)

        goals_row = conn.execute("""
            SELECT calorie_goal, activity_adjustment, goal_mode, calorie_deficit
            FROM food_goals WHERE user_id = %s
        """, (user.user_id,)).fetchone()
        base_goal = goals_row['calorie_goal'] if goals_row else 2000
        goal_mode = _normalize_goal_mode(
            goals_row['goal_mode'] if goals_row else None,
            goals_row['activity_adjustment'] if goals_row else True,
        )
        deficit = (goals_row['calorie_deficit'] or 0) if goals_row else 0

        day_goal = _day_goal(conn, user.user_id, base_goal, goal_mode, deficit, day)

        intake_row = conn.execute("""
            SELECT COALESCE(SUM(calories * servings), 0) AS kcal,
                   COUNT(*) AS entries
            FROM food_log WHERE user_id = %s AND log_date = %s
        """, (user.user_id, day)).fetchone()
        imported_today = NI.imported_by_day(conn, user.user_id, day, day).get(day, [])
        intake = round(float(intake_row['kcal'] or 0) + float(NI.totals(imported_today)['calories'] or 0))

        # The day's sessions. These are NOT added to anything — Oura's active
        # calories already contain them. They are here so a big active number
        # has a visible cause, and a rest day reads as a rest day.
        workouts = conn.execute("""
            SELECT mw.name, mw.duration_seconds, mw.calories, 'manual' AS source
            FROM manual_workouts mw
            WHERE mw.user_id = %s AND mw.start_time::date = %s::date
              AND mw.status = 'completed'
            UNION ALL
            SELECT COALESCE(ow.label, ow.activity), ow.duration, ow.calories, 'oura'
            FROM oura_workouts ow
            WHERE ow.user_id = %s AND ow.day = %s
        """, (user.user_id, day, user.user_id, day)).fetchall()

        total_burn = day_goal['total_calories']
        active = day_goal['active_calories']

        return {
            'date': day,
            'body': {
                'measured_on': body['measured_on'],
                'weight_kg': round(float(body['weight_kg']), 1) if body['weight_kg'] is not None else None,
                'lean_mass_kg': round(float(lean_mass), 1) if lean_mass is not None else None,
                'fat_ratio': round(float(body['fat_ratio']), 1) if body['fat_ratio'] is not None else None,
            },
            'bmr': {
                'formula': 'Katch-McArdle',
                'equation': f'{KATCH_MCARDLE_CONSTANT} + {KATCH_MCARDLE_PER_KG_LBM} x lean mass',
                'value': bmr,
                # Oura's total minus its active portion is the resting burn it
                # assumed. Comparing that with Katch-McArdle is the whole point
                # of showing both.
                'oura_implied_resting': (total_burn - active) if total_burn else None,
            },
            'burn': {
                'total_calories': total_burn,
                'active_calories': active,
                'resting_calories': (total_burn - active) if total_burn else None,
                'source': 'oura',
            },
            'goal': {
                'mode': goal_mode,
                'base_goal': base_goal,
                'calorie_deficit': deficit,
                'adjusted_calorie_goal': day_goal['adjusted_calorie_goal'],
                'floored': day_goal['floored'],
                # Deficit mode: the burn the goal was built on, and why
                # ('actual', 'so_far', 'typical' or 'none'; HUD-458).
                'planning_burn': day_goal['planning_burn'],
                'typical_burn': day_goal['typical_burn'],
                'burn_basis': day_goal['burn_basis'],
                'typical_days': day_goal['typical_days'],
                'min_deficit_goal': MIN_DEFICIT_GOAL,
                # Today in deficit mode with a typical figure, else null.
                'end_of_day_burn_estimate': day_goal['end_of_day_burn_estimate'],
                'end_of_day_goal_estimate': day_goal['end_of_day_goal_estimate'],
            },
            'intake': {
                'calories': intake,
                'entries': int(intake_row['entries'] or 0),
                # HUD-26: other apps' Apple Health nutrition is in `calories`.
                'imported_sources': [i['source_name'] for i in imported_today],
                'both_sources': bool(imported_today) and bool(intake_row['entries']),
                'remaining': day_goal['adjusted_calorie_goal'] - intake,
                # Against measured burn rather than against the target: the
                # deficit you actually ran today, not the one you programmed.
                'net_vs_burn': (intake - total_burn) if total_burn else None,
            },
            'workouts': [
                {
                    'name': w['name'] or 'Workout',
                    'source': w['source'],
                    'duration_seconds': w['duration_seconds'],
                    'calories': round(float(w['calories'])) if w['calories'] else None,
                }
                for w in workouts
            ],
        }


@router.get("/goals")
def get_food_goals(user: User = Depends(require_auth)):
    """Get user's food/nutrition goals, adjusted for today's activity if enabled.

    The response includes both percentages (the editable source of
    truth) and the derived gram targets (so existing dashboard /
    progress-bar consumers don't have to change). If the stored
    percentages disagree with the stored grams — possible right after
    the m043 backfill if the user's prior gram targets didn't sum to
    their calorie goal — we trust the stored grams as-is and let the
    UI surface the mismatch."""
    with get_db_context() as conn:
        result = conn.execute("""
            SELECT calorie_goal, protein_goal, carbs_goal, fat_goal, fiber_goal,
                   activity_adjustment, food_region,
                   protein_pct, carbs_pct, fat_pct,
                   goal_mode, calorie_deficit, alcohol_weekly_goal
            FROM food_goals WHERE user_id = %s
        """, (user.user_id,))
        row = result.fetchone()

        if row:
            calorie_goal = row['calorie_goal']
            # Backfilled percentages should always be present after
            # m043; the COALESCE is defence in depth for any row that
            # somehow predates it.
            protein_pct = float(row['protein_pct'] if row['protein_pct'] is not None
                                else (row['protein_goal'] * 4 / calorie_goal * 100 if calorie_goal else 30))
            carbs_pct = float(row['carbs_pct'] if row['carbs_pct'] is not None
                              else (row['carbs_goal'] * 4 / calorie_goal * 100 if calorie_goal else 50))
            fat_pct = float(row['fat_pct'] if row['fat_pct'] is not None
                            else (row['fat_goal'] * 9 / calorie_goal * 100 if calorie_goal else 20))
            goals = {
                'calorie_goal': calorie_goal,
                'protein_goal': row['protein_goal'],
                'carbs_goal': row['carbs_goal'],
                'fat_goal': row['fat_goal'],
                'fiber_goal': row['fiber_goal'],
                'protein_pct': round(protein_pct, 2),
                'carbs_pct': round(carbs_pct, 2),
                'fat_pct': round(fat_pct, 2),
                'activity_adjustment': row['activity_adjustment'],
                'goal_mode': _normalize_goal_mode(row['goal_mode'], row['activity_adjustment']),
                'calorie_deficit': row['calorie_deficit'] or 0,
                'alcohol_weekly_goal': (float(row['alcohol_weekly_goal'])
                                        if row['alcohol_weekly_goal'] is not None
                                        else DEFAULT_WEEKLY_ALCOHOL_GOAL),
                'food_region': row['food_region'] or 'US',
            }
        else:
            # Defaults: 30/50/20 against a 2000 kcal target gives the
            # same 150/250/45 split as the legacy default (within
            # rounding); we shift fat from 65g→44g so the three pcts
            # actually sum to 100. Existing users keep their values
            # via the m043 backfill — only brand-new users see this.
            goals = {
                'calorie_goal': 2000,
                'protein_goal': 150,
                'carbs_goal': 250,
                'fat_goal': 44,
                'fiber_goal': 30,
                'protein_pct': 30.0,
                'carbs_pct': 50.0,
                'fat_pct': 20.0,
                'alcohol_weekly_goal': DEFAULT_WEEKLY_ALCOHOL_GOAL,
                'activity_adjustment': True,
                'goal_mode': 'activity',
                'calorie_deficit': 0,
                'food_region': 'US',
            }

        # Top out protein at 2.2 g/kg of current body weight (#41).
        goals['protein_goal'], weight_kg = _read_protein_goal(
            conn, user.user_id, goals['protein_goal'])

        day_goal = _day_goal(
            conn, user.user_id, goals['calorie_goal'],
            goals['goal_mode'], goals['calorie_deficit'],
        )

        return {
            **goals,
            'adjusted_calorie_goal': day_goal['adjusted_calorie_goal'],
            'today_active_calories': day_goal['active_calories'],
            'today_total_calories': day_goal['total_calories'],
            'body_weight_kg': round(weight_kg, 1) if weight_kg else None,
            'max_protein_g_per_kg': MAX_PROTEIN_G_PER_KG,
            # The cap itself, in grams, so the goals page previews exactly what
            # the server will store rather than re-deriving it (HUD-128).
            'protein_cap_g': protein_cap_g(weight_kg),
            # Whether these are the person's own goals or the defaults above.
            # The dashboard's setup checklist asks; the numbers can't say.
            'is_set': row is not None,
        }


@router.put("/goals")
def update_food_goals(goals: FoodGoals, user: User = Depends(require_auth)):
    """Update user's food/nutrition goals. Macros are recomputed from
    `calorie_goal × pct` on every write — a calorie change always
    propagates to the gram targets."""
    macros = _derive_macros(goals.calorie_goal, goals.protein_pct,
                            goals.carbs_pct, goals.fat_pct)
    # goal_mode is the source of truth; keep activity_adjustment as a derived
    # mirror so older consumers reading the boolean still behave correctly.
    goal_mode = _normalize_goal_mode(goals.goal_mode, goals.activity_adjustment)
    activity_adjustment = goal_mode == 'activity'
    calorie_deficit = max(0, goals.calorie_deficit)
    with get_db_context() as conn:
        # Cap the stored protein target at 2.2 g/kg body weight (#41) so any
        # direct reader of the column (e.g. the MCP tools) sees the capped value.
        macros['protein_goal'] = _cap_protein_goal(
            macros['protein_goal'], _latest_weight_kg(conn, user.user_id)
        )
        conn.execute("""
            INSERT INTO food_goals (
                user_id, calorie_goal,
                protein_goal, carbs_goal, fat_goal, fiber_goal,
                protein_pct, carbs_pct, fat_pct,
                activity_adjustment, goal_mode, calorie_deficit,
                alcohol_weekly_goal, food_region, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (user_id) DO UPDATE SET
                calorie_goal = EXCLUDED.calorie_goal,
                protein_goal = EXCLUDED.protein_goal,
                carbs_goal = EXCLUDED.carbs_goal,
                fat_goal = EXCLUDED.fat_goal,
                fiber_goal = EXCLUDED.fiber_goal,
                protein_pct = EXCLUDED.protein_pct,
                carbs_pct = EXCLUDED.carbs_pct,
                fat_pct = EXCLUDED.fat_pct,
                activity_adjustment = EXCLUDED.activity_adjustment,
                goal_mode = EXCLUDED.goal_mode,
                calorie_deficit = EXCLUDED.calorie_deficit,
                alcohol_weekly_goal = EXCLUDED.alcohol_weekly_goal,
                food_region = EXCLUDED.food_region,
                updated_at = CURRENT_TIMESTAMP
        """, (
            user.user_id,
            goals.calorie_goal,
            macros['protein_goal'], macros['carbs_goal'], macros['fat_goal'],
            goals.fiber_goal,
            goals.protein_pct, goals.carbs_pct, goals.fat_pct,
            activity_adjustment, goal_mode, calorie_deficit,
            # Clamped at zero: a negative limit is not a goal. None is kept as
            # None so "unset" stays distinct from "zero drinks".
            (max(0.0, goals.alcohol_weekly_goal)
             if goals.alcohol_weekly_goal is not None else None),
            goals.food_region,
        ))
        conn.commit()

        day_goal = _day_goal(
            conn, user.user_id, goals.calorie_goal, goal_mode, calorie_deficit
        )

        return {
            'calorie_goal': goals.calorie_goal,
            **macros,
            'fiber_goal': goals.fiber_goal,
            'protein_pct': goals.protein_pct,
            'carbs_pct': goals.carbs_pct,
            'fat_pct': goals.fat_pct,
            'activity_adjustment': activity_adjustment,
            'goal_mode': goal_mode,
            'calorie_deficit': calorie_deficit,
            'alcohol_weekly_goal': (max(0.0, goals.alcohol_weekly_goal)
                                    if goals.alcohol_weekly_goal is not None
                                    else DEFAULT_WEEKLY_ALCOHOL_GOAL),
            'food_region': goals.food_region,
            'adjusted_calorie_goal': day_goal['adjusted_calorie_goal'],
            'today_active_calories': day_goal['active_calories'],
            'today_total_calories': day_goal['total_calories'],
        }
