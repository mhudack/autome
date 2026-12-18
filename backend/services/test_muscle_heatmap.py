#!/usr/bin/env python3
"""Unit tests for backend/services/muscle_heatmap.py (pure rules + SQL scoping).

Run: .venv/bin/python backend/services/test_muscle_heatmap.py
"""

import os
import re
import sys
from datetime import date, datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.services import muscle_heatmap as mh

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def _by_id(window: dict) -> dict[str, dict]:
    return {m["id"]: m for m in window["muscles"]}


def test_canonical_taxonomy() -> None:
    expected = (
        "chest", "shoulders", "biceps", "forearms", "abs", "obliques", "quads", "calves",
        "traps", "upper_back", "lats", "triceps", "lower_back", "glutes", "hamstrings",
    )
    check("canonical taxonomy has exact 15 muscles in deterministic order",
          mh.CANONICAL_MUSCLE_IDS == expected, mh.CANONICAL_MUSCLE_IDS)
    check("every exercise rule uses only valid canonical IDs with zero primary/secondary overlap",
          all(
              set(p).issubset(expected)
              and set(s).issubset(expected)
              and not (set(p) & set(s))
              for _pat, p, s in mh._EXERCISE_RULES
          ))
    check("every cardio profile uses only valid canonical IDs with zero primary/secondary overlap",
          all(
              set(p).issubset(expected)
              and set(s).issubset(expected)
              and not (set(p) & set(s))
              for _lbl, _t, p, s in mh._CARDIO_PROFILES.values()
          ))


def test_exercise_biomechanics_mapping() -> None:
    cases = [
        ("Bench Press (Barbell)", None, None, ("chest",), ("shoulders", "triceps")),
        ("Incline Dumbbell Press", "Chest", "Upper Chest", ("chest",), ("shoulders", "triceps")),
        ("Close Grip Bench Press", "Arms", "Triceps", ("triceps",), ("chest", "shoulders")),
        ("Cable Fly", "Chest", "Chest", ("chest",), ()),
        ("Rear Delt Fly", "Shoulders", "Rear Delts", ("upper_back",), ("shoulders",)),
        ("Face Pull", "Back", "Rear Delts", ("upper_back",), ("shoulders", "traps")),
        ("Overhead Press (Barbell)", "Shoulders", "Front Delts", ("shoulders",), ("triceps", "traps")),
        ("Lateral Raise", "Shoulders", "Side Delts", ("shoulders",), ()),
        ("Upright Row", "Shoulders", "Side Delts", ("shoulders",), ("traps", "biceps")),
        ("Pull Up", "Back", "Lats", ("lats",), ("upper_back", "biceps", "forearms")),
        ("Lat Pulldown (Cable)", "Back", "Lats", ("lats",), ("upper_back", "biceps")),
        ("Straight-Arm Pulldown", "Back", "Lats", ("lats",), ()),
        ("Bent Over Row (Barbell)", "Back", "Upper Back", ("upper_back",), ("lats", "biceps", "lower_back")),
        ("Seated Cable Row", "Back", "Upper Back", ("upper_back",), ("lats", "biceps")),
        ("Shrug", "Back", "Traps", ("traps",), ("forearms",)),
        ("Barbell Curl", "Arms", "Biceps", ("biceps",), ()),
        ("Hammer Curl", "Arms", "Biceps", ("biceps",), ("forearms",)),
        ("Incline Bench Curl", "Arms", "Biceps", ("biceps",), ()),
        ("Bench Curl", "Arms", "Biceps", ("biceps",), ()),
        ("Incline Press (Dumbbell)", "Chest", "Upper Chest", ("chest",), ("shoulders", "triceps")),
        ("Reverse Barbell Curl", "Arms", "Forearms", ("forearms",), ("biceps",)),
        ("Wrist Curl", "Arms", "Forearms", ("forearms",), ()),
        ("Leg Curl", "Legs", "Hamstrings", ("hamstrings",), ()),
        ("McGill Curl-Up", "Core", "Abs", ("abs",), ()),
        ("Skull Crusher", "Arms", "Triceps", ("triceps",), ()),
        ("Tricep Kickback", "Arms", "Triceps", ("triceps",), ()),
        ("Glute Kickback", "Legs", "Glutes", ("glutes",), ()),
        ("Cable Glute Kickback", "Legs", "Glutes", ("glutes",), ()),
        ("Hip Abduction", "Legs", "Glutes", ("glutes",), ()),
        ("Seated Hip Abduction", "Legs", "Glutes", ("glutes",), ()),
        ("Hip Adduction", "Legs", "Quads", ("quads",), ("glutes",)),
        ("Tricep Dip", "Arms", "Triceps", ("triceps",), ("chest", "shoulders")),
        ("Chest Dip", "Chest", "Lower Chest", ("chest",), ("triceps", "shoulders")),
        # Pluralized exercise names (common user-logged spellings)
        ("Pull-Ups", None, None, ("lats",), ("upper_back", "biceps", "forearms")),
        ("Chin-Ups", None, None, ("lats",), ("upper_back", "biceps", "forearms")),
        ("Push-Ups", None, None, ("chest",), ("shoulders", "triceps")),
        ("Bulgarian Split Squats", None, None, ("quads",), ("glutes",)),
        ("Walking Lunges", None, None, ("quads",), ("glutes",)),
        ("Dumbbell Rows", None, None, ("upper_back",), ("lats", "biceps")),
        ("Face Pulls", None, None, ("upper_back",), ("shoulders", "traps")),
        ("Lateral Raises", None, None, ("shoulders",), ()),
        ("Biceps Curls", None, None, ("biceps",), ()),
        ("Leg Curls", None, None, ("hamstrings",), ()),
        ("Skull Crushers", None, None, ("triceps",), ()),
        ("Triceps Pushdowns", None, None, ("triceps",), ()),
        ("Calf Raises", None, None, ("calves",), ()),
        ("Hip Thrusts", None, None, ("glutes",), ("hamstrings",)),
        ("RDLs", None, None, ("hamstrings", "glutes"), ("lower_back", "forearms")),
        ("Dumbbell Shrugs", None, None, ("traps",), ("forearms",)),
        ("Cable Crunches", None, None, ("abs",), ()),
        ("Hanging Leg Raises", None, None, ("abs",), ("obliques",)),
        ("Dumbbell Flies", None, None, ("chest",), ()),
        ("Kettlebell Swings", None, None, ("glutes",), ("hamstrings", "lower_back")),
        ("Back Extensions", None, None, ("lower_back",), ("glutes", "hamstrings")),
        ("Squat (Barbell)", "Legs", "Quads", ("quads",), ("glutes", "lower_back")),
        ("Front Squat (Barbell)", "Legs", "Quads", ("quads",), ("glutes", "upper_back")),
        ("Leg Press", "Legs", "Quads", ("quads",), ("glutes",)),
        ("Bulgarian Split Squat", "Legs", "Quads", ("quads",), ("glutes",)),
        ("Leg Extension", "Legs", "Quads", ("quads",), ()),
        ("Deadlift (Barbell)", "Back", "Lower Back", ("hamstrings", "glutes"), ("lower_back", "traps", "forearms", "quads")),
        ("Sumo Deadlift (Barbell)", "Legs", "Quads", ("glutes", "quads"), ("hamstrings", "lower_back", "traps", "forearms")),
        ("Trap Bar Deadlift", "Back", None, ("quads", "glutes"), ("hamstrings", "lower_back", "traps", "forearms")),
        ("Romanian Deadlift (Barbell)", "Legs", "Hamstrings", ("hamstrings", "glutes"), ("lower_back", "forearms")),
        ("Hip Thrust (Barbell)", "Legs", "Glutes", ("glutes",), ("hamstrings",)),
        ("Back Extension", "Back", "Lower Back", ("lower_back",), ("glutes", "hamstrings")),
        ("Calf Raise (Standing)", "Legs", "Calves", ("calves",), ()),
        ("Plank", "Core", "Abs", ("abs",), ("obliques",)),
        ("Side Plank", "Core", "Obliques", ("obliques",), ("abs",)),
        ("Copenhagen Plank", "Core", "Obliques", ("obliques",), ("abs",)),
        ("Pallof Press", "Core", "Obliques", ("obliques",), ("abs",)),
        ("Farmer's Carry", None, None, ("forearms", "traps"), ("obliques", "abs")),
        ("Suitcase Carry", None, None, ("obliques", "forearms"), ("traps", "abs")),
        ("Trap Bar Shrug", None, None, ("traps",), ("forearms",)),
        # Library fallback for a custom exercise with an unrecognized name
        ("Custom Mystery Iso", "Legs", "Glutes", ("glutes",), ()),
        ("Custom Mystery Back", "Back", None, ("lats",), ("upper_back", "biceps")),
        # Warmup and Cardio categories excluded from strength mapping
        ("Foam Roll Mobility", "Warmup", None, (), ()),
        ("Running", "Cardio", "Full Body", (), ()),
    ]
    for ex_name, cat, mg, exp_p, exp_s in cases:
        got = mh.map_exercise_muscles(ex_name, cat, mg)
        check(f"maps {ex_name}", got == (exp_p, exp_s), f"got={got} expected={(exp_p, exp_s)}")


def test_rolling_7d_and_14d_boundaries() -> None:
    today = date(2026, 12, 7)
    # 7d window:  2026-12-01 .. 2026-12-07 inclusive
    # 14d window: 2026-11-24 .. 2026-12-07 inclusive
    sets = [
        # Day 0 (today): included in 7d & 14d
        {"workout_id": 1, "day": "2026-12-07", "exercise_name": "Bench Press", "set_type": "working", "weight_kg": 80, "reps": 8},
        # Day -6 (2026-12-01): exact lower boundary of 7d -> included in 7d & 14d
        {"workout_id": 2, "day": "2026-12-01", "exercise_name": "Bench Press", "set_type": "working", "weight_kg": 80, "reps": 8},
        # Day -7 (2026-11-30): excluded from 7d, included in 14d
        {"workout_id": 3, "day": "2026-11-30", "exercise_name": "Bench Press", "set_type": "working", "weight_kg": 80, "reps": 8},
        # Day -13 (2026-11-24): exact lower boundary of 14d -> included in 14d only
        {"workout_id": 4, "day": "2026-11-24", "exercise_name": "Squat (Barbell)", "set_type": "working", "weight_kg": 100, "reps": 5},
        # Day -14 (2026-11-23): outside both windows -> excluded
        {"workout_id": 5, "day": "2026-11-23", "exercise_name": "Squat (Barbell)", "set_type": "working", "weight_kg": 100, "reps": 5},
        # Future day (+1): excluded from both windows
        {"workout_id": 6, "day": "2026-12-08", "exercise_name": "Bench Press", "set_type": "working", "weight_kg": 80, "reps": 8},
    ]
    res = mh.compute_muscle_heatmap(sets, [], [], {}, today)
    w7 = res["windows"]["7"]
    w14 = res["windows"]["14"]

    check("7d window dates are [today-6 .. today]",
          w7["start_date"] == "2026-12-01" and w7["end_date"] == "2026-12-07", (w7["start_date"], w7["end_date"]))
    check("14d window dates are [today-13 .. today]",
          w14["start_date"] == "2026-11-24" and w14["end_date"] == "2026-12-07", (w14["start_date"], w14["end_date"]))

    m7 = _by_id(w7)
    m14 = _by_id(w14)
    check("7d includes day 0 and day -6 only (2 chest sets, 0 quad sets)",
          m7["chest"]["direct_sets"] == 2 and m7["quads"]["direct_sets"] == 0 and w7["workout_count"] == 2,
          (m7["chest"], m7["quads"], w7["workout_count"]))
    check("14d includes day -7 and day -13, excludes day -14 and future (3 chest, 1 quad)",
          m14["chest"]["direct_sets"] == 3 and m14["quads"]["direct_sets"] == 1 and w14["workout_count"] == 4,
          (m14["chest"], m14["quads"], w14["workout_count"]))
    check("days_since is 0 for today's chest and 13 for day -13 quads",
          m7["chest"]["days_since"] == 0 and m14["quads"]["days_since"] == 13,
          (m7["chest"]["days_since"], m14["quads"]["days_since"]))


def test_warmups_bodyweight_timed_and_weighting() -> None:
    today = date(2026, 12, 7)
    sets = [
        # 4 working Bench Press sets -> chest 4 direct, triceps 2.0 secondary, shoulders 2.0 secondary
        *[
            {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Bench Press", "set_type": "working", "weight_kg": 100, "reps": 5}
            for _ in range(4)
        ],
        # 2 warmup Bench Press sets -> must be excluded
        {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Bench Press", "set_type": "warmup", "weight_kg": 60, "reps": 8},
        {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Bench Press", "set_type": "working", "is_warmup_exercise": True, "weight_kg": 60, "reps": 8},
        # 1 placeholder empty set -> must be excluded
        {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Bench Press", "set_type": "working", "weight_kg": None, "reps": None, "duration_seconds": None, "distance_meters": None},
        # 1 failure set -> counts as hard set
        {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Tricep Pushdown", "set_type": "failure", "weight_kg": 30, "reps": 12},
        # Bodyweight Pull Up (weight_kg=None, reps=10) -> must count!
        {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Pull Up", "set_type": "working", "weight_kg": None, "reps": 10},
        {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Pull Up", "set_type": "working", "weight_kg": 0, "reps": 8},
        # Timed Plank & timed Crunch (weight_kg=None, reps=None, duration_seconds=60) -> must count as abs, NOT cardio "run"!
        {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Plank", "set_type": "working", "weight_kg": None, "reps": None, "duration_seconds": 60},
        {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Crunch", "set_type": "working", "weight_kg": None, "reps": None, "duration_seconds": 60},
        # Timed Barbell Row hold -> must count as upper_back, NOT cardio "rowing"!
        {"workout_id": 10, "day": "2026-12-06", "exercise_name": "Barbell Row", "set_type": "working", "weight_kg": None, "reps": None, "duration_seconds": 45},
    ]
    res = mh.compute_muscle_heatmap(sets, [], [], {}, today)
    m7 = _by_id(res["windows"]["7"])

    check("warmups and placeholders excluded from chest (4 direct sets, 2000 kg)",
          m7["chest"]["direct_sets"] == 4
          and m7["chest"]["effective_sets"] == 4.0
          and m7["chest"]["volume_kg"] == 2000.0
          and m7["chest"]["level"] == "moderate",
          m7["chest"])
    check("triceps combines 1 direct failure set + 2.0 secondary bench sets = 3.0 effective sets (light under 4/9/15)",
          m7["triceps"]["direct_sets"] == 1
          and m7["triceps"]["secondary_sets"] == 2.0
          and m7["triceps"]["effective_sets"] == 3.0
          and m7["triceps"]["level"] == "light"
          and m7["triceps"]["volume_kg"] == 1360.0,  # 360 direct + 0.5*2000 secondary
          m7["triceps"])
    check("bodyweight pull-ups (weight_kg None/0) count toward lats without dropping",
          m7["lats"]["direct_sets"] == 2 and m7["lats"]["volume_kg"] == 0.0,
          m7["lats"])
    check("timed Plank and Crunch count toward abs (never misclassified as cardio running)",
          m7["abs"]["direct_sets"] == 2 and m7["abs"]["cardio_minutes"] == 0,
          m7["abs"])
    check("timed Barbell Row counts toward upper_back (never misclassified as cardio rowing)",
          m7["upper_back"]["direct_sets"] == 1 and m7["upper_back"]["cardio_minutes"] == 0,
          m7["upper_back"])


def test_intensity_thresholds_7d_vs_14d() -> None:
    # Large muscle (chest): 7d thresholds 4 / 10 / 16; 14d thresholds 8 / 20 / 32
    _, lvl_none = mh.score_muscle_load("chest", 0.0, 0.0, 7)
    _, lvl_light = mh.score_muscle_load("chest", 3.5, 0.0, 7)
    _, lvl_mod = mh.score_muscle_load("chest", 6.0, 0.0, 7)
    _, lvl_high = mh.score_muscle_load("chest", 12.0, 0.0, 7)
    _, lvl_peak = mh.score_muscle_load("chest", 16.0, 0.0, 7)
    check("chest 7d levels match 4/10/16 landmarks",
          (lvl_none, lvl_light, lvl_mod, lvl_high, lvl_peak) == ("none", "light", "moderate", "high", "peak"),
          (lvl_none, lvl_light, lvl_mod, lvl_high, lvl_peak))

    # Same 12 effective sets over 14 days is moderate (not high!)
    i14, lvl14 = mh.score_muscle_load("chest", 12.0, 0.0, 14)
    _, lvl14_peak = mh.score_muscle_load("chest", 32.0, 0.0, 14)
    check("14d window scales thresholds 2x (12 sets -> moderate, 32 sets -> peak)",
          lvl14 == "moderate" and lvl14_peak == "peak" and 0.25 <= i14 < 0.55,
          (i14, lvl14, lvl14_peak))

    # Arm synergists (biceps, triceps, forearms): 7d thresholds 4 / 9 / 15
    _, b_light = mh.score_muscle_load("biceps", 3.5, 0.0, 7)
    _, b_mod = mh.score_muscle_load("biceps", 4.0, 0.0, 7)
    _, b_high = mh.score_muscle_load("biceps", 9.0, 0.0, 7)
    _, b_peak = mh.score_muscle_load("biceps", 15.0, 0.0, 7)
    check("arm synergists (biceps) use 4/9/15 landmarks",
          (b_light, b_mod, b_high, b_peak) == ("light", "moderate", "high", "peak"),
          (b_light, b_mod, b_high, b_peak))

    # Smaller calves / obliques / lower_back keep 3 / 7 / 12
    _, c_mod = mh.score_muscle_load("calves", 3.0, 0.0, 7)
    _, c_high = mh.score_muscle_load("calves", 7.0, 0.0, 7)
    _, c_peak = mh.score_muscle_load("calves", 12.0, 0.0, 7)
    check("calves/obliques/lower_back use 3/7/12 landmarks",
          (c_mod, c_high, c_peak) == ("moderate", "high", "peak"),
          (c_mod, c_high, c_peak))

    # Textbook 4-day Upper/Lower week simulation:
    # 0 direct forearms, 6 biceps, 6 triceps, 8 chest, 8 back, 11 quads, 6 RDL, 4 leg curl, 4 hip thrust
    today = date(2026, 12, 7)
    ul_sets = []
    def _add(wid: int, day: str, ex: str, n: int, w: float = 60.0, reps: int = 8):
        for _ in range(n):
            ul_sets.append({"workout_id": wid, "day": day, "exercise_name": ex, "set_type": "working", "weight_kg": w, "reps": reps})
    _add(1, "2026-12-01", "Bench Press (Barbell)", 4, 80, 8)
    _add(1, "2026-12-01", "Seated Cable Row", 4, 65, 10)
    _add(1, "2026-12-01", "Overhead Press (Barbell)", 4, 45, 8)
    _add(1, "2026-12-01", "Barbell Curl", 3, 30, 10)
    _add(1, "2026-12-01", "Tricep Pushdown", 3, 25, 12)
    _add(2, "2026-12-02", "Squat (Barbell)", 6, 100, 6)
    _add(2, "2026-12-02", "Romanian Deadlift (Barbell)", 6, 90, 8)
    _add(2, "2026-12-02", "Calf Raise (Standing)", 4, 60, 12)
    _add(3, "2026-12-04", "Incline Dumbbell Press", 4, 30, 10)
    _add(3, "2026-12-04", "Lat Pulldown (Cable)", 4, 60, 10)
    _add(3, "2026-12-04", "Lateral Raise", 4, 10, 15)
    _add(3, "2026-12-04", "Dumbbell Curl", 3, 14, 12)
    _add(3, "2026-12-04", "Skull Crusher", 3, 25, 10)
    _add(4, "2026-12-05", "Leg Press", 5, 160, 10)
    _add(4, "2026-12-05", "Leg Curl", 4, 45, 12)
    _add(4, "2026-12-05", "Hip Thrust (Barbell)", 4, 110, 10)
    ul_res = mh.compute_muscle_heatmap(ul_sets, [], [], {}, today)
    ul_m7 = _by_id(ul_res["windows"]["7"])
    top_muscle = max(ul_res["windows"]["7"]["muscles"], key=lambda m: (m["intensity"], m["effective_sets"]))
    check("4-day Upper/Lower keeps forearms in light (not #1 peak!) and biceps/triceps below peak",
          ul_m7["forearms"]["level"] == "light"
          and ul_m7["biceps"]["level"] != "peak"
          and ul_m7["triceps"]["level"] != "peak"
          and top_muscle["id"] not in ("forearms", "biceps", "triceps"),
          (top_muscle["id"], ul_m7["forearms"]["level"], ul_m7["biceps"]["level"], ul_m7["triceps"]["level"]))
    check("traps side is 'both' matching Front + Back SVG geometry",
          ul_m7["traps"]["side"] == "both", ul_m7["traps"]["side"])


def test_cardio_attribution_dedupe_and_cap() -> None:
    today = date(2026, 12, 7)
    # HealthKit run + matching Oura run on same day (should dedupe to 1 run!),
    # plus an Oura rowing session, plus an ambient walking session (ignored).
    manual_cardio = [
        {
            "id": 101,
            "source": "healthkit",
            "name": "Outdoor Run",
            "status": "completed",
            "start_time": datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc),
            "end_time": datetime(2026, 12, 6, 8, 40, tzinfo=timezone.utc),
            "timezone": "Europe/London",
            "duration_seconds": 2400,
            "activity_type": "running",
        },
    ]
    oura_rows = [
        # Duplicate of the HealthKit run above -> must be absorbed!
        {
            "id": "oura-run-dup",
            "day": "2026-12-06",
            "activity": "running",
            "label": "Running",
            "start_datetime": "2026-12-06T08:01:00+00:00",
            "end_datetime": "2026-12-06T08:41:00+00:00",
            "duration": 2400,
        },
        # Distinct Oura indoorRowing session -> should light up lats, upper_back, quads
        {
            "id": "oura-row-1",
            "day": "2026-12-05",
            "activity": "indoorRowing",
            "label": "Indoor Rowing",
            "start_datetime": "2026-12-05T07:00:00+00:00",
            "end_datetime": "2026-12-05T07:30:00+00:00",
            "duration": 1800,
        },
        # Ambient walking -> must be excluded
        {
            "id": "oura-walk-1",
            "day": "2026-12-07",
            "activity": "walking",
            "label": "Walking",
            "start_datetime": "2026-12-07T12:00:00+00:00",
            "end_datetime": "2026-12-07T12:45:00+00:00",
            "duration": 2700,
        },
    ]
    res = mh.compute_muscle_heatmap([], manual_cardio, oura_rows, {}, today)
    w7 = res["windows"]["7"]
    m7 = _by_id(w7)

    check("HealthKit + Oura duplicate run deduplicates to 1 run; walking excluded (total 2 cardio workouts)",
          w7["cardio_workout_count"] == 2 and w7["workout_count"] == 2 and w7["total_sets"] == 0,
          (w7["cardio_workout_count"], w7["workout_count"], w7["total_sets"]))
    check("quads gets 40 min run + 30 min rowing = 70 cardio_minutes, 0 direct_sets, light level",
          m7["quads"]["direct_sets"] == 0
          and m7["quads"]["effective_sets"] == 0.0
          and m7["quads"]["cardio_sessions"] == 2
          and m7["quads"]["cardio_minutes"] == 70
          and m7["quads"]["level"] == "light"
          and any(e["role"] == "cardio" and e["name"] == "Running" for e in m7["quads"]["exercises"]),
          m7["quads"])
    check("rowing stimulates lats and upper_back without touching chest",
          m7["lats"]["cardio_minutes"] == 30
          and m7["upper_back"]["cardio_minutes"] == 30
          and m7["chest"]["level"] == "none",
          (m7["lats"]["cardio_minutes"], m7["upper_back"]["cardio_minutes"], m7["chest"]["level"]))

    # Extreme marathon cardio week (600 min running in 7d) must NEVER falsely report high/peak hypertrophy load
    i_extreme, lvl_extreme = mh.score_muscle_load("quads", 0.0, 600.0, 7)
    check("extreme cardio alone caps at moderate (never high or peak hypertrophy load)",
          lvl_extreme == "moderate" and i_extreme <= 0.32,
          (i_extreme, lvl_extreme))
    # Cardio bonus on moderate lifting cannot push across the high (0.55) boundary
    i_combo, lvl_combo = mh.score_muscle_load("quads", 8.0, 300.0, 7)
    check("cardio bonus on moderate lifting stays <= 0.54 (never crosses into high)",
          lvl_combo == "moderate" and i_combo <= 0.54,
          (i_combo, lvl_combo))

    # Sub-threshold cardio (15m Yoga: 15 * 0.5 * 0.4 = 3.0 < 4.0) leaves muscle cleanly at none/0
    yoga_only = [{
        "id": "oura-yoga-15",
        "day": "2026-12-06",
        "activity": "yoga",
        "label": "Yoga",
        "start_datetime": "2026-12-06T08:00:00+00:00",
        "end_datetime": "2026-12-06T08:15:00+00:00",
        "duration": 900,
    }]
    yoga_res = mh.compute_muscle_heatmap([], [], yoga_only, {}, today)
    check("sub-threshold cardio never populates cardio_minutes/last_worked on a 'none' muscle",
          all(
              not (m["level"] == "none" and (m["cardio_minutes"] > 0 or m["last_worked"] is not None or m["exercises"]))
              for m in yoga_res["windows"]["7"]["muscles"]
          ))


def test_empty_history() -> None:
    today = date(2026, 12, 7)
    res = mh.compute_muscle_heatmap([], [], [], {}, today)
    check("empty history defaults to male / default anatomy",
          res["anatomy"] == "male" and res["anatomy_source"] == "default")
    for win_key in ("7", "14"):
        w = res["windows"][win_key]
        check(f"empty {win_key}d returns all 15 muscles at none/0",
              w["muscles_total"] == 15
              and w["muscles_worked"] == 0
              and w["workout_count"] == 0
              and w["total_sets"] == 0
              and len(w["muscles"]) == 15
              and all(
                  m["level"] == "none"
                  and m["intensity"] == 0.0
                  and m["effective_sets"] == 0.0
                  and m["last_worked"] is None
                  and m["days_since"] is None
                  and m["exercises"] == []
                  for m in w["muscles"]
              ))


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    """In-memory fake DB connection verifying user_id scoping and savepoints."""

    def __init__(self, *, genome_by_user=None, quest_by_user=None, sets_by_user=None,
                 manual_by_user=None, oura_by_user=None, raise_on_tables=()):
        self.genome_by_user = genome_by_user or {}
        self.quest_by_user = quest_by_user or {}
        self.sets_by_user = sets_by_user or {}
        self.manual_by_user = manual_by_user or {}
        self.oura_by_user = oura_by_user or {}
        self.raise_on_tables = set(raise_on_tables)
        self.queries: list[tuple[str, tuple]] = []
        self.active_savepoints: list[str] = []

    def execute(self, sql: str, params=()):
        s = sql.strip()
        self.queries.append((s, tuple(params) if params else ()))
        if s.startswith("SAVEPOINT "):
            self.active_savepoints.append(s.split()[1])
            return _FakeCursor([])
        if s.startswith("ROLLBACK TO SAVEPOINT "):
            return _FakeCursor([])
        if s.startswith("RELEASE SAVEPOINT "):
            sp = s.split()[2]
            if sp in self.active_savepoints:
                self.active_savepoints.remove(sp)
            return _FakeCursor([])

        for tbl in self.raise_on_tables:
            if tbl in s:
                raise RuntimeError(f"simulated missing table {tbl}")

        if "FROM genome_qc_reports" in s:
            uid = params[0]
            row = self.genome_by_user.get(uid)
            return _FakeCursor([row] if row else [])
        if "FROM health_questionnaire" in s:
            uid = params[0]
            row = self.quest_by_user.get(uid)
            return _FakeCursor([row] if row else [])
        if "FROM exercise_library" in s:
            return _FakeCursor([])
        if "FROM manual_sets" in s:
            uid = params[0]
            return _FakeCursor(self.sets_by_user.get(uid, []))
        if "FROM manual_workouts" in s:
            uid = params[0]
            return _FakeCursor(self.manual_by_user.get(uid, []))
        if "FROM oura_workouts" in s:
            uid = params[0]
            return _FakeCursor(self.oura_by_user.get(uid, []))
        raise AssertionError(f"Unexpected SQL: {s}")


def test_anatomy_resolution_and_tenant_isolation() -> None:
    today = date(2026, 12, 7)

    # 1. Female from genome_qc_reports.sex_profile
    c_female = _FakeConn(
        genome_by_user={
            1: {"sex_profile": "female", "sex_inferred": "XX"},
            2: {"sex_profile": "male", "sex_inferred": "XY"},
        },
        sets_by_user={
            1: [{"workout_id": 1, "day": "2026-12-06", "exercise_name": "Hip Thrust", "set_type": "working", "is_warmup_exercise": False, "weight_kg": 80, "reps": 10, "duration_seconds": None, "distance_meters": None}],
            2: [{"workout_id": 2, "day": "2026-12-06", "exercise_name": "Bench Press", "set_type": "working", "is_warmup_exercise": False, "weight_kg": 100, "reps": 5, "duration_seconds": None, "distance_meters": None}],
        },
    )
    res1 = mh.build_muscle_heatmap(c_female, 1, today)
    res2 = mh.build_muscle_heatmap(c_female, 2, today)

    check("user 1 gets female anatomy from profile and ONLY user 1's Hip Thrust sets",
          res1["anatomy"] == "female"
          and res1["anatomy_source"] == "profile"
          and _by_id(res1["windows"]["7"])["glutes"]["direct_sets"] == 1
          and _by_id(res1["windows"]["7"])["chest"]["direct_sets"] == 0,
          (res1["anatomy"], _by_id(res1["windows"]["7"])["glutes"]["direct_sets"], _by_id(res1["windows"]["7"])["chest"]["direct_sets"]))
    check("user 2 gets male anatomy from profile and ONLY user 2's Bench Press sets",
          res2["anatomy"] == "male"
          and res2["anatomy_source"] == "profile"
          and _by_id(res2["windows"]["7"])["chest"]["direct_sets"] == 1
          and _by_id(res2["windows"]["7"])["glutes"]["direct_sets"] == 0)
    check("no extra health history / genome keys leaked in top-level response",
          set(res1.keys()) == {"as_of", "anatomy", "anatomy_source", "windows"},
          set(res1.keys()))
    check("all savepoints cleanly released", c_female.active_savepoints == [], c_female.active_savepoints)

    # 2. Fallback to genome sex_inferred ("XX") when sex_profile is null
    c_inferred = _FakeConn(genome_by_user={3: {"sex_profile": None, "sex_inferred": "XX"}})
    check("resolves female from genome sex_inferred=XX",
          mh.load_user_anatomy(c_inferred, 3) == ("female", "profile"))

    # 3. Fallback to health_questionnaire when genome_qc_reports is empty or missing
    c_quest = _FakeConn(
        quest_by_user={4: {"answer": "Female"}},
        raise_on_tables=("genome_qc_reports",),
    )
    check("falls back to health_questionnaire when genome_qc_reports fails and releases savepoints",
          mh.load_user_anatomy(c_quest, 4) == ("female", "profile") and c_quest.active_savepoints == [])

    # 4. Default fallback when both missing or unset
    c_none = _FakeConn(raise_on_tables=("genome_qc_reports", "health_questionnaire", "oura_workouts"))
    res_def = mh.build_muscle_heatmap(c_none, 5, today)
    check("falls back to ('male', 'default') gracefully when optional tables absent",
          res_def["anatomy"] == "male"
          and res_def["anatomy_source"] == "default"
          and c_none.active_savepoints == [])


def test_sql_scoping_and_route_security() -> None:
    src = open(mh.__file__).read()
    check("uses %s placeholders only (no ? placeholders in SQL)",
          not re.search(r"WHERE[^\"']*\?", src))
    check("manual_sets join enforces mw.user_id = ms.user_id and mw.user_id = %s",
          "mw.user_id = ms.user_id" in src and "WHERE mw.user_id = %s" in src)
    check("genome_qc_reports, health_questionnaire, and oura_workouts filter by user_id = %s",
          "FROM genome_qc_reports \"\n            \"WHERE user_id = %s" in src
          and "FROM health_questionnaire \"\n            \"WHERE user_id = %s" in src
          and "FROM oura_workouts\n                WHERE user_id = %s" in src)
    check("savepoints released on try/except paths, never in finally",
          "finally:\n" not in src
          and "ROLLBACK TO SAVEPOINT mh_sex_genome" in src
          and "RELEASE SAVEPOINT mh_sex_genome" in src
          and "ROLLBACK TO SAVEPOINT mh_oura_workouts" in src
          and "RELEASE SAVEPOINT mh_oura_workouts" in src)

    router_src = open(os.path.join(ROOT, "backend/routers/workouts.py")).read()
    check("GET /api/workouts/muscle-heatmap route exists, requires require_auth, and uses today_for",
          '@router.get("/muscle-heatmap")' in router_src
          and "def get_muscle_heatmap(user: User = Depends(require_auth)):" in router_src
          and "today_for(conn, user.user_id)" in router_src)


def main() -> int:
    test_canonical_taxonomy()
    test_exercise_biomechanics_mapping()
    test_rolling_7d_and_14d_boundaries()
    test_warmups_bodyweight_timed_and_weighting()
    test_intensity_thresholds_7d_vs_14d()
    test_cardio_attribution_dedupe_and_cap()
    test_empty_history()
    test_anatomy_resolution_and_tenant_isolation()
    test_sql_scoping_and_route_security()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
