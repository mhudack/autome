"""Generation of the whole-record insights layer.

DNA insights answer "what do your genes say". This answers "what does the
whole record say" — genome, labs, biometrics, training, food, sleep, mood,
habits, imaging, history, together — and is framed around living longer and
living better rather than around organ systems.

The design follows `dna_insights` deliberately, because the failure modes are
the same and that module has already been beaten into shape by them:

  * The model **synthesises, it does not invent**. It sees a compact context of
    real figures and must cite the domain and the numbers behind every claim.
    An insight citing a domain that wasn't in its context is dropped, not
    shown — the same discipline as resolving rsids back to the input set.
  * Model calls go to the tool-less extract path (HUD-136): no tools, one
    turn, our system prompt, the record fenced as data. The record holds
    diary text and other free text the person (or someone else) wrote, so
    the model reading it gets nothing it could be talked into using. This
    code gathers the data (build_orientation, build_context) and hands it
    over; the model no longer queries the database itself. A background
    job with progress in `life_insights_runs`, as before.
  * Confidence is clamped after the fact. A claim resting on a single
    measurement, or on a stream that has gone stale, cannot come back
    'established' however confident the prose sounds.

The one genuinely new problem here is **staleness**. The DNA never goes out of
date; a food log that stopped in March does. Every stream carries its last
date into the context and the prompt is told to treat silence as silence —
"you stopped logging" is a finding, "you eat nothing" is a fabrication.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import quote, unquote_plus, urlsplit, parse_qsl

from .protein_goal import cap_protein_goal, latest_weight_sql, weight_from_row
from .insight_run_errors import CANCELLED_PREFIX, SIGNIN_EXPIRED_MESSAGE, signin_expired

logger = logging.getLogger(__name__)

# Life domains, not organ systems. The frontend renders them in this order,
# which is roughly "how much of a life this moves".
DOMAINS: list[tuple[str, str]] = [
    ("longevity", "Longevity & Risk"),
    ("cardiometabolic", "Heart & Metabolic"),
    ("body-training", "Body & Training"),
    ("nutrition", "Nutrition"),
    ("sleep-recovery", "Sleep & Recovery"),
    ("mind", "Mind & Mood"),
    ("prevention", "Screening & Prevention"),
    ("routine", "Routines & Substances"),
    ("data-gaps", "What the Data Can't Say"),
]
DOMAIN_SLUGS = {slug for slug, _ in DOMAINS}

# The vocabulary the model may cite. Keys, not URLs — it cannot invent a
# destination, and an insight citing a key absent from its context is dropped.
DATA_REFS: dict[str, tuple[str, str]] = {
    "blood_tests": ("Labs", "/blood"),
    "body_comp": ("Body comp", "/scales"),
    "blood_pressure": ("Blood pressure", "/oura"),
    "biometrics": ("Biometrics", "/oura"),
    "sleep": ("Sleep", "/oura"),
    "food_log": ("Food log", "/food"),
    "goals": ("Goals", "/goals"),
    "mood": ("Mood", "/mood"),
    "supplements": ("Supplements", "/supplements"),
    "habits": ("Habits", "/habits"),
    "workouts": ("Workouts", "/workouts"),
    "imaging": ("Imaging", "/imaging"),
    "dna": ("DNA", "/dna"),
    "polygenic": ("Polygenic risk", "/dna?tab=scores"),
    "biological_age": ("Biological age", "/biological-age"),
    "medical_history": ("Health history", "/health-history"),
    "diary": ("Diary", "/wiki"),
    "actions": ("Actions", "/actions"),
}

CONFIDENCE_RANK = {"established": 0, "likely": 1, "preliminary": 2}
LEVERAGE_RANK = {"high": 0, "normal": 1, "low": 2}

# Deterministic, opaque per-finding key for life_insight_state (HUD-539).
# Normalized so minor whitespace/case drift across overnight regenerations
# preserves pins/dismissals without storing raw health or APOE text in state.
_LIFE_KEY_PREFIX = "life:"
LIFE_INSIGHT_KEY_RE = re.compile(r"^life:[a-f0-9]{16}$")
_CORR_KEY_RE = re.compile(r"^[a-f0-9]{12,16}$")
DISMISSED_CONTEXT_LIMIT = 40


def life_insight_key(title: str) -> str:
    """Deterministic, opaque `life:<16-hex>` key derived from normalized title."""
    normalized = re.sub(r"\s+", " ", (title or "").strip().lower())
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"{_LIFE_KEY_PREFIX}{digest}"


def _is_postgres_conn(conn) -> bool:
    raw = getattr(conn, "_conn", conn)
    return any(cls.__module__.startswith("psycopg2") for cls in type(raw).__mro__)


def _safe_query_rows(conn, sql: str, params: list[Any], sp_name: str) -> list[Any]:
    """Run a read-only optional query under a PG savepoint so missing tables
    or columns in partial test schemas never abort an active PG transaction."""
    use_sp = _is_postgres_conn(conn)
    if use_sp:
        conn.execute(f"SAVEPOINT {sp_name}")
    try:
        rows = conn.execute(sql, params).fetchall() or []
        if use_sp:
            conn.execute(f"RELEASE SAVEPOINT {sp_name}")
        return rows
    except Exception as e:
        if use_sp:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            except Exception:
                pass
        logger.debug("life_insights: optional query %s failed: %s", sp_name, type(e).__name__)
        return []


def _load_dismissed_findings(
    conn,
    user_id: Any,
    *,
    apoe_hidden: bool,
    dismissed_correlations: Optional[list[dict[str, Any]]] = None,
    limit: int = DISMISSED_CONTEXT_LIMIT,
) -> list[dict[str, str]]:
    """Load bounded, user-scoped, APOE-safe dismissed findings so `_PLAN_PROMPT`
    avoids repeating findings the user has already dismissed.

    Combines dismissed life insight keys from `life_insight_state` (annotated
    with APOE-filtered titles from `life_insights` / `life_insights_history`
    when available) and dismissed correlation keys from `compute_correlations`
    and `user_preferences` (`correlations.dismissed`).
    """
    from .disclosure import PROVENANCE, generated_hidden, mentions_apoe

    out: list[dict[str, str]] = []

    # 1. Dismissed life insights from life_insight_state.
    life_state_rows = _safe_query_rows(
        conn,
        "SELECT insight_key FROM life_insight_state "
        "WHERE user_id = ? AND dismissed = TRUE "
        "ORDER BY updated_at DESC LIMIT ?",
        [user_id, limit],
        "life_dismissed_state",
    )
    dismissed_life_keys: list[str] = []
    seen_life: set[str] = set()
    for r in life_state_rows:
        k = r["insight_key"]
        if isinstance(k, str) and LIFE_INSIGHT_KEY_RE.fullmatch(k) and k not in seen_life:
            seen_life.add(k)
            dismissed_life_keys.append(k)

    if dismissed_life_keys:
        key_set = set(dismissed_life_keys)
        key_to_title: dict[str, str] = {}
        apoe_blocked: set[str] = set()

        cur_rows = _safe_query_rows(
            conn,
            "SELECT title, verdict, body, action, evidence, apoe_disclosure_at_generation "
            "FROM life_insights WHERE user_id = ?",
            [user_id],
            "life_dismissed_cur",
        )
        for r in cur_rows:
            d = dict(r)
            title = (d.get("title") or "").strip()
            if not title:
                continue
            k = life_insight_key(title)
            if k not in key_set:
                continue
            if apoe_hidden and mentions_apoe(
                d.get("title"), d.get("verdict"), d.get("body"), d.get("action"), d.get("evidence"),
                generated_hidden=generated_hidden(d.get(PROVENANCE)),
            ):
                apoe_blocked.add(k)
                continue
            key_to_title.setdefault(k, title[:160])

        hist_rows = _safe_query_rows(
            conn,
            "SELECT title, verdict, body, action, evidence "
            "FROM life_insights_history WHERE user_id = ? "
            "ORDER BY run_at DESC LIMIT 60",
            [user_id],
            "life_dismissed_hist",
        )
        for r in hist_rows:
            d = dict(r)
            title = (d.get("title") or "").strip()
            if not title:
                continue
            k = life_insight_key(title)
            if k not in key_set or k in apoe_blocked:
                continue
            if apoe_hidden and mentions_apoe(
                d.get("title"), d.get("verdict"), d.get("body"), d.get("action"), d.get("evidence"),
            ):
                apoe_blocked.add(k)
                key_to_title.pop(k, None)
                continue
            key_to_title.setdefault(k, title[:160])

        for k in dismissed_life_keys:
            if len(out) >= limit:
                break
            if k in apoe_blocked:
                continue
            entry: dict[str, str] = {"source": "life", "key": k}
            if k in key_to_title:
                entry["title"] = key_to_title[k]
            out.append(entry)

    # 2. Dismissed correlations (from compute_correlations + user_preferences).
    seen_corr: set[str] = set()
    for f in dismissed_correlations or []:
        if len(out) >= limit:
            break
        if not isinstance(f, dict):
            continue
        ck = f.get("key")
        if not isinstance(ck, str) or not _CORR_KEY_RE.fullmatch(ck) or ck in seen_corr:
            continue
        headline = str(f.get("headline") or "").strip()
        if apoe_hidden and mentions_apoe(
            headline, f.get("summary"), f.get("exposure"), f.get("outcome"), f.get("effect_label"),
        ):
            continue
        seen_corr.add(ck)
        entry = {"source": "correlation", "key": ck}
        if headline:
            entry["headline"] = headline[:160]
        out.append(entry)

    if len(out) < limit:
        pref_rows = _safe_query_rows(
            conn,
            "SELECT value FROM user_preferences WHERE user_id = ? AND key = 'correlations.dismissed'",
            [user_id],
            "life_dismissed_corr_prefs",
        )
        for r in pref_rows:
            val = r["value"]
            if isinstance(val, str):
                try:
                    val = json.loads(val)
                except Exception:
                    continue
            if not isinstance(val, list):
                continue
            for ck in val:
                if len(out) >= limit:
                    break
                if isinstance(ck, str) and _CORR_KEY_RE.fullmatch(ck) and ck not in seen_corr:
                    seen_corr.add(ck)
                    out.append({"source": "correlation", "key": ck})

    return out[:limit]

# A stream quieter than this is reported as stale rather than as zero.
STALE_DAYS = 21

# A run whose row hasn't moved in this long is not running. The job lives in
# a thread inside uvicorn, and a deploy restarts the machine — so an
# interrupted generation leaves a row saying 'generating' that nothing will
# ever finish. Without this the page shows a progress bar forever and the
# Regenerate button stays disabled, with no way back except a hand-written
# UPDATE. Every _set_run touches updated_at, so silence here means death.
RUN_STALE_SECONDS = 600

# Findings written per call. Small enough that the bar moves several times and
# a failed batch costs a few findings rather than the run; large enough that
# the context isn't re-sent once per insight.
WRITE_BATCH = 4


def _stream_freshness(conn, user_id: str) -> dict[str, Any]:
    """Last-seen date per stream, so silence can be read as silence.

    Without this the generator will confidently tell you that you have not
    trained since March, when what actually happened in March is that the
    Strong export stopped and the manual logger took over.
    """
    streams = {
        "food_log": ("SELECT MAX(log_date)::text FROM food_log WHERE user_id = ?", None),
        "workouts_manual": ("SELECT MAX(start_time)::text FROM manual_workouts WHERE user_id = ? AND COALESCE(status, '') <> 'planned'", None),
        "workouts_oura": ("SELECT MAX(day)::text FROM oura_workouts WHERE user_id = ?", None),
        "sleep": ("SELECT MAX(day)::text FROM oura_daily_sleep WHERE user_id = ?", None),
        "body_comp": ("SELECT MAX(date)::text FROM withings_measurements WHERE user_id = ? AND COALESCE(is_outlier, FALSE) = FALSE", None),
        "blood_tests": ("SELECT MAX(test_date)::text FROM blood_test_reports WHERE user_id = ?", None),
        "habits": ("SELECT MAX(hc.completion_date)::text FROM habit_completions hc "
                   "JOIN habits h ON h.id = hc.habit_id WHERE h.user_id = ?", None),
        # Daily notes live in wiki blocks. Ignore the frozen legacy table.
        "diary": ("SELECT MAX(p.title) FROM wiki_pages p "
                  "JOIN wiki_blocks b ON b.page_id = p.id "
                  "WHERE p.user_id = ? AND p.is_daily = TRUE "
                  "AND LENGTH(TRIM(b.content)) > 0", None),
        "mood_phq9": ("SELECT MAX(response_date)::text FROM mood_phq9_responses WHERE user_id = ?", None),
    }
    out: dict[str, Any] = {}
    for name, (sql, _) in streams.items():
        try:
            row = conn.execute(sql, [user_id]).fetchone()
            last = row[0] if row else None
        except Exception as e:                      # a table that isn't there yet
            logger.debug("life_insights: freshness probe %s failed: %s", name, e)
            continue
        if last:
            out[name] = last
    return out


def _gather_training(conn, user_id: str) -> dict[str, Any]:
    """Training load and its direction, not a list of sessions."""
    out: dict[str, Any] = {}
    row = conn.execute("""
        SELECT COUNT(*) AS sessions,
               ROUND(AVG(duration_seconds) / 60.0) AS avg_minutes
        FROM manual_workouts
        WHERE user_id = ? AND status = 'completed'
          AND start_time::date >= CURRENT_DATE - 90
    """, [user_id]).fetchone()
    if row and row["sessions"]:
        out["strength_90d"] = {"sessions": row["sessions"],
                               "avg_minutes": float(row["avg_minutes"] or 0)}

    # Volume per month, so a trend is visible rather than a single number.
    rows = conn.execute("""
        SELECT to_char(mw.start_time::date, 'YYYY-MM') AS month,
               ROUND(SUM(ms.weight_kg * ms.reps)) AS volume_kg,
               COUNT(DISTINCT mw.id) AS sessions
        FROM manual_workouts mw
        JOIN manual_sets ms ON ms.workout_id = mw.id
        WHERE mw.user_id = ? AND mw.status = 'completed'
          AND ms.set_type = 'working'
          AND mw.start_time::date >= CURRENT_DATE - 210
        GROUP BY 1 ORDER BY 1
    """, [user_id]).fetchall()
    if rows:
        out["strength_volume_by_month"] = [
            {"month": r["month"], "volume_kg": float(r["volume_kg"] or 0),
             "sessions": r["sessions"]} for r in rows
        ]

    # Cardio/other, excluding the ambient activities Oura counts as workouts.
    rows = conn.execute("""
        SELECT activity, COUNT(*) AS n, ROUND((SUM(duration) / 3600.0)::numeric, 1) AS hours
        FROM oura_workouts
        WHERE user_id = ? AND day::date >= CURRENT_DATE - 90
          AND activity NOT IN ('walking', 'houseWork', 'yardwork')
        GROUP BY 1 ORDER BY 2 DESC LIMIT 10
    """, [user_id]).fetchall()
    if rows:
        out["activities_90d"] = [
            {"activity": r["activity"], "sessions": r["n"], "hours": float(r["hours"] or 0)}
            for r in rows
        ]

    # Lift progression, with enough around it to tell progress from absence.
    # Comparing MAX(weight) across two windows called Lat Pulldown a
    # regression — 80kg in May against 65kg in June — when what actually
    # happened is that it was a single top set, done six times in June and not
    # at all since. A max is the heaviest thing attempted, not a capacity, and
    # an exercise that stopped being done looks identical to one that got
    # weaker unless you can see the set counts and the last date.
    rows = conn.execute("""
        SELECT ms.exercise_name,
               MAX(ms.weight_kg) FILTER (WHERE mw.start_time::date >= CURRENT_DATE - 60) AS recent_max,
               ROUND(AVG(ms.weight_kg) FILTER (WHERE mw.start_time::date >= CURRENT_DATE - 60)::numeric, 1) AS recent_avg,
               COUNT(*) FILTER (WHERE mw.start_time::date >= CURRENT_DATE - 60) AS recent_sets,
               MAX(ms.weight_kg) FILTER (WHERE mw.start_time::date <  CURRENT_DATE - 60
                                          AND mw.start_time::date >= CURRENT_DATE - 180) AS prior_max,
               ROUND(AVG(ms.weight_kg) FILTER (WHERE mw.start_time::date <  CURRENT_DATE - 60
                                          AND mw.start_time::date >= CURRENT_DATE - 180)::numeric, 1) AS prior_avg,
               COUNT(*) FILTER (WHERE mw.start_time::date <  CURRENT_DATE - 60
                                 AND mw.start_time::date >= CURRENT_DATE - 180) AS prior_sets,
               MAX(mw.start_time)::date::text AS last_performed
        FROM manual_sets ms
        JOIN manual_workouts mw ON mw.id = ms.workout_id
        WHERE ms.user_id = ? AND ms.set_type = 'working' AND ms.weight_kg IS NOT NULL
          AND COALESCE(mw.status, '') <> 'planned'
        GROUP BY 1
        HAVING COUNT(*) >= 3
        ORDER BY COALESCE(MAX(ms.weight_kg) FILTER (
                     WHERE mw.start_time::date >= CURRENT_DATE - 60), 0) DESC
        LIMIT 10
    """, [user_id]).fetchall()
    if rows:
        out["lift_progression"] = [
            {"exercise": r["exercise_name"],
             "last_performed": r["last_performed"],
             "recent_60d": {"max_kg": float(r["recent_max"]) if r["recent_max"] else None,
                            "avg_kg": float(r["recent_avg"]) if r["recent_avg"] else None,
                            "working_sets": r["recent_sets"]},
             "prior_120d": {"max_kg": float(r["prior_max"]) if r["prior_max"] else None,
                            "avg_kg": float(r["prior_avg"]) if r["prior_avg"] else None,
                            "working_sets": r["prior_sets"]}}
            for r in rows
        ]
        out["lift_progression_caveat"] = (
            "A max is the heaviest set attempted in a window, not a capacity. "
            "Compare set counts and last_performed before calling anything a "
            "regression: an exercise that stopped being programmed, or was done "
            "twice instead of nine times, will show a lower max without anyone "
            "getting weaker. Only call it a regression when the sets are "
            "comparable and the average working weight moved too."
        )

    return out


def _latest_weight_kg(conn, user_id: str) -> Optional[float]:
    """Most recent plausible weight, or None, including when the lookup fails.

    Under a savepoint: a failed statement aborts a Postgres transaction, and
    every gatherer after this one shares it. A missing weight only means the
    protein goal goes uncapped, which is not worth the nutrition section, let
    alone the rest of the run."""
    conn.execute("SAVEPOINT protein_cap_weight")
    try:
        row = conn.execute(latest_weight_sql("?"), [user_id]).fetchone()
        conn.execute("RELEASE SAVEPOINT protein_cap_weight")
    except Exception as e:
        conn.execute("ROLLBACK TO SAVEPOINT protein_cap_weight")
        # The type only: a driver message can quote the row it choked on.
        logger.warning("life_insights: weight lookup for the protein cap failed (%s)",
                       type(e).__name__)
        return None
    return weight_from_row(row)


def _gather_nutrition(conn, user_id: str) -> dict[str, Any]:
    """What the food log says, at the resolution a decision needs."""
    out: dict[str, Any] = {}
    row = conn.execute("""
        SELECT COUNT(DISTINCT log_date) AS days_logged,
               ROUND(AVG(daily_cals)) AS avg_calories,
               ROUND(AVG(daily_protein)) AS avg_protein_g,
               ROUND(AVG(daily_fiber)) AS avg_fiber_g,
               ROUND(AVG(daily_alcohol)::numeric, 1) AS avg_alcohol_drinks
        FROM (
            SELECT log_date,
                   SUM(calories) AS daily_cals, SUM(protein) AS daily_protein,
                   SUM(fiber) AS daily_fiber, SUM(alcohol_drinks) AS daily_alcohol
            FROM food_log
            WHERE user_id = ? AND log_date >= CURRENT_DATE - 60
            GROUP BY log_date
        ) d
    """, [user_id]).fetchone()
    if row and row["days_logged"]:
        food_60d: dict[str, Any] = {
            "window_days": 60,
            "days_logged": row["days_logged"],
            "avg_calories": float(row["avg_calories"] or 0),
            "avg_protein_g": float(row["avg_protein_g"] or 0),
            "avg_fiber_g": float(row["avg_fiber_g"] or 0),
            "avg_alcohol_drinks_per_logged_day": float(row["avg_alcohol_drinks"] or 0),
            "note": (
                "60-day averages over days with any entry — always state the "
                "60-day window. Compare avg_calories against avg_total_burn_kcal "
                "as well as calorie_goal: intake above a calorie goal is still "
                "a calorie deficit when total daily burn is higher. The food "
                "log tracks total fat, NOT saturated fat."
            ),
        }
        try:
            burn = conn.execute("""
                SELECT ROUND(AVG(total_calories)) AS avg_burn
                FROM oura_daily_activity
                WHERE user_id = ? AND day::date >= CURRENT_DATE - 60
                  AND total_calories IS NOT NULL AND total_calories > 0
            """, [user_id]).fetchone()
            if burn and burn["avg_burn"]:
                avg_burn = float(burn["avg_burn"])
                food_60d["avg_total_burn_kcal"] = avg_burn
                food_60d["estimated_daily_balance_kcal"] = round(
                    food_60d["avg_calories"] - avg_burn)
        except Exception as e:
            logger.debug("life_insights: 60d burn lookup failed: %s", e)
        out["food_60d"] = food_60d

    # Caffeine and alcohol need their own coverage, not a shared window.
    # Use logged days for each field to avoid diluting recently added metrics.
    for field, unit in (("caffeine", "mg"), ("alcohol_drinks", "units")):
        row = conn.execute(f"""
            SELECT MIN(log_date)::text AS first_day,
                   COUNT(*) AS days_with_data,
                   ROUND(AVG(total)::numeric, 1) AS avg_per_day,
                   MAX(log_date)::text AS last_day
            FROM (
                SELECT log_date, SUM({field}) AS total
                FROM food_log
                WHERE user_id = ? AND {field} IS NOT NULL AND {field} > 0
                GROUP BY log_date
            ) d
        """, [user_id]).fetchone()
        if not row or not row["days_with_data"]:
            continue
        entry = {
            "first_recorded": row["first_day"],
            "last_recorded": row["last_day"],
            "days_with_data": row["days_with_data"],
            f"avg_{unit}_per_day_recorded": float(row["avg_per_day"] or 0),
            "averaged_over": "days where a value was recorded, not calendar days",
        }
        if row["days_with_data"] < 14:
            entry["caution"] = (
                f"only {row['days_with_data']} days of data, starting "
                f"{row['first_day']} — too little to average or trend; say when "
                f"logging started rather than quoting a rate"
            )
        out.setdefault("intake", {})[field.replace("_units", "")] = entry

    row = conn.execute("""
        SELECT COUNT(*) AS days_logged,
               COUNT(*) FILTER (WHERE daily_alcohol > 0) AS days_with_alcohol,
               COUNT(*) FILTER (WHERE daily_alcohol = 0) AS days_without_alcohol,
               ROUND(AVG(daily_alcohol) FILTER (WHERE daily_alcohol > 0)::numeric, 1)
                   AS avg_units_on_drinking_days
        FROM (
            SELECT log_date, COALESCE(SUM(alcohol_drinks), 0) AS daily_alcohol
            FROM food_log
            WHERE user_id = ? AND log_date >= CURRENT_DATE - 30
            GROUP BY log_date
        ) d
    """, [user_id]).fetchone()
    if row and row["days_logged"]:
        out["alcohol_30d"] = {
            "food_days_logged": row["days_logged"],
            "days_with_alcohol": row["days_with_alcohol"],
            "days_without_alcohol": row["days_without_alcohol"],
            "avg_units_on_drinking_days": (
                float(row["avg_units_on_drinking_days"])
                if row["avg_units_on_drinking_days"] is not None else 0.0
            ),
            "note": (
                "Direct alcohol entries in the food log over the last 30 days. "
                "Use this — not unticked 'No Alcohol' habit checkboxes — to "
                "estimate how many days had alcohol vs. were alcohol-free."
            ),
        }

    row = conn.execute("""
        SELECT calorie_goal, protein_goal, carbs_goal, fat_goal, fiber_goal
        FROM food_goals WHERE user_id = ?
    """, [user_id]).fetchone()
    if row:
        out["goals"] = {k: (float(row[k]) if row[k] is not None else None)
                        for k in ("calorie_goal", "protein_goal", "carbs_goal",
                                  "fat_goal", "fiber_goal")}
        # The same 2.2 g/kg cap every other reader applies (#41, HUD-128), so
        # an insight never measures intake against a target the app doesn't show.
        out["goals"]["protein_goal"] = cap_protein_goal(
            out["goals"]["protein_goal"], _latest_weight_kg(conn, user_id))
    return out


def _gather_mind(conn, user_id: str) -> dict[str, Any]:
    """Validated instruments only. A mood diary is not a PHQ-9."""
    out: dict[str, Any] = {}
    for table, key, ceiling in (("mood_phq9_responses", "phq9", 27),
                                ("mood_gad7_responses", "gad7", 21)):
        try:
            rows = conn.execute(f"""
                SELECT response_date::text AS d, total_score
                FROM {table} WHERE user_id = ?
                ORDER BY response_date DESC LIMIT 6
            """, [user_id]).fetchall()
        except Exception:
            continue
        if rows:
            out[key] = {
                "scale_max": ceiling,
                "history": [{"date": r["d"], "score": r["total_score"]} for r in rows],
            }

    # Daily notes live as outliner blocks under a wiki page titled with the
    # date; the page's own `content` column is empty for every one of them.
    rows = conn.execute("""
        SELECT p.title AS d,
               LEFT(string_agg(b.content, E'\n' ORDER BY b.position), 700) AS excerpt
        FROM wiki_pages p
        JOIN wiki_blocks b ON b.page_id = p.id
        WHERE p.user_id = ? AND p.is_daily = TRUE
          AND LENGTH(TRIM(b.content)) > 0
        GROUP BY p.title
        ORDER BY p.title DESC
        LIMIT 14
    """, [user_id]).fetchall()
    if rows:
        out["diary_recent"] = [{"date": r["d"], "excerpt": r["excerpt"]} for r in rows]
        out["diary_caveat"] = (
            "Diary notes are often written in the morning about the previous "
            "evening ('last night', 'yesterday'). Check the wording before "
            "attributing an evening's drinking, smoking, or sleep to the "
            "note's date rather than the day before."
        )
    return out


def _gather_routine(conn, user_id: str) -> dict[str, Any]:
    """Habit adherence — the thing most likely to explain a trend."""
    out: dict[str, Any] = {}
    # HUD-435: nothing from Habits while the person has it switched off.
    from .habits_pref import habits_off
    if habits_off(conn, user_id):
        return out
    rows = conn.execute("""
        SELECT h.name,
               COUNT(hc.id) FILTER (WHERE hc.completion_date >= CURRENT_DATE - 30) AS last_30,
               COUNT(hc.id) FILTER (WHERE hc.completion_date >= CURRENT_DATE - 90
                                     AND hc.completion_date < CURRENT_DATE - 30) AS prior_60
        FROM habits h
        LEFT JOIN habit_completions hc ON hc.habit_id = h.id
        WHERE h.user_id = ? AND h.archived_at IS NULL
        GROUP BY h.id, h.name ORDER BY h.position
    """, [user_id]).fetchall()
    if rows:
        out["habits"] = [
            {"habit": r["name"], "completions_30d": r["last_30"],
             "completions_prior_60d": r["prior_60"]} for r in rows
        ]
        active = conn.execute("""
            SELECT COUNT(DISTINCT hc.completion_date) AS days_30
            FROM habit_completions hc
            JOIN habits h ON h.id = hc.habit_id
            WHERE h.user_id = ? AND h.archived_at IS NULL
              AND hc.completion_date >= CURRENT_DATE - 30
        """, [user_id]).fetchone()
        if active:
            out["habit_days_tracked_30d"] = active["days_30"]
        out["habits_caveat"] = (
            "Habit ticks are manual opt-in check-ins. An unticked day on a "
            "'No X' habit (such as 'No Alcohol' or 'No Nicotine') means the "
            "box was not checked — NEVER assume the person drank or used "
            "nicotine on every unticked day. Cross-check against "
            "nutrition.alcohol_30d before quoting how many days were "
            "alcohol-free."
        )
    return out


def _gather_scores(conn, user_id: str) -> dict[str, Any]:
    """Composite scores that already exist — don't recompute, just cite."""
    out: dict[str, Any] = {}
    row = conn.execute("""
        SELECT as_of_date::text AS d, phenoage, chronological_age, delta, confidence
        FROM phenoage_results WHERE user_id = ?
        ORDER BY as_of_date DESC LIMIT 1
    """, [user_id]).fetchone()
    if row:
        out["biological_age"] = {
            "as_of": row["d"], "phenoage": float(row["phenoage"]),
            "chronological": float(row["chronological_age"]),
            "delta_years": float(row["delta"]), "confidence": row["confidence"],
        }

    rows = conn.execute("""
        SELECT status, COUNT(*) AS n FROM health_actions
        WHERE user_id = ? GROUP BY status
    """, [user_id]).fetchall()
    if rows:
        out["actions"] = {r["status"]: r["n"] for r in rows}
        open_rows = conn.execute("""
            SELECT title, priority, domain FROM health_actions
            WHERE user_id = ? AND status = 'open'
            ORDER BY (priority = 'high') DESC, id LIMIT 12
        """, [user_id]).fetchall()
        out["actions_open"] = [
            {"title": r["title"], "priority": r["priority"], "domain": r["domain"]}
            for r in open_rows
        ]
    return out


def _gather_trends(conn, user_id: str) -> dict[str, Any]:
    """Direction of travel. A single reading is a fact; a slope is a finding."""
    out: dict[str, Any] = {}
    rows = conn.execute("""
        SELECT to_char(date::date, 'YYYY-MM') AS month,
               COUNT(*) AS readings,
               ROUND(AVG(weight)::numeric, 2) AS weight_kg,
               ROUND(AVG(fat_ratio)::numeric, 2) AS fat_pct,
               ROUND(AVG(fat_mass)::numeric, 2) AS fat_kg,
               ROUND(AVG(muscle_mass)::numeric, 2) AS muscle_kg
        FROM withings_measurements
        WHERE user_id = ? AND date::date >= CURRENT_DATE - 365
          AND COALESCE(is_outlier, FALSE) = FALSE
        GROUP BY 1 ORDER BY 1
    """, [user_id]).fetchall()
    if rows:
        # Include both masses so changes can be attributed directly.
        out["body_by_month"] = [
            {"month": r["month"], "readings": r["readings"],
             "weight_kg": float(r["weight_kg"]) if r["weight_kg"] else None,
             "fat_pct": float(r["fat_pct"]) if r["fat_pct"] else None,
             "fat_kg": float(r["fat_kg"]) if r["fat_kg"] else None,
             "muscle_kg": float(r["muscle_kg"]) if r["muscle_kg"] else None}
            for r in rows
        ]
        out["body_composition_caveat"] = (
            "Withings estimates composition from bioimpedance, which moves with "
            "hydration and time of day. Monthly means cancel noise but not bias: "
            "sub-kilo changes in fat or muscle are at the limit of what the "
            "instrument distinguishes. Report direction, not decimals, and never "
            "call a change in fat percentage a change in fat mass — at a rising "
            "weight the ratio can climb while fat mass barely moves."
        )

    rows = conn.execute("""
        SELECT to_char(s.day::date, 'YYYY-MM') AS month,
               COUNT(*) AS nights,
               ROUND(AVG(s.score)) AS sleep_score,
               ROUND(AVG(r.score)) AS readiness_score,
               ROUND(AVG(ss.total_sleep_duration) / 3600.0, 2) AS hours_asleep,
               ROUND(AVG(ss.awake_time) / 60.0) AS awake_minutes,
               ROUND(AVG(ss.sleep_efficiency)) AS efficiency
        FROM oura_daily_sleep s
        LEFT JOIN oura_daily_readiness r ON r.day = s.day AND r.user_id = s.user_id
        -- Exclude naps and fragments from overnight duration.
        LEFT JOIN oura_sleep_sessions ss ON ss.day = s.day
              AND ss.user_id = s.user_id AND ss.type = 'long_sleep'
        WHERE s.user_id = ? AND s.day::date >= CURRENT_DATE - 365
        GROUP BY 1 ORDER BY 1
    """, [user_id]).fetchall()
    if rows:
        # Scores alone can't be weighed against a diary entry saying "up at
        # 3am" — a score is a composite, and the argument is about the nights
        # underneath it. Hours asleep, time awake and efficiency are the
        # measured quantities a written account can actually be checked against.
        out["oura_by_month"] = [
            {"month": r["month"], "nights": r["nights"],
             "sleep_score": float(r["sleep_score"]) if r["sleep_score"] else None,
             "readiness_score": float(r["readiness_score"]) if r["readiness_score"] else None,
             "hours_asleep": float(r["hours_asleep"]) if r["hours_asleep"] else None,
             "awake_minutes": float(r["awake_minutes"]) if r["awake_minutes"] else None,
             "efficiency_pct": float(r["efficiency"]) if r["efficiency"] else None}
            for r in rows
        ]

    # Biomarkers with more than one measurement — the only ones that can move.
    # Rows stored as printed (unresolved, HUD-28) are left out: their unit
    # doesn't say what scale they're on, so they'd join a series by name only.
    rows = conn.execute("""
        SELECT res.biomarker_name, res.value, res.unit, rep.test_date::text AS d
        FROM blood_test_results res
        JOIN blood_test_reports rep ON rep.id = res.report_id
        WHERE rep.user_id = ? AND res.unresolved IS NULL
          AND res.biomarker_name IN (
              SELECT r2.biomarker_name FROM blood_test_results r2
              JOIN blood_test_reports p2 ON p2.id = r2.report_id
              WHERE p2.user_id = ? AND r2.unresolved IS NULL
              GROUP BY r2.biomarker_name HAVING COUNT(DISTINCT p2.test_date) > 1
          )
        ORDER BY res.biomarker_name, rep.test_date
    """, [user_id, user_id]).fetchall()
    if rows:
        series: dict[str, list] = {}
        for r in rows:
            series.setdefault(r["biomarker_name"], []).append(
                {"date": r["d"], "value": float(r["value"]) if r["value"] is not None else None,
                 "unit": r["unit"]})
        out["biomarker_series"] = series
    return out


def build_orientation(conn, user_id: str, apoe_value: Optional[str] = None) -> dict[str, Any]:
    """A map, not the territory.

    What exists, how much of it, and how current — enough to know where to
    look and what is worth asking. The figures sit beside it, from
    build_context; since HUD-136 the model cannot query, and every figure
    it cites is looked up again at the path it names.
    """
    out: dict[str, Any] = {
        "user_id": user_id,
        "today": conn.execute("SELECT CURRENT_DATE::text").fetchone()[0],
    }

    streams = [
        ("oura_daily_sleep", "day"), ("oura_daily_readiness", "day"),
        ("oura_daily_activity", "day"), ("oura_sleep_sessions", "day"),
        ("oura_workouts", "day"), ("withings_measurements", "date"),
        ("withings_blood_pressure", "date"), ("food_log", "log_date"),
        ("manual_workouts", "start_time"), ("strong_workouts", "date"),
        ("blood_test_reports", "test_date"), ("imaging_studies", "study_date"),
        ("mood_phq9_responses", "response_date"),
        ("mood_gad7_responses", "response_date"),
    ]
    coverage: dict[str, Any] = {}
    for table, datecol in streams:
        extra_where = (
            " AND COALESCE(is_outlier, FALSE) = FALSE"
            if table == "withings_measurements"
            else ""
        )
        try:
            row = conn.execute(
                f"SELECT COUNT(*) AS n, MIN({datecol})::text AS first, "
                f"MAX({datecol})::text AS last FROM {table} WHERE user_id = ?{extra_where}",
                [user_id]).fetchone()
        except Exception as e:
            logger.debug("orientation: %s unavailable: %s", table, e)
            continue
        if row and row["n"]:
            coverage[table] = {"rows": row["n"], "first": row["first"],
                               "last": row["last"]}

    # The diary and habits need their own shape; both are joins.
    try:
        row = conn.execute("""
            SELECT COUNT(DISTINCT p.title) AS n, MIN(p.title) AS first,
                   MAX(p.title) AS last
            FROM wiki_pages p JOIN wiki_blocks b ON b.page_id = p.id
            WHERE p.user_id = ? AND p.is_daily AND LENGTH(TRIM(b.content)) > 0
        """, [user_id]).fetchone()
        if row and row["n"]:
            coverage["diary (wiki_pages + wiki_blocks)"] = {
                "pages_with_text": row["n"], "first": row["first"],
                "last": row["last"]}
    except Exception as e:
        logger.debug("orientation: diary probe failed: %s", e)

    from .habits_pref import habits_off
    try:
        rows = [] if habits_off(conn, user_id) else conn.execute("""
            SELECT h.name, COUNT(hc.id) AS ticks, MAX(hc.completion_date)::text AS last
            FROM habits h LEFT JOIN habit_completions hc ON hc.habit_id = h.id
            WHERE h.user_id = ? AND h.archived_at IS NULL
            GROUP BY h.id, h.name ORDER BY h.position
        """, [user_id]).fetchall()
        if rows:
            out["habits_tracked"] = [
                {"name": r["name"], "completions": r["ticks"], "last": r["last"]}
                for r in rows
            ]
    except Exception as e:
        logger.debug("orientation: habits probe failed: %s", e)

    out["coverage"] = coverage

    # Standing facts that shape what is worth asking, and that no query would
    # think to go looking for.
    for key, sql in (
        ("conditions",
         "SELECT condition, status, diagnosed_year FROM personal_medical_history "
         "WHERE user_id = ? ORDER BY diagnosed_year"),
        ("family_history",
         "SELECT relation, condition, age_of_onset FROM family_medical_history "
         "WHERE user_id = ?"),
    ):
        try:
            rows = conn.execute(sql, [user_id]).fetchall()
            if rows:
                out[key] = [dict(r) for r in rows]
        except Exception as e:
            logger.debug("orientation: %s failed: %s", key, e)

    try:
        rows = conn.execute("""
            SELECT domain, title, verdict, confidence, apoe_disclosure_at_generation FROM dna_insights
            WHERE user_id = ? AND confidence IN ('established', 'likely')
            ORDER BY rank DESC LIMIT 40
        """, [user_id]).fetchall()
        from .disclosure import apoe_disclosure, drop_apoe_insights
        # The run's one reading of the preference when it passes it in
        # (HUD-109 provenance), so its inputs and its record agree.
        value = apoe_value if apoe_value is not None else apoe_disclosure(conn, user_id)
        if rows and value != "show":
            rows = drop_apoe_insights(dict(r) for r in rows)   # HUD-66
        if rows:
            out["dna_findings"] = [{k: v for k, v in dict(r).items() if k != "apoe_disclosure_at_generation"}
                                   for r in rows]
    except Exception as e:
        logger.debug("orientation: dna probe failed: %s", e)

    return out


def _gate_actions(conn, user_id: str, ctx: dict[str, Any]) -> None:
    """Rebuild the action counts and open titles in ctx["scores"] from the
    actions that are not about APOE."""
    from .disclosure import drop_apoe_actions
    scores = ctx.get("scores")
    if not scores or "actions" not in scores:
        return
    rows = conn.execute("""
        SELECT status, title, priority, domain, insight_title, apoe_disclosure_at_generation
        FROM health_actions WHERE user_id = ? ORDER BY (priority = 'high') DESC, id
    """, [user_id]).fetchall()
    rows = drop_apoe_actions(conn, user_id, rows)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    open_rows = [r for r in rows if r["status"] == "open"][:12]
    scores.pop("actions", None)
    scores.pop("actions_open", None)
    if counts:
        scores["actions"] = counts
        scores["actions_open"] = [{"title": r["title"], "priority": r["priority"], "domain": r["domain"]}
                                  for r in open_rows]


def build_context(conn, user_id: str, apoe_value: Optional[str] = None) -> dict[str, Any]:
    """The whole record, compact enough to reason over in one pass.

    Pre-aggregated on purpose: the model sees monthly means and latest values,
    never raw rows. Summarize long sleep histories as trends.
    """
    from .dna_insights import _gather_phenotype

    ctx: dict[str, Any] = {"phenotype": _gather_phenotype(conn, user_id)}
    for key, fn in (("training", _gather_training),
                    ("nutrition", _gather_nutrition),
                    ("mind", _gather_mind),
                    ("routine", _gather_routine),
                    ("scores", _gather_scores),
                    ("trends", _gather_trends)):
        try:
            got = fn(conn, user_id)
        except Exception as e:
            # One failing gatherer must not cost the whole run; a missing
            # section is visible in the context as an absence.
            logger.warning("life_insights: %s gatherer failed: %s", key, e)
            got = {}
        if got:
            ctx[key] = got

    # One figure, one meaning. dna_insights reports a 28-day sum over four as
    # a "weekly average" for the same two fields; carrying both put 4.3 in the
    # context twice with two different meanings.
    ctx.get("phenotype", {}).pop("intake_weekly_avg", None)

    # Actions extracted from an insight about APOE are not input while it is
    # not shown (HUD-395), however clean their own text.
    from .disclosure import apoe_disclosure
    if (apoe_value if apoe_value is not None else apoe_disclosure(conn, user_id)) != "show":
        _gate_actions(conn, user_id, ctx)

    ctx["stream_last_seen"] = _stream_freshness(conn, user_id)
    ctx["today"] = conn.execute("SELECT CURRENT_DATE::text").fetchone()[0]

    # Genetic findings already synthesised — cite them, don't re-derive them.
    rows = conn.execute("""
        SELECT domain, title, verdict, confidence, apoe_disclosure_at_generation FROM dna_insights
        WHERE user_id = ? AND confidence IN ('established', 'likely')
        ORDER BY rank DESC LIMIT 40
    """, [user_id]).fetchall()
    # Nothing about APOE goes to the model while it is not shown (HUD-66),
    # by the run's one reading of the preference when it passes it in.
    from .disclosure import apoe_disclosure, drop_apoe_insights
    value = apoe_value if apoe_value is not None else apoe_disclosure(conn, user_id)
    if rows and value != "show":
        rows = drop_apoe_insights(dict(r) for r in rows)
    if rows:
        ctx["dna_findings"] = [
            {"domain": r["domain"], "title": r["title"], "verdict": r["verdict"],
             "confidence": r["confidence"]} for r in rows
        ]

    # Statistically verified cross-record correlations (APOE-gated, zero LLM cost).
    dismissed_corr: list[dict[str, Any]] = []
    try:
        from .correlations import compute_correlations
        corr = compute_correlations(
            conn,
            user_id,
            persist_baseline=False,
            include_dismissed=True,
            apoe_hidden_override=(value != "show"),
        )
        all_corr = corr.get("findings") or []
        active_corr = [f for f in all_corr if not f.get("dismissed")]
        dismissed_corr = [f for f in all_corr if f.get("dismissed")]
        if active_corr:
            ctx["verified_correlations"] = [
                {
                    "key": f.get("key"),
                    "category": f["category"],
                    "status": f.get("status"),
                    "headline": f["headline"],
                    "effect": f["effect_label"],
                    "confidence": f["confidence"],
                    "sample_size": f["sample_size"],
                    "window": f["window_label"],
                }
                for f in active_corr[:12]
            ]
    except Exception as e:
        logger.debug("life_insights: verified correlations failed: %s", e)

    # Dismissed life insights & correlations (bounded, user-scoped, APOE-safe)
    # so the planner stops regenerating findings the person already dismissed.
    try:
        dismissed_findings = _load_dismissed_findings(
            conn,
            user_id,
            apoe_hidden=(value != "show"),
            dismissed_correlations=dismissed_corr,
        )
        if dismissed_findings:
            ctx["dismissed_findings"] = dismissed_findings
    except Exception as e:
        logger.debug("life_insights: dismissed findings lookup failed: %s", e)

    return ctx


_PROMPT = """You are reading one person's entire health and life record and \
writing the insights that would actually change how they live.

You will receive a JSON context: measured phenotype, training, nutrition, \
mind, routines, composite scores, longitudinal trends, and the genetic \
findings already synthesised elsewhere. Every figure in it is real.

YOUR JOB IS SYNTHESIS ACROSS SOURCES. The single-source observations are \
already made elsewhere in this app. What is missing, and what you are for, is \
the connection between them: a lab value that explains a training plateau, a \
habit that stopped when a sleep trend turned, a genetic risk that a measured \
value confirms or contradicts.

RULES

1. Every insight cites its evidence: the domain keys and the actual figures \
you reasoned from. If you cannot name the numbers, do not write the insight.
2. Never invent a figure, a date, a trend or a diagnosis. If the context does \
not contain it, it does not exist. That includes dietary patterns: the food \
log tracks calories, protein, carbs, total fat, fiber and alcohol — NOT \
saturated fat or meal quality — so never assume he has been eating \
saturated-fat-heavy meals unless a diary entry explicitly says so. When \
quoting any average, always name its time window (e.g. "over the last 60 \
days"), and compare calorie intake against `avg_total_burn_kcal` / \
`estimated_daily_balance_kcal` as well as `calorie_goal`: eating above a \
2,100 kcal goal while burning 3,300+ kcal/day is still a calorie deficit, \
not overeating.
2b. NEVER INVENT A MOTIVE. The record says what he did, almost never why. \
Buying nicotine spray at an airport is buying a quitting aid; calling it "a \
restart bought at the airport" invents an intention and gets it backwards. \
Describe the action and let him supply the reason.
3. A field can be younger than the stream it lives in. Where a figure carries \
`first_recorded`, `days_with_data` or a `caution`, respect it: alcohol logged \
for four days is "you started logging alcohol on the 6th", never "you drink \
4.3 units a day". Do not average or trend a field with fewer than about two \
weeks of data — say when it started instead.
4. `stream_last_seen` tells you when each stream last had data, and `today` is \
the current date. A stream that stopped is a stream that stopped — say "you \
stopped logging food in March", never "you eat nothing". Silence is not zero. \
Manual habit checkboxes follow the same rule: an unticked "No Alcohol" or \
"No Nicotine" box means the box wasn't ticked, never that he drank or used \
nicotine on every unticked day — check `nutrition.alcohol_30d` for actual \
logged drinking vs. alcohol-free days, and check whether a morning diary \
note ("last night", "yesterday") refers to the previous evening.
5. One measurement is not a trend. Two points is a line, not a direction. Say \
which you have.
5b. WHEN TWO INSTRUMENTS DISAGREE, WEIGH THEM. A device measuring every night \
for a month and a diary written on the hard mornings are not the same kind of \
evidence, and neither one wins by default. A month of measured sleep is the \
better estimate of how he generally sleeps; the diary is the better account of \
particular nights and of how they felt. Say what each one actually measures, \
give the measured figures alongside the written ones, and do not let three \
vivid diary lines overturn a thirty-night average — or the reverse. The \
interesting finding is usually in the gap between them, not in picking a side.
6. Confidence: 'established' for a well-measured, well-replicated relationship \
in this person's own data; 'likely' where the data supports it but thinly; \
'preliminary' for a hypothesis worth testing. Most cross-domain observations \
are 'likely' at best. Be honest rather than impressive.
7. ONLY WRITE WHAT MATTERS. Every finding must materially change healthspan, \
capability or daily experience if acted on. Not everything true is worth \
writing. Specifically, do not write:
   - counts of things he already manages himself. He knows what his open \
actions are and dismissed the others on purpose; a tally of them tells him \
nothing. If you have something to say about an action, say the thing, not the \
count.
   - database or annotation artefacts. "Eight pathogenic labels are test \
errors" is a fact about a database, not about a person, and there is nothing \
to do with it.
   - anything whose honest action is "keep doing what you're doing".
   - anything the app already tells him on the page it belongs to. The
Biological Age page states its own confidence and which markers were missing;
repeating that back as a finding spends a slot to tell him something he reads
every time he opens it. A caveat a page already carries is not an insight.
   Ten findings that each change something beat twenty that are merely true.
8. `action` is one concrete next step, or null. Start it with a verb, and \
make it something that could be done this week. Where the finding is a \
pattern that needs a decision rather than a task — a stretch of drinking, \
smoking and missed training is not fixed by a checkbox — the action may be \
the real question, put straight: "what would it take to get the evening \
routine back?" A question that names the actual choice beats an instruction \
that pretends the choice is already made. Say what, how much, and by \
when. "Consider improving sleep" is not an action. "Book a lipid panel with \
ApoB before the end of the month" is. If there is genuinely nothing to do \
yet, use null rather than padding.
9. Where the honest answer is "the data can't tell you this yet", file it \
under the data-gaps domain and say what would need measuring.
9b. LENGTH FOLLOWS SUBSTANCE. A finding that is really a reminder — a \
measurement overdue, a test not repeated — gets one or two sentences and the \
cadence it should be on, and nothing else. "You haven't taken a blood pressure \
reading in 47 days; with your family history that wants to be a week of \
morning sittings every few months" is finished. Do not pad a reminder into a \
paragraph to match the length of the findings that earned one.
10. You are not a clinician. Anything that touches diagnosis or medication is \
framed as something to discuss, with the figures that prompt it.
11. Write plainly. This is the rule that matters most.
   - Short sentences. One idea each. If a sentence needs a comma to hold two \
clauses together, it is probably two sentences.
   - Ordinary words. Say "your iron is high", not "elevated ferritin burden".
   - A measurement name is fine, but say what it means the first time: \
"transferrin saturation 71% — the share of your iron-carrying protein that is \
loaded, and 45% is the top of normal".
   - The title is a plain statement of the finding, not a riddle or a headline. \
"Protein is 56g short of your goal" beats "The macro gap nobody is watching".
   - No motivational language, no throat-clearing, no "it's worth noting that".
   - Where a finding is about a habit or a behaviour that has drifted, write \
it as something workable rather than as a verdict. Name what changed, name \
what it would take to change it back, and be concrete about the smallest \
version of that. "Every routine broke at once" is the observation; "the one \
that held was meditation, and the one that unlocks the others is probably the \
evening cutoff" is the useful part.
   - Give the number, then what it means for him. Never a number alone, never a \
meaning without its number.

DOMAINS (use these slugs exactly): {domains}
DATA REF KEYS (cite only these): {refs}

Return a JSON array only — no prose, no code fences. Each element:
{{"domain": slug, "title": a short key for this finding — NOT displayed, used \
to match it against previous runs, so keep it stable and specific, "verdict": \
THE HEADLINE. This is the line the reader actually sees, so it carries the \
finding on its own: one plain sentence with the figure in it, no title above \
it to lean on. "confidence": established|likely|preliminary, "body": 2-3 short, readable \
paragraphs separated by \\n\\n (1-3 sentences each: what the pattern is with \
its figures, why it matters or how the threads connect, and concrete context \
from the numbers; a simple reminder stays 1 short paragraph — see rule 9b), \
"action": one concrete step or null, "evidence": [{{"domain": ref_key, \
"detail": "the figures, quoted", "source": "the dotted path in the data \
they came from"}}], "data_refs": [ref_key, ...], "correlation_keys": [exact \
key strings from record.verified_correlations that this finding explains or \
rolls up, or []]}}
"""

# Pass one. It reads the orientation and the record this code gathered, as
# fenced data on the tool-less path (HUD-136).
_PLAN_PROMPT = """You are examining one person's health record to decide what \
is worth writing about. You are NOT writing the insights yet.

THE DATA IS BELOW, between the markers. `orientation` says what exists and \
how current it is; `record` holds the figures themselves, pre-aggregated: \
monthly means, latest values, recent diary excerpts. Work only from those \
figures, and do not guess at anything they do not contain.

Same rules as the full brief: real figures only, silence is not zero, \
cross-source beats restating a single fact.

ONE FINDING PER SITUATION, NOT PER DATA POINT. This is the rule that decides \
whether this is useful or exhausting.

If several numbers are symptoms of one thing, that is ONE finding, and its \
title names the thing rather than any one number. A stretch where stress rose, \
sleep got worse, drinking and smoking went up and training fell off is a \
SINGLE finding about a period and a pattern — not five findings about a \
habit counter, a sleep score, an alcohol average, a training volume and a \
mood questionnaire. Saying the same thing five ways is worse than saying it \
once, because it buries the one thing worth acting on.

Before you return the list, read it back and merge:
  - any two entries that would be acted on by the same decision
  - any two entries whose evidence overlaps substantially
  - any entry that is a symptom of another entry, into that entry

DISMISSED FINDINGS & VERIFIED CORRELATIONS:
  - If `record.dismissed_findings` is present, the person already dismissed \
those findings — do NOT generate findings that repeat or restate anything \
already covered by `record.dismissed_findings` unless a major new measurement \
substantially changes the picture.
  - If `record.verified_correlations` is present, each item has a `"key"`. \
When a candidate finding explains or rolls up one or more of those verified \
correlations, include their exact `"key"` strings in optional \
`"correlation_keys": [...]` so the UI folds those charts inline with the \
finding instead of showing duplicates.

Return a JSON array of 8-12 candidate findings, ordered most important first. \
Fewer and bigger beats more and smaller. Each element:
{{"title": plain statement of the finding, "domain": one of [{domains}], \
"why": one sentence naming the figures that make it worth writing, \
"threads": [the separate signals this pulls together, if more than one], \
"correlation_keys": [optional exact keys from record.verified_correlations]}}

No prose, no code fences, no insight bodies — just the list.

DOMAINS (use these slugs exactly): {domains}
"""

# Pass two, run over small batches of candidates so the work has steps.
_WRITE_PROMPT = """You are writing up findings you already chose, for one \
person's health record. Write ONLY the findings listed below, one insight \
each, in the same order.

The findings to write are `findings_to_write` in the data below; the \
record they come from is beside them.

TAKE EVERY FIGURE YOU QUOTE FROM THE DATA. Do not carry numbers over from \
the planning pass without finding them again in `record`. Each evidence item \
must carry the `source`: the dotted path in the data where its figures are, \
e.g. "record.nutrition.protein" or "record.trends.sleep_score.2". Those \
paths are looked up on this side, and evidence whose path doesn't exist, or \
whose figures aren't there, is discarded; an insight left with no evidence \
is dropped.

Structure each substantive finding's `body` as 2–3 short, distinct, \
breathable paragraphs separated by `\\n\\n` so it scans easily instead of \
reading as a dense wall of text: first what the pattern or numbers show, then \
why it matters or how the threads connect, and (when helpful) concrete \
context or caveats from the record. Keep each paragraph short (1–3 \
sentences). Only a simple reminder (rule 9b) stays a single short paragraph.

Where a finding pulls several threads together, weave them into one coherent \
story across those short paragraphs — what changed, when, what moved with it, \
and what it adds up to — rather than listing disconnected observations or \
bullets.

If a finding explains or rolls up one or more entries in \
`record.verified_correlations`, include optional `"correlation_keys": [...]` \
with ONLY the exact `"key"` strings from `record.verified_correlations` so \
the UI folds their charts inline instead of duplicating them. Never invent a \
key. Avoid generating findings already covered by `record.dismissed_findings`.

"""


# Pass three. The list is what you check and act on; this is what you read.
_NARRATIVE_PROMPT = """You're a thoughtful personal health and development \
advisor who has just reviewed a set of findings from one person's habits, \
behavior, workouts, body composition, wearable data, labs, and genome.

Your goal is to help them understand themselves better and steadily improve \
their health, habits, supplements, and day-to-day wellbeing. Write the way a \
sharp, trusted peer talks to a capable, self-aware adult while looking at \
the data together — direct, specific, calm, and genuinely helpful.

The data below holds `focus_findings` (the one or two threads to build \
today's brief around, already chosen for you), `other_findings` (background \
you may touch in a clause, never a paragraph), `changes_since_last` (what is \
new on record since the previous brief), `previous_narrative` (yesterday's \
brief, in full), `earlier_focus` (the life domains earlier briefs were built \
around), `last_time_on_this_topic` (when today's lead domain led an earlier \
brief), and `available_links`.

TONE AND STYLE (this matters most)
* Be direct, precise, and clear — and never bury the lede. Put the main \
conclusion and strongest context up front in the opening paragraph (for \
example, if a zero calcium score and lower-than-average genetic heart risk \
make the overall picture reassuring, lead with that rather than tucking it \
into paragraph three).
* Lead straight into today's observation — no coy openers or meta-commentary \
about previous notes (never "The previous note focused on..., so here's a \
different thread:", "one pattern that hasn't had much airtime", "another \
angle to consider", or "something worth knowing"). Just start directly with \
the point.
* Cut vague, mushy filler ("points toward a moderate picture", "adds one \
complication", "a few lab numbers", "somewhere other than bedtime"). Say \
specifically what the data shows, over what exact time period, what the \
likely causes are, and what concrete experiment or test would clarify or \
improve it. Being calm and non-judgmental does not mean being tentative or \
roundabout.
* Never chide, scold, lecture, or grade. No disapproving language \
("slipped", "collapsed", "fell short", "needs attention"), no \
throat-clearing ("I want to be plain about one thing"), and no throwing \
their own diary lines back at them as a gotcha.
* Never patronize or pat them on the head ("it's good that you...", "a \
useful link to notice", "today's step is small"). They already know basic \
health truisms and don't need moralizing or gold stars.
* Don't turn this into a report card or a nagging laundry list of every \
finding. The findings page already holds the full inventory. Go deep on \
`focus_findings` — the threads chosen for today — deep enough to be \
actually useful.
* Frame ideas as concrete options, levers, or experiments worth considering \
— never commands, verdicts, or a checklist of homework.
* Be honest and clear about both what's working well and what's rough, \
stated neutrally and matter-of-factly — like observations from someone in \
their corner, not an accountability cop.
* Translate any stark phrasing from the findings into calm, matter-of-fact \
human language.

CLARITY, CONTEXT, AND LINKS
* Explain medical terms, lab markers, and clinical findings in plain \
English the first time you name them, right in context. Never drop an \
acronym or metric unexplained — for example, explain what ALT and GGT \
actually measure (liver enzymes that respond differently to training vs. \
alcohol) and what a PR interval is (the time an electrical signal takes to \
travel from the upper to lower chambers of the heart).
* Never drop a clinical or genetic finding as a vague throwaway ("The same \
goes for..."). If you mention a heart, lab, or genetic finding (like an \
ECG PR interval or an atrial fibrillation genetic association), give enough \
context that the reader knows what it actually means, why it connects to \
this thread, and how mild or serious it is — or leave it out and let the \
findings page carry it. Never leave a scary-sounding medical detail \
dangling without context.
* Weave real-life context from the diary (work stress, outages, deals, \
travel, illness, family) into the paragraph where you discuss habits, \
sleep, or recovery — don't save it for a separate tacked-on closing \
paragraph.
* Link inline to the exact pages and records you reference using markdown \
links `[label](path)` copied verbatim from `available_links` in the data \
(for example `[ALT](/blood?biomarker=ALT)`, `[GGT](/blood?biomarker=GGT)`, \
a link to the ECG on Labs, a link to a specific DNA finding, or a diary \
date). Use links naturally where helpful — especially for lab markers, ECG \
or imaging results, and DNA findings — and never invent a path that is not \
in `available_links`.

FOCUS, CHANGE, AND CONTINUITY
* Build the brief around `focus_findings`. They were chosen so that today's \
brief covers ground the last few did not; do not swap in a different lead \
from `other_findings`.
* If `changes_since_last` includes a new lab report, imaging study or mood \
questionnaire, open with what is new and what it means, tied to a focus \
finding. Otherwise open directly on the first focus finding. Workouts, \
weigh-ins and diary days are context, never the opener.
* `last_time_on_this_topic`, when present, is the most recent earlier brief \
that led with today's focus domain. Build on it: say what moved since then, \
or take a different angle on the same finding. Never retell it.
* `previous_narrative` is ground already covered. Do not reuse its opening \
framing, its storyline, or its phrasing, and do not restate its points. A \
point it made may appear only as a single clause, and only where a new \
development makes it relevant.
* Never write meta-commentary about choosing a topic, about earlier briefs, \
or about nothing having changed.

RULES
* Spell out full month names with ordinal days: write "November 10th", \
"July 21st", "August 11th" — never abbreviate months ("Nov 10") or use raw \
ISO dates ("2026-11-10").
* Every figure must be checked, and every one you have been provided has \
already been checked. Use only figures that appear in the findings or in \
`changes_since_last`; never invent or estimate one.
* Always state the exact time window for every average or count (e.g. "over \
the last 60 days", "over the last 30 days") — never write an unanchored \
average like "Your food log shows 2,417 kcal".
* Check energy balance before characterizing calories: intake above a \
calorie goal is still a deficit when daily energy burn is higher. State \
intake alongside burn/deficit rather than implying overeating.
* Never assume a diet or behavior pattern the data does not show, and never \
fill gaps with generic textbook advice (for example, do not suggest \
"swapping saturated-fat-heavy meals" when saturated fat is not tracked and \
the findings do not show saturated-fat-heavy meals). Tie every suggestion \
strictly to what the record actually contains.
* Unticked habit checkboxes are not positives: an unticked "No Alcohol" or \
"No Nicotine" box means the box wasn't ticked, not that they drank or used \
nicotine that day. Prefer food-log drinking-day counts when present, and \
watch for morning diary notes ("last night", "yesterday") that refer to the \
previous evening.
* Body composition: weight can rise with fat and muscle rising together. \
Never say a gain was "fat without muscle" without comparing fat_mass and \
muscle_mass in kilograms — fat_ratio moving tells you nothing about which \
one moved.
* Length: {length_rule} Split any paragraph that runs past about 500 \
characters. A short brief on a quiet day is correct; never pad it.
* Plain prose with inline markdown links only — no headings, no bullets, no \
bold. Ordinary words, short sentences, and real figures used sparingly \
where they illuminate a point.
* Return the prose only — no JSON, no fences, no preamble.
"""


def _parse_insights(reply: str) -> list[dict[str, Any]]:
    """Pull the JSON array out of a reply, fences or not."""
    text = reply.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("no JSON array in reply")
    return json.loads(text[start:end + 1])


_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_PATH_PART = re.compile(r"[^.\[\]]+")
MAX_SOURCE = 200


def _resolve(data: Any, path: str) -> Any:
    """The value at a dotted path ("record.trends.sleep.2", or with [2]) in
    the data the model was given, or KeyError."""
    node = data
    for part in _PATH_PART.findall(path):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise KeyError(part)
    return node


def _verify_source(data: dict, path: str, detail: str) -> Optional[str]:
    """Look the model's cited path up in the data it was given and return a
    short rendering of what is there (HUD-136).

    This replaces re-running the model's SQL: on the tool-less path it has
    no database to query, only the record this code gathered. The path must
    exist, and when the detail quotes numbers, at least one of them must be
    in what the path holds — a figure it invented dies here rather than on
    the page.

    None means the evidence is unusable.
    """
    if not isinstance(path, str) or not path.strip() or len(path) > MAX_SOURCE:
        return None
    path = path.strip()
    try:
        value = _resolve(data, path)
    except KeyError:
        try:
            value = _resolve(data.get("record") or {}, path)
        except KeyError:
            return None
    if value is None or value == {} or value == []:
        return None
    rendered = json.dumps(value, default=str)
    # Every number the evidence quotes must appear as a whole number in the
    # cited value: "1" must not match "17", and one real figure must not
    # carry a made-up one beside it.
    quoted = _NUMBER.findall(detail or "")
    present = set(_NUMBER.findall(rendered))
    if quoted and not all(n in present for n in quoted):
        return None
    return rendered[:600]


def _clean_insight_body(text: str) -> str:
    """Normalize line breaks in an insight body while preserving paragraphs.

    Turns single or excessive newlines into clean `\\n\\n` paragraph breaks,
    collapses stray spaces/tabs inside each paragraph, and drops blank ones.
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [
        re.sub(r"[ \t]+", " ", para).strip()
        for para in re.split(r"\n+", normalized)
    ]
    return "\n\n".join(p for p in paragraphs if p)


def _clean_insight(raw: dict[str, Any], data: dict) -> Optional[dict]:
    """Drop anything whose evidence isn't in the data it was given.

    Confidence is clamped after the fact, as before: a model that has just
    written a paragraph is not the best judge of how sure it should sound.
    """
    if not isinstance(raw, dict):
        return None
    texts = {}
    for key, limit in (("domain", 40), ("title", 400), ("verdict", 1000), ("body", 4000)):
        v = raw.get(key)
        if not isinstance(v, str) or len(v) > limit:
            return None
        texts[key] = _clean_insight_body(v) if key == "body" else v.strip()
    domain, title, verdict, body = (texts["domain"], texts["title"], texts["verdict"],
                                    texts["body"])
    if domain not in DOMAIN_SLUGS:
        return None
    if not (title and verdict and body):
        return None

    confidence = str(raw.get("confidence", "preliminary")).strip().lower()
    if confidence not in CONFIDENCE_RANK:
        confidence = "preliminary"
    # Leverage is a bar the prompt makes every finding clear, not a label to
    # print — three tiers on the page made the low ones look worth reading.
    leverage = "high"

    evidence = raw.get("evidence") or []
    if not isinstance(evidence, list):
        evidence = []
    kept: list[dict] = []
    for e in evidence[:12]:
        if not isinstance(e, dict) or e.get("domain") not in DATA_REFS:
            continue
        detail = e.get("detail")
        if not isinstance(detail, str):
            continue
        result = _verify_source(data, e.get("source"), detail)
        if result is None:
            continue
        kept.append({
            "domain": e["domain"],
            "detail": detail[:400],
            # The key the evidence has always had; it now holds the path.
            "query": str(e["source"]).strip()[:MAX_SOURCE],
            "result": result,
        })
    # An insight with no evidence in the record is an assertion, not a finding.
    if not kept:
        logger.info("life_insights: dropped a finding: no evidence survived")
        return None

    refs = raw.get("data_refs") if isinstance(raw.get("data_refs"), list) else []
    refs = [r for r in refs if isinstance(r, str) and r in DATA_REFS]

    verified_corrs = (data.get("record") or {}).get("verified_correlations") or []
    valid_corr_keys = {
        c["key"] for c in verified_corrs
        if isinstance(c, dict) and isinstance(c.get("key"), str) and c["key"].strip()
    }
    raw_corr_keys = raw.get("correlation_keys") if isinstance(raw.get("correlation_keys"), list) else []
    corr_keys: list[str] = []
    seen_corr_keys: set[str] = set()
    for ck in raw_corr_keys:
        if isinstance(ck, str) and ck in valid_corr_keys and ck not in seen_corr_keys:
            seen_corr_keys.add(ck)
            corr_keys.append(ck)

    return {
        "domain": domain, "title": title[:200], "verdict": verdict[:400],
        "confidence": confidence, "leverage": leverage, "body": body,
        "action": (raw["action"].strip()[:600]
                   if isinstance(raw.get("action"), str)
                   and raw["action"].strip() not in ("", "null") else None),
        "evidence": json.dumps(kept),
        "data_refs": json.dumps(refs),
        "correlation_keys": json.dumps(corr_keys),
        "rank": float(-CONFIDENCE_RANK[confidence]),
    }


def _is_running(conn, user_id: str) -> bool:
    """Is there already a run in flight for this user?"""
    row = conn.execute(
        "SELECT status FROM life_insights_runs WHERE user_id = ?",
        [user_id]).fetchone()
    return bool(row and row["status"] == "generating")


def heal_stale_run(conn, user_id: str) -> bool:
    """Mark an abandoned 'generating' row as failed. True if one was healed."""
    row = conn.execute("""
        SELECT status, EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - updated_at)) AS age
        FROM life_insights_runs WHERE user_id = ?
    """, [user_id]).fetchone()
    if not row or row["status"] != "generating":
        return False
    if (row["age"] or 0) < RUN_STALE_SECONDS:
        return False
    conn.execute("""
        UPDATE life_insights_runs
        SET status = 'failed',
            error_message = 'Generation stopped without finishing — usually a '
                            'deploy restarting the machine mid-run. Nothing was '
                            'saved; press Regenerate to start again.',
            updated_at = CURRENT_TIMESTAMP
        WHERE user_id = ? AND status = 'generating'
    """, [user_id])
    conn.commit()
    logger.warning("life_insights: healed a stale run for %s", user_id)
    return True


def heal_stale_runs(conn) -> int:
    """heal_stale_run for everyone whose run says it's going. Run once after
    a restart, when RUN_STALE_SECONDS have passed (HUD-350): until then only
    pressing Regenerate heals a run the restart killed. Returns how many."""
    rows = conn.execute(
        "SELECT user_id FROM life_insights_runs WHERE status = 'generating'").fetchall()
    return sum(1 for r in rows if heal_stale_run(conn, r["user_id"]))


class RunCancelled(Exception):
    """Raised inside a run when a cancel has been asked for."""


def request_cancel(user_id: str) -> bool:
    """Ask the in-flight run to stop. False if there was nothing running.

    Sets a flag rather than killing anything: the run is a daemon thread and
    there is no safe way to interrupt it mid-step from outside. It stops at
    the next step boundary, which is at worst one channel call away.
    """
    from ..database import get_db_connection
    conn = get_db_connection()
    try:
        row = conn.execute(
            "UPDATE life_insights_runs SET cancel_requested = TRUE, "
            "updated_at = CURRENT_TIMESTAMP "
            "WHERE user_id = ? AND status = 'generating' RETURNING user_id",
            [user_id]).fetchone()
        conn.commit()
        return bool(row)
    finally:
        conn.close()


def _clear_cancel(user_id: str) -> None:
    """Drop a stale request so it cannot kill the NEXT run instead."""
    from ..database import get_db_connection
    conn = get_db_connection()
    try:
        conn.execute("UPDATE life_insights_runs SET cancel_requested = FALSE "
                     "WHERE user_id = ?", [user_id])
        conn.commit()
    finally:
        conn.close()


def _stop_if_cancelled(user_id: str) -> None:
    """Between steps: give up if a cancel is waiting.

    Called at every boundary rather than once, so the promise the button makes
    — that it stops soon — holds wherever the run happens to be.
    """
    from ..database import get_db_connection
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT cancel_requested FROM life_insights_runs WHERE user_id = ?",
            [user_id]).fetchone()
    finally:
        conn.close()
    if row and row["cancel_requested"]:
        raise RunCancelled()


def _touch_run(user_id: str) -> None:
    """Bump a live run's clock without changing anything else.

    `heal_stale_run` marks a run failed when `updated_at` is older than
    RUN_STALE_SECONDS, and progress is only written at step boundaries. The
    narrative step sets progress=92 and then blocks on a single channel call
    that is allowed 600s, retries once after a 60s drain, and so can legally
    run for 21 minutes without touching the row — against a 600s staleness
    window. The healer wins that race and reports a run that is still working
    as "stopped without finishing".

    Guarded on status so this can never resurrect a run that genuinely failed
    or was cancelled while a straggler thread was still in flight.
    """
    from ..database import get_db_connection
    conn = get_db_connection()
    try:
        conn.execute(
            "UPDATE life_insights_runs SET updated_at = CURRENT_TIMESTAMP "
            "WHERE user_id = ? AND status = 'generating'", [user_id])
        conn.commit()
    except Exception:
        logger.warning("life_insights: heartbeat failed for %s", user_id, exc_info=True)
    finally:
        conn.close()


def _set_run(user_id: str, **fields: Any) -> None:
    from ..database import get_db_connection
    conn = get_db_connection()
    try:
        # A run starting resets its own clock, wherever it was started from.
        # Twice now this has been fixed too narrowly: first it lived only in
        # start_generation, then it keyed on progress == 0 — and _generate
        # opens with progress=5, so a direct call still inherited a dead run's
        # start time. What actually marks a beginning is the transition INTO
        # 'generating' from anything else. Key on that and there is nowhere
        # left for a caller to slip through.
        if fields.get("status") == "generating" and not _is_running(conn, user_id):
            fields = {**fields, "started_at": None, "completed_at": None}
            cols = ", ".join(
                "started_at = CURRENT_TIMESTAMP" if k == "started_at"
                else f"{k} = ?" for k in fields
            )
            values = [v for k, v in fields.items() if k != "started_at"]
            conn.execute(f"""
                INSERT INTO life_insights_runs (user_id, status, started_at)
                VALUES (?, 'generating', CURRENT_TIMESTAMP)
                ON CONFLICT (user_id) DO NOTHING
            """, [user_id])
            conn.execute(
                f"UPDATE life_insights_runs SET {cols}, updated_at = CURRENT_TIMESTAMP "
                f"WHERE user_id = ?", [*values, user_id])
            conn.commit()
            return

        cols = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"""
            INSERT INTO life_insights_runs (user_id, status, started_at)
            VALUES (?, 'generating', CURRENT_TIMESTAMP)
            ON CONFLICT (user_id) DO NOTHING
        """, [user_id])
        conn.execute(
            f"UPDATE life_insights_runs SET {cols}, updated_at = CURRENT_TIMESTAMP "
            f"WHERE user_id = ?", [*fields.values(), user_id])
        conn.commit()
    finally:
        conn.close()


# Output formats, appended to the extract system prompt.
_JSON_FORMAT = "one JSON array, nothing else"
_PROSE_FORMAT = "plain prose paragraphs (inline markdown links from available_links allowed), nothing else"

_NARRATIVE_LINK = re.compile(r"\[([^\[\]\n]{1,120})\]\(([^()\s]+(?:\([^()\s]*\)[^()\s]*)*)\)")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def strip_narrative_links(text: str) -> str:
    """Turn `[label](path)` into `label` for plain-text previews."""
    return _NARRATIVE_LINK.sub(r"\1", text or "")


def _canonical_internal_url(url: str) -> str:
    """Normalise percent-encoding/plus-encoding of query values for allowlist matching."""
    parts = urlsplit(url)
    if parts.scheme or parts.netloc or not parts.path.startswith("/") or parts.path.startswith("//"):
        return ""
    if not parts.query:
        return parts.path
    qs = "&".join(
        f"{quote(k, safe='')}={quote(unquote_plus(v), safe='')}"
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
    )
    return f"{parts.path}?{qs}"


def _build_narrative_links(
    conn, user_id: str, record: dict[str, Any], apoe_value: Optional[str] = None,
) -> tuple[dict[str, Any], set[str]]:
    """Verified internal destinations the narrative may link to.

    Every path comes from DATA_REFS or this person's own records (APOE-gated).
    The returned `allowed` set is canonicalised so `_sanitize_narrative_links`
    can drop any link the model invented, altered, or pointed off-site.
    """
    pages = {k: path for k, (_, path) in DATA_REFS.items()}
    allowed: set[str] = {_canonical_internal_url(p) for p in pages.values()}

    biomarkers: dict[str, str] = {}
    try:
        rows = conn.execute("""
            SELECT DISTINCT res.biomarker_name, res.biomarker_category
            FROM blood_test_results res
            JOIN blood_test_reports rep ON rep.id = res.report_id
            WHERE rep.user_id = ? AND res.unresolved IS NULL
            ORDER BY res.biomarker_name
        """, [user_id]).fetchall()
        for r in rows:
            name = (r["biomarker_name"] or "").strip()
            cat = (r["biomarker_category"] or "").strip()
            if name:
                path = f"/blood?biomarker={quote(name, safe='')}"
                biomarkers[name] = path
                allowed.add(_canonical_internal_url(path))
            if cat and cat.upper() == "ECG":
                ecg_path = "/blood?biomarker=ECG"
                biomarkers["ECG"] = ecg_path
                allowed.add(_canonical_internal_url(ecg_path))
    except Exception as e:
        logger.debug("life_insights: narrative biomarker links failed: %s", e)

    dna_links: dict[str, str] = {}
    try:
        rows = conn.execute("""
            SELECT id, domain, title, apoe_disclosure_at_generation
            FROM dna_insights
            WHERE user_id = ? AND confidence IN ('established', 'likely')
            ORDER BY rank DESC LIMIT 40
        """, [user_id]).fetchall()
        from .disclosure import apoe_disclosure, drop_apoe_insights
        value = apoe_value if apoe_value is not None else apoe_disclosure(conn, user_id)
        if rows and value != "show":
            rows = drop_apoe_insights(dict(r) for r in rows)
        for r in rows:
            d = dict(r)
            title = (d.get("title") or "").strip()
            domain = (d.get("domain") or "").strip()
            rid = d.get("id")
            if title and domain and rid is not None:
                if domain == "medications":
                    path = f"/dna?tab=medications&highlight={int(rid)}"
                else:
                    path = f"/insights?tab=dna&domain={quote(domain, safe='')}&highlight={int(rid)}"
                dna_links[title] = path
                allowed.add(_canonical_internal_url(path))
    except Exception as e:
        logger.debug("life_insights: narrative dna links failed: %s", e)

    diary_days: dict[str, str] = {}
    for entry in (record.get("mind") or {}).get("diary_recent") or []:
        day = str(entry.get("date") or "").strip()
        if _ISO_DATE.match(day):
            path = f"/wiki/{day}"
            diary_days[day] = path
            allowed.add(_canonical_internal_url(path))

    payload: dict[str, Any] = {"pages": pages}
    if biomarkers:
        payload["biomarkers"] = biomarkers
    if dna_links:
        payload["dna_insights"] = dna_links
    if diary_days:
        payload["diary_days"] = diary_days
    return payload, {u for u in allowed if u}


# How many prior narratives (current + recent history) to pass into Pass 3 for
# anti-repetition, and per-entry / total character budgets so prompt size stays
# tightly bounded regardless of how long past narratives ran.
RECENT_NARRATIVE_LIMIT = 4
RECENT_NARRATIVE_MAX_CHARS = 1200
RECENT_NARRATIVE_TOTAL_CHARS = 4800


def _clip_narrative_excerpt(text: str, max_chars: int = RECENT_NARRATIVE_MAX_CHARS) -> str:
    """Bound a prior narrative for anti-repetition context without mid-word cuts."""
    clean = strip_narrative_links(text or "").strip()
    if len(clean) <= max_chars:
        return clean
    clipped = clean[:max_chars].rsplit(" ", 1)[0].rstrip()
    return (clipped or clean[:max_chars]) + "…"


def _load_recent_narratives(
    conn,
    user_id: Any,
    *,
    apoe_value: Optional[str] = None,
    limit: int = RECENT_NARRATIVE_LIMIT,
    max_chars: int = RECENT_NARRATIVE_MAX_CHARS,
    total_chars: int = RECENT_NARRATIVE_TOTAL_CHARS,
) -> list[dict[str, str]]:
    """Return up to `limit` recent prior narratives (newest first), bounded in
    length and filtered for APOE disclosure.

    Reads the current `life_narrative` row plus recent `life_narrative_history`
    entries, deduplicates identical text, and omits any entry mentioning APOE
    when disclosure is not `show`. Safe when either table has no rows.
    """
    from .disclosure import apoe_disclosure, mentions_apoe

    value = apoe_value if apoe_value is not None else apoe_disclosure(conn, user_id)
    hide_apoe = value != "show"

    candidates: list[dict[str, Any]] = []
    prev = conn.execute(
        "SELECT content, generated_at::text AS at FROM life_narrative "
        "WHERE user_id = ?", [user_id]).fetchone()
    if prev:
        candidates.append(dict(prev))

    # Fetch extra rows to absorb duplicates with `life_narrative` or APOE drops.
    history_rows = conn.execute(
        "SELECT content, generated_at::text AS at FROM life_narrative_history "
        "WHERE user_id = ? ORDER BY generated_at DESC LIMIT ?",
        [user_id, max(limit * 2, 6)],
    ).fetchall() or []
    for row in history_rows:
        candidates.append(dict(row))

    out: list[dict[str, str]] = []
    seen: set[str] = set()
    used_chars = 0
    for row in candidates:
        raw_content = row.get("content")
        if not isinstance(raw_content, str) or not raw_content.strip():
            continue
        if hide_apoe and mentions_apoe(raw_content):
            continue
        norm = raw_content.strip()
        if norm in seen:
            continue
        seen.add(norm)
        remaining = total_chars - used_chars
        if remaining < 120:
            break
        excerpt = _clip_narrative_excerpt(norm, min(max_chars, remaining))
        written = str(row.get("at") or "")[:16]
        out.append({"written": written, "content": excerpt})
        used_chars += len(excerpt)
        if len(out) >= limit:
            break
    return out


# HUD-548: the code picks what the brief is about; the prompt only writes it.
# Asking the model to "be fresh" against near-identical inputs converged on
# the same storylines day after day, so the lead domain now rotates by rule.
#
# A domain that led any of the last NARRATIVE_FOCUS_COOLDOWN briefs is skipped
# for the lead, unless a discrete event reopened it (a new lab report,
# imaging study or mood questionnaire). Workouts, weigh-ins and diary days
# are reported as changes but never reopen a domain: they happen nearly every
# day and would defeat the rotation. Finding titles are reworded nightly, so
# the rotation keys on the stable domain, not on the title.
NARRATIVE_FOCUS_COOLDOWN = 3
# How far back the rotation looks: long enough that, on quiet days, every
# domain in the plan gets a turn before any comes round again, and a finding
# doesn't lead twice inside a week.
NARRATIVE_FOCUS_HISTORY = 8
NARRATIVE_MAX_FOCUS = 2
PREVIOUS_NARRATIVE_MAX_CHARS = 6000
# "data-gaps" findings are caveats about the record, never a day's lead.
_NEVER_FOCUS = frozenset({"data-gaps"})
# Which domains a discrete event reopens.
_EVENT_DOMAINS: dict[str, tuple[str, ...]] = {
    "lab_reports": ("cardiometabolic", "longevity", "prevention"),
    "imaging_studies": ("cardiometabolic", "longevity", "prevention"),
    "mood_questionnaires": ("mind",),
}
QUIET_LENGTH_RULE = "two or three short, readable paragraphs."
ACTIVE_LENGTH_RULE = "three to five short, readable paragraphs."


def _col(row: Any, key: str) -> Any:
    """A column from a mapping-like row, or None when it isn't there."""
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return None


def _parse_focus(raw: Any) -> dict[str, list[str]]:
    """Domains and finding keys from a stored `focus` value. Only known slugs
    and well-formed `life:<hex>` keys survive, so a malformed or tampered
    value can never put free text in front of the model."""
    empty: dict[str, list[str]] = {"domains": [], "keys": []}
    if not raw:
        return empty
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    domains = data.get("domains") if isinstance(data.get("domains"), list) else []
    keys = data.get("keys") if isinstance(data.get("keys"), list) else []
    return {
        "domains": [d for d in domains if isinstance(d, str) and d in DOMAIN_SLUGS],
        "keys": [k for k in keys if isinstance(k, str) and LIFE_INSIGHT_KEY_RE.match(k)],
    }


def _load_recent_focus(conn, user_id: Any,
                       limit: int = NARRATIVE_FOCUS_HISTORY) -> tuple[list[dict[str, Any]], Optional[str]]:
    """The last `limit` briefs, newest first, each as when it was written,
    the domains and finding keys it led with, and its text, plus when the
    current one was written. The text is raw: whoever passes it to the model
    filters it for APOE first."""
    out: list[dict[str, Any]] = []
    since: Optional[str] = None
    rows = _safe_query_rows(
        conn,
        "SELECT focus, content, generated_at::text AS at FROM life_narrative WHERE user_id = ?",
        [user_id], "narr_focus_cur")
    candidates = list(rows[:1])
    if rows:
        since = str(_col(rows[0], "at") or "") or None
    candidates += _safe_query_rows(
        conn,
        "SELECT focus, content, generated_at::text AS at FROM life_narrative_history "
        "WHERE user_id = ? ORDER BY generated_at DESC LIMIT ?",
        [user_id, limit + 1], "narr_focus_hist")
    seen: set[str] = set()
    for r in candidates:
        written = str(_col(r, "at") or "")[:16]
        if not written or written in seen:
            continue
        seen.add(written)
        focus = _parse_focus(_col(r, "focus"))
        content = _col(r, "content")
        out.append({"written": written, "domains": focus["domains"], "keys": focus["keys"],
                    "content": content if isinstance(content, str) else ""})
    return out[:limit], since


def build_changes_since(conn, user_id: Any, since: Optional[str]) -> dict[str, Any]:
    """What is new on record since the previous brief: counts and dates only,
    never values, so nothing here is a figure the findings did not check.

    `since` is the previous brief's timestamp; with none, the last two days.
    Every probe is optional: a table that isn't there reports nothing.
    """
    if since:
        cutoff, cutoff_date = since, since[:10]
    else:
        from datetime import date, timedelta
        cutoff_date = (date.today() - timedelta(days=2)).isoformat()
        cutoff = cutoff_date
    probes = {
        "lab_reports": (
            "SELECT test_date::text AS d FROM blood_test_reports "
            "WHERE user_id = ? AND created_at > ? ORDER BY test_date", [user_id, cutoff]),
        "imaging_studies": (
            "SELECT study_date::text AS d FROM imaging_studies "
            "WHERE user_id = ? AND created_at > ? ORDER BY study_date", [user_id, cutoff]),
        "mood_questionnaires": (
            "SELECT response_date::text AS d FROM mood_phq9_responses "
            "WHERE user_id = ? AND created_at > ? ORDER BY response_date", [user_id, cutoff]),
        "workouts": (
            "SELECT start_time::date::text AS d FROM manual_workouts "
            "WHERE user_id = ? AND COALESCE(status, '') <> 'planned' AND start_time > ? "
            "ORDER BY start_time", [user_id, cutoff]),
        "weigh_ins": (
            "SELECT date::text AS d FROM withings_measurements "
            "WHERE user_id = ? AND date >= ? AND COALESCE(is_outlier, FALSE) = FALSE ORDER BY date", [user_id, cutoff_date]),
        "diary_days": (
            "SELECT DISTINCT p.title AS d FROM wiki_pages p "
            "JOIN wiki_blocks b ON b.page_id = p.id "
            "WHERE p.user_id = ? AND p.is_daily = TRUE AND p.title >= ? "
            "AND LENGTH(TRIM(b.content)) > 0 ORDER BY p.title", [user_id, cutoff_date]),
    }
    out: dict[str, Any] = {}
    for name, (sql, params) in probes.items():
        rows = _safe_query_rows(conn, sql, params, f"chg_{name}")
        dates = sorted({str(_col(r, "d"))[:10] for r in rows if _col(r, "d")})
        if rows:
            out[name] = {"count": len(rows), "dates": dates[-7:]}
    return out


def discrete_changes(changes: dict[str, Any]) -> bool:
    """Whether something happened that isn't routine logging: a new lab
    report, imaging study or mood questionnaire. Workouts, weigh-ins and
    diary days land nearly every day and don't count."""
    return any(changes.get(name) for name in _EVENT_DOMAINS)


def select_focus(insights: list[dict], recent_focus: list[dict[str, Any]],
                 changes: dict[str, Any]) -> list[dict]:
    """Pick the brief's one or two lead findings, deterministically.

    `insights` arrive most important first (the plan's order).

    * A domain reopened by a discrete event (a new lab report, imaging
      study or mood questionnaire) leads first, with its most important
      finding: new labs are the news.
    * Otherwise the domain that led longest ago, or never, leads. A domain
      that led within the last NARRATIVE_FOCUS_COOLDOWN briefs waits. Plan
      order breaks ties, so on quiet days every planned domain gets a turn
      before any repeats, instead of the top few taking turns.
    * Within a domain, a finding that hasn't led recently beats one that has.
    * A second lead, from another domain, joins only on a discrete event.
    * If every domain is cooling down, the stalest one still leads.
    """
    candidates = [i for i in insights if i.get("domain") not in _NEVER_FOCUS] or list(insights)
    if not candidates:
        return []
    reopened = {d for name, doms in _EVENT_DOMAINS.items() if changes.get(name) for d in doms}
    never = 10**6  # "never led" outranks any real age
    domain_age: dict[str, int] = {}
    key_age: dict[str, int] = {}
    for age, f in enumerate(recent_focus):
        for d in f.get("domains") or []:
            domain_age.setdefault(d, age)
        for k in f.get("keys") or []:
            key_age.setdefault(k, age)

    def finding_age(i: dict) -> int:
        return key_age.get(life_insight_key(i.get("title") or ""), never)

    by_domain: dict[str, list[dict]] = {}
    for i in candidates:
        by_domain.setdefault(i.get("domain"), []).append(i)
    order = list(by_domain)  # plan order of each domain's first finding

    def best_in(domain: str) -> dict:
        # Stalest finding first; plan order (stable sort) breaks ties.
        return sorted(by_domain[domain], key=lambda i: -finding_age(i))[0]

    def rank_domains(domains: list[str]) -> list[str]:
        return sorted(domains, key=lambda d: (-domain_age.get(d, never), order.index(d)))

    first_reopened = [d for d in order if d in reopened]
    rotating = rank_domains([d for d in order
                             if d not in reopened
                             and domain_age.get(d, never) >= NARRATIVE_FOCUS_COOLDOWN])
    queue = first_reopened + rotating
    if not queue:
        queue = rank_domains(order)
    want = NARRATIVE_MAX_FOCUS if first_reopened else 1
    chosen: list[dict] = []
    for d in queue[:want]:
        # A reopened domain leads with its most important finding: the new
        # result is the news, whichever finding led last time.
        chosen.append(by_domain[d][0] if d in reopened else best_in(d))
    return chosen


def last_time_on(recent_focus: list[dict[str, Any]], domain: Optional[str],
                 skip_newest: bool = True) -> Optional[dict[str, Any]]:
    """The most recent earlier brief (not yesterday's, which goes in whole)
    that led with `domain`."""
    for f in recent_focus[1 if skip_newest else 0:]:
        if domain and domain in (f.get("domains") or []) and f.get("content"):
            return f
    return None


def narrative_focus_record(focus: list[dict]) -> str:
    """What is stored on life_narrative.focus: domain slugs and opaque keys.
    A finding whose title mentions APOE leaves no key, so nothing derived
    from APOE text is stored even as a hash."""
    from .disclosure import mentions_apoe
    return json.dumps({
        "domains": list(dict.fromkeys(i["domain"] for i in focus if i.get("domain") in DOMAIN_SLUGS)),
        "keys": [life_insight_key(i.get("title") or "") for i in focus
                 if not mentions_apoe(i.get("title") or "")],
    })


def _store_narrative(conn, user_id: Any, narrative: str, focus_json: str) -> None:
    """Replace the current brief, keeping the old one in history.

    With `focus` if the column is there; without it if m266 hasn't applied
    (its 10-second lock timeout can fail a boot), so a missing column costs
    the rotation one night rather than costing the run its findings.
    """
    use_sp = _is_postgres_conn(conn)
    if use_sp:
        conn.execute("SAVEPOINT narr_store")
    try:
        conn.execute("""
            INSERT INTO life_narrative_history (user_id, content, generated_at, focus)
            SELECT user_id, content, generated_at, focus FROM life_narrative
            WHERE user_id = ?
        """, [user_id])
        conn.execute("""
            INSERT INTO life_narrative (user_id, content, generated_at, focus)
            VALUES (?, ?, CURRENT_TIMESTAMP, ?)
            ON CONFLICT (user_id) DO UPDATE SET
                content = EXCLUDED.content,
                generated_at = CURRENT_TIMESTAMP,
                focus = EXCLUDED.focus
        """, [user_id, narrative, focus_json])
        if use_sp:
            conn.execute("RELEASE SAVEPOINT narr_store")
        return
    except Exception as e:
        if not use_sp:
            raise
        conn.execute("ROLLBACK TO SAVEPOINT narr_store")
        conn.execute("RELEASE SAVEPOINT narr_store")
        logger.warning("life_insights: storing focus failed (%s); storing without it",
                       type(e).__name__)
    conn.execute("""
        INSERT INTO life_narrative_history (user_id, content, generated_at)
        SELECT user_id, content, generated_at FROM life_narrative
        WHERE user_id = ?
    """, [user_id])
    conn.execute("""
        INSERT INTO life_narrative (user_id, content, generated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT (user_id) DO UPDATE SET
            content = EXCLUDED.content,
            generated_at = CURRENT_TIMESTAMP
    """, [user_id, narrative])


def _sanitize_narrative_links(text: str, allowed_urls: set[str]) -> str:
    """Keep only markdown links whose target is in `allowed_urls`; strip the rest to plain label text."""
    canonical_allowed = {_canonical_internal_url(u): u for u in allowed_urls if _canonical_internal_url(u)}

    def _replace(m: re.Match) -> str:
        label, raw_url = m.group(1), m.group(2)
        canon = _canonical_internal_url(raw_url)
        if canon and canon in canonical_allowed:
            return f"[{label}]({canonical_allowed[canon]})"
        return label

    return _NARRATIVE_LINK.sub(_replace, text)

# Fixed wording for anything that reaches the run's error_message or a log:
# an exception from a run can quote the reply, which can quote the record.
_NO_REPLY = "Claude couldn't answer this time. Try again later."

# How often a long call reports that it is still alive. Well under
# RUN_STALE_SECONDS so the healer never sees a working run go quiet.
HEARTBEAT_SECONDS = 60

# The broker's ceiling on one run (MAX_TIMEOUT_S in claude-tenant-broker.py).
MAX_TIMEOUT_MS = 900_000

# Whole-record synthesis and narrative prose run on Opus 5.5 rather than the
# CLI's Sonnet default.
_LIFE_INSIGHTS_MODEL = "claude-opus-5-5"


def _fence(data: Any) -> str:
    return json.dumps(data, default=str)


def _ask(prompt: str, data: str = "", timeout_ms: int = MAX_TIMEOUT_MS,
         fmt: str = _JSON_FORMAT, heartbeat: Optional[Callable[[], None]] = None,
         attempts: int = 2, model: str = _LIFE_INSIGHTS_MODEL, *,
         user_id: int, conn=None) -> str:
    """One tool-less extract run (HUD-136): `prompt` is the request, `data`
    the record, fenced and with its end marker escaped by extract_text. No
    MCP tools, no operator session, one turn.

    `heartbeat` is called every HEARTBEAT_SECONDS for as long as this is
    waiting. Without it a step that legitimately takes longer than
    RUN_STALE_SECONDS gets marked failed by the healer while it is still
    working.

    `attempts`: a retry earns its place for a transient failure (a busy
    slot) and is pure cost for a prompt that ran out of time, so the
    narrative passes 1.

    `conn` is the run's own connection, and its transaction ends here, before
    the wait, so a run never holds locks for the minutes the model takes
    (HUD-89).
    """
    from . import claude_extract
    from . import claude_tenants as ct

    if conn is not None:
        conn.commit()

    stop = threading.Event()

    def _beat() -> None:
        while not stop.wait(HEARTBEAT_SECONDS):
            if stop.is_set():
                break
            try:
                heartbeat()
            except Exception:
                logger.warning("life_insights: heartbeat raised", exc_info=True)

    beater: Optional[threading.Thread] = None
    if heartbeat is not None:
        # Daemon: a heartbeat must never be the reason the process cannot exit.
        from . import db_context
        beater = db_context.spawn_inheriting(_beat, name="life-insights-heartbeat")

    try:
        last: Optional[Exception] = None
        for attempt in range(1, attempts + 1):
            try:
                return asyncio.run(claude_extract.extract_text(
                    prompt, data,
                    user_id=user_id,
                    timeout_ms=min(timeout_ms, MAX_TIMEOUT_MS),
                    format_hint=fmt,
                    feature="life_insights",
                    system=ct.EXTRACT_ANALYSIS_SYSTEM,
                    model=model,
                ))
            except Exception as e:
                # The type only: the text can quote the reply.
                logger.warning("life_insights: attempt %d/%d failed (%s)",
                               attempt, attempts, type(e).__name__)
                last = e
                if signin_expired(e):
                    break   # no retry fixes a login
                if attempt < attempts:
                    time.sleep(60)
        # `from last` keeps the cause for signin_expired; the text stays fixed.
        raise RuntimeError(_NO_REPLY) from last
    finally:
        stop.set()
        # Wait out a beat already in flight, so none lands after the call
        # has returned (HUD-137). Bounded: a hung heartbeat can't hold the run.
        if beater is not None:
            beater.join(timeout=5)


def _still(conn, user_id, recorded: str) -> str:
    """The provenance to record after another stretch of the run: "show" once
    the preference has read "show" at any point, else what it was."""
    from .disclosure import apoe_disclosure
    return "show" if recorded == "show" or apoe_disclosure(conn, user_id) == "show" else recorded


_RUN_ERRORS = frozenset({_NO_REPLY, "could not read the plan", "the plan came back empty",
                         "no insights survived citation checking", SIGNIN_EXPIRED_MESSAGE})


def _clean_candidates(items: Any) -> list[dict]:
    """The plan held to its shape: at most 12 candidates, strings of bounded
    length, known domains. They go back to the model as data in pass two."""
    if not isinstance(items, list):
        raise ValueError("not a list")
    out = []
    for c in items[:12]:
        if not isinstance(c, dict):
            continue
        title, why = c.get("title"), c.get("why") or ""
        domain = c.get("domain") if c.get("domain") in DOMAIN_SLUGS else "data-gaps"
        if not isinstance(title, str) or not title.strip() or len(title) > 300:
            continue
        if not isinstance(why, str):
            why = ""
        threads = c.get("threads") if isinstance(c.get("threads"), list) else []
        entry: dict[str, Any] = {
            "title": title.strip(), "domain": domain, "why": why[:600],
            "threads": [t[:200] for t in threads[:8] if isinstance(t, str)],
        }
        raw_ck = c.get("correlation_keys") if isinstance(c.get("correlation_keys"), list) else []
        ck_clean = [k.strip()[:64] for k in raw_ck[:8] if isinstance(k, str) and k.strip()]
        if ck_clean:
            entry["correlation_keys"] = list(dict.fromkeys(ck_clean))
        out.append(entry)
    return out


def _generate(user_id: str) -> None:
    from ..database import get_db_connection

    conn = get_db_connection()
    try:
        # A cancel that arrived after the last run ended must not kill this
        # one before it has done anything.
        _clear_cancel(user_id)
        _set_run(user_id, status="generating", progress=5,
                 progress_message="Taking stock of what's on record…",
                 error_message=None)
        # The preference this run's inputs were read under, recorded on every
        # insight it writes (HUD-109 provenance): text generated while APOE
        # was hidden had no APOE input.
        from .disclosure import apoe_disclosure
        apoe_at_generation = apoe_disclosure(conn, user_id)
        orientation = build_orientation(conn, user_id, apoe_value=apoe_at_generation)
        _stop_if_cancelled(user_id)
        # The figures, gathered here rather than queried by the model: the
        # extract path has no tools (HUD-136).
        record = build_context(conn, user_id, apoe_value=apoe_at_generation)
        data = {"orientation": orientation, "record": record}
        logger.info("life_insights: data %d chars over %d streams",
                    len(_fence(data)), len(orientation.get("coverage", {})))

        # Pass one: what is worth writing about. Cheap and quick, and it is
        # what lets the bar mean something — before this the whole run was one
        # call, so progress sat at 25% until it jumped to 100%, which tells you
        # nothing about whether to keep waiting.
        _set_run(user_id, progress=10,
                 progress_message="Deciding what's worth saying…")
        beat = lambda: _touch_run(user_id)
        plan_reply = _ask(_PLAN_PROMPT.format(domains=", ".join(sorted(DOMAIN_SLUGS))),
                          _fence(data), heartbeat=beat, user_id=user_id, conn=conn)
        try:
            candidates = _clean_candidates(_parse_insights(plan_reply))
        except Exception:
            raise RuntimeError("could not read the plan") from None
        if not candidates:
            raise RuntimeError("the plan came back empty")
        logger.info("life_insights: %d candidates planned", len(candidates))

        # Pass two: write them, a few at a time, so progress counts something
        # that is actually happening.
        batches = [candidates[i:i + WRITE_BATCH]
                   for i in range(0, len(candidates), WRITE_BATCH)]
        insights: list[dict] = []
        for n, batch in enumerate(batches):
            _stop_if_cancelled(user_id)
            _set_run(
                user_id,
                progress=20 + int(70 * n / len(batches)),
                progress_message=(f"Writing {n * WRITE_BATCH + 1}"
                                  f"–{min((n + 1) * WRITE_BATCH, len(candidates))}"
                                  f" of {len(candidates)}…"),
            )
            try:
                reply = _ask(
                    _WRITE_PROMPT
                    + _PROMPT.format(domains=", ".join(sorted(DOMAIN_SLUGS)),
                                     refs=", ".join(sorted(DATA_REFS))),
                    _fence({"findings_to_write": batch, **data}),
                    heartbeat=beat, user_id=user_id, conn=conn,
                )
                apoe_at_generation = _still(conn, user_id, apoe_at_generation)
            except Exception as e:
                # One bad batch costs its findings, not the run.
                logger.warning("life_insights: batch %d failed (%s)", n + 1, type(e).__name__)
                continue
            try:
                for rawi in _parse_insights(reply)[:2 * WRITE_BATCH]:
                    cleaned = _clean_insight(rawi, data)
                    if cleaned:
                        insights.append(cleaned)
            except Exception as e:
                logger.warning("life_insights: batch %d parse failed (%s)", n + 1, type(e).__name__)

        _set_run(user_id, progress=88, progress_message="Checking citations…")
        if not insights:
            raise RuntimeError("no insights survived citation checking")

        # Pass three: the story the findings are evidence for.
        _set_run(user_id, progress=92, progress_message="Writing the story…")
        narrative = None
        focus: list[dict] = []
        try:
            # Include verified evidence to ground quantitative claims.
            def _with_evidence(i: dict) -> dict:
                return {"title": i["title"], "verdict": i["verdict"],
                        "evidence": [{"domain": e["domain"], "detail": e["detail"],
                                      "verified": (e.get("result") or "")[:240]}
                                     for e in json.loads(i["evidence"])]}

            # Yesterday's brief in full (the clipped excerpts showed only its
            # opening, so the later paragraphs were the ones that repeated);
            # older ones only as the domains they led with.
            _stop_if_cancelled(user_id)
            prev = _load_recent_narratives(
                conn, user_id, apoe_value=apoe_at_generation, limit=1,
                max_chars=PREVIOUS_NARRATIVE_MAX_CHARS,
                total_chars=PREVIOUS_NARRATIVE_MAX_CHARS)
            recent_focus, since = _load_recent_focus(conn, user_id)
            changes = build_changes_since(conn, user_id, since)
            focus = select_focus(insights, recent_focus, changes)
            from .disclosure import mentions_apoe
            last_time = last_time_on(recent_focus, focus[0].get("domain") if focus else None)
            if last_time and apoe_at_generation != "show" and mentions_apoe(last_time["content"]):
                last_time = None
            focus_ids = {id(i) for i in focus}
            available_links, allowed_urls = _build_narrative_links(
                conn, user_id, record, apoe_value=apoe_at_generation)
            narrative_data = {
                "focus_findings": [_with_evidence(i) for i in focus],
                "other_findings": [_with_evidence(i) for i in insights
                                   if id(i) not in focus_ids],
                "changes_since_last": changes,
                "available_links": available_links,
            }
            if prev:
                narrative_data["previous_narrative"] = prev[0]
            if recent_focus:
                narrative_data["earlier_focus"] = [
                    {"written": f["written"], "domains": f["domains"]} for f in recent_focus]
            if last_time:
                narrative_data["last_time_on_this_topic"] = {
                    "written": last_time["written"],
                    "content": _clip_narrative_excerpt(last_time["content"],
                                                       PREVIOUS_NARRATIVE_MAX_CHARS)}
            length_rule = (ACTIVE_LENGTH_RULE if discrete_changes(changes)
                           else QUIET_LENGTH_RULE)
            # Domains name what a brief was about (mental health, say):
            # debug only, never in the default log.
            logger.debug("life_insights: narrative focus %s, %d change kinds",
                         [i.get("domain") for i in focus], len(changes))
            # No orientation and no record: the findings carry their own
            # verified figures, and the narrative uses only those.
            narrative = _ask(
                _NARRATIVE_PROMPT.replace("{length_rule}", length_rule),
                _fence(narrative_data),
                # Seven minutes, one attempt. With the querying gone this is
                # now a smaller job than an insight batch — those return in
                # 60-100s — so a ceiling in the tens of minutes was measuring
                # the wrong thing. One attempt, because a re-send of a prompt
                # that just ran out of time runs out of time again.
                timeout_ms=420_000,
                fmt=_PROSE_FORMAT,
                heartbeat=beat, user_id=user_id, conn=conn,
                attempts=1,
            ).strip()
            # A model that ignores "prose only" and returns JSON has misread the
            # task; better no narrative than a serialised object on the page.
            # Allow a paragraph that begins with an inline `[label](/path)` link.
            looks_like_json = narrative.startswith("{") or (
                narrative.startswith("[") and not _NARRATIVE_LINK.match(narrative)
            )
            if looks_like_json or not 200 <= len(narrative) <= 8000:
                logger.warning("life_insights: narrative looked wrong, dropping it")
                narrative = None
            else:
                narrative = _sanitize_narrative_links(narrative, allowed_urls)
        except Exception as e:
            # The findings are the product; the story is the lead. Losing the
            # lead is not losing the run.
            logger.warning("life_insights: narrative failed (%s)", type(e).__name__)

        _set_run(user_id, progress=96, progress_message="Saving…")
        if narrative:
            # Keep the one being replaced. A narrative that can see what it
            # said last time can say what has changed; without a record it can
            # only ever describe a moment.
            _store_narrative(conn, user_id, narrative, narrative_focus_record(focus))
        else:
            # Don't leave last run's story sitting over this run's findings.
            conn.execute("DELETE FROM life_narrative WHERE user_id = ?",
                         [user_id])
        # If the preference read "show" at any point of the run, the run is
        # recorded as generated under "show" (fail closed).
        apoe_at_generation = _still(conn, user_id, apoe_at_generation)
        # Keep the set being replaced. Generation is DELETE-then-INSERT, so
        # without this a daily schedule quietly destroys a reading a day, and
        # the useful question about a finding — when did this first appear, is
        # it still here — becomes unanswerable.
        conn.execute("""
            INSERT INTO life_insights_history
                (user_id, run_at, domain, title, verdict, confidence, body,
                 action, evidence, data_refs)
            SELECT user_id, generated_at, domain, title, verdict, confidence,
                   body, action, evidence, data_refs
            FROM life_insights WHERE user_id = ?
        """, [user_id])
        conn.execute("DELETE FROM life_insights WHERE user_id = ?", [user_id])
        for ins in insights:
            conn.execute("""
                INSERT INTO life_insights
                    (user_id, domain, title, verdict, confidence, leverage,
                     body, action, evidence, data_refs, correlation_keys, rank,
                     apoe_disclosure_at_generation)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [user_id, ins["domain"], ins["title"], ins["verdict"],
                  ins["confidence"], ins["leverage"], ins["body"], ins["action"],
                  ins["evidence"], ins["data_refs"], ins.get("correlation_keys", "[]"),
                  ins["rank"], apoe_at_generation])
        conn.commit()

        # Say when the story is missing. A run that drops the narrative and
        # reports only "11 insights across 9 domains" reads as a complete
        # success, so the absence has to be noticed by the reader and asked
        # about — which is exactly how this surfaced.
        done_msg = (f"{len(insights)} insights across "
                    f"{len({i['domain'] for i in insights})} domains")
        if not narrative:
            done_msg += " · no narrative this time"
        _set_run(user_id, status="complete", progress=100,
                 progress_message=done_msg)
        conn.execute("UPDATE life_insights_runs SET completed_at = CURRENT_TIMESTAMP "
                     "WHERE user_id = ?", [user_id])
        conn.commit()
        logger.info("life_insights: stored %d insights", len(insights))
    except RunCancelled:
        # Not a failure, and not dressed as one. Findings written before the
        # cancel are already committed and stay — the run stopped, it did not
        # unravel.
        logger.info("life_insights: run cancelled for %s", user_id)
        _set_run(user_id, status="failed",
                 error_message=f"{CANCELLED_PREFIX} Anything already written was kept; "
                               "press Regenerate to start again.")
        _clear_cancel(user_id)
    except Exception as e:
        # Our own RuntimeError wording is fixed and safe to show; anything
        # else gets its type in the log and the fixed message on the page.
        logger.error("life_insights generation failed (%s)", type(e).__name__)
        if signin_expired(e):
            msg = SIGNIN_EXPIRED_MESSAGE
        else:
            msg = str(e) if isinstance(e, RuntimeError) and str(e) in _RUN_ERRORS else _NO_REPLY
        _set_run(user_id, status="failed", error_message=msg)
        _clear_cancel(user_id)
    finally:
        conn.close()


def start_generation(user_id: str) -> bool:
    """Kick the background job. False if one is already running."""
    from ..database import get_db_connection
    conn = get_db_connection()
    try:
        heal_stale_run(conn, user_id)
        row = conn.execute(
            "SELECT status FROM life_insights_runs WHERE user_id = ?",
            [user_id]).fetchone()
        if row and row["status"] == "generating":
            return False
    finally:
        conn.close()
    # started_at is written by the INSERT, which does nothing on conflict — so
    # without this the second run's clock counts from the first run's start.
    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO life_insights_runs
                (user_id, status, progress, progress_message, started_at)
            VALUES (?, 'generating', 0, 'Starting…', CURRENT_TIMESTAMP)
            ON CONFLICT (user_id) DO UPDATE SET
                status = 'generating', progress = 0,
                progress_message = 'Starting…', error_message = NULL,
                started_at = CURRENT_TIMESTAMP, completed_at = NULL,
                updated_at = CURRENT_TIMESTAMP
        """, [user_id])
        conn.commit()
    finally:
        conn.close()
    _spawn_generation(user_id)
    return True


def start_daily_generation(email: str) -> Optional[dict[str, Any]]:
    """Start a daily life insights run for the account named by cron.

    Looks up the account under `cron.find_person` and binds that person's
    `db_context` before `start_generation` touches `life_insights_runs` so
    strict RLS enforcement accepts the claim.
    """
    from . import cron_lookup, db_context

    row = cron_lookup.person_by_address(email)
    if not row:
        return None
    uid = int(row["id"])
    with db_context.as_user(uid):
        started = start_generation(uid)
    return {"started": started, "user_id": uid}


def _spawn_generation(user_id) -> None:
    """Run _generate in its own process, in its own session.

    It used to be a thread inside uvicorn, and a run takes ten to twenty
    minutes — so any hot reload (every server-reload.sh, every push the server
    pulls) killed it partway, and the healer later marked it "stopped without
    finishing". A process in a new session isn't the reload's to kill. It
    inherits this process's environment (DATABASE_URL and the rest), which is
    also why the daily job asks the app to start a run rather than starting
    Python from cron, where none of that exists. A machine restart (fly
    deploy) still ends it; the healer reports that as before.
    """
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    log_dir = Path("/data/logs") if Path("/data/logs").is_dir() else Path("/tmp")
    with open(log_dir / "life-insights-run.log", "ab") as log:
        subprocess.Popen(
            [sys.executable, "-m", "backend.services.life_insights", "--generate", str(user_id)],
            cwd=str(root), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True, close_fds=True,
        )


if __name__ == "__main__":
    # `python -m backend.services.life_insights --generate <user_id>`: the
    # detached run started by _spawn_generation.
    import sys as _sys
    if len(_sys.argv) == 3 and _sys.argv[1] == "--generate":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
        from .secret_scrub import install_log_scrubbing
        install_log_scrubbing()
        from .background_work import register_process
        # Counted on /health while it runs, so a ship waits for it (HUD-350).
        from . import db_context
        with register_process(f"life-insights-{int(_sys.argv[2])}"), db_context.as_user(int(_sys.argv[2])):
            _generate(int(_sys.argv[2]))
