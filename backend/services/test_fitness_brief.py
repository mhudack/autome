#!/usr/bin/env python3
"""Unit tests for backend/services/fitness_brief.py (pure rules + SQL owner-scoping).

Run: .venv/bin/python backend/services/test_fitness_brief.py
"""

import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.services import fitness_brief as fb

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def test_brzycki_e1rm() -> None:
    check("1 rep equals lifted weight", fb.brzycki_e1rm(100, 1) == 100.0)
    check("6 reps at 85 kg computes ~98.7 kg", fb.brzycki_e1rm(85, 6) == 98.7, fb.brzycki_e1rm(85, 6))
    check("reps > 15 returns None (prevents pump-set distortion)", fb.brzycki_e1rm(40, 20) is None)
    check("zero/negative load or reps returns None",
          fb.brzycki_e1rm(0, 5) is None and fb.brzycki_e1rm(50, 0) is None and fb.brzycki_e1rm(-10, 5) is None)


def test_movement_classification() -> None:
    check("Romanian Deadlift classifies as posterior even under Legs category",
          fb.classify_movement_pattern("Romanian Deadlift (Barbell)", "Legs", "Hamstrings") == "posterior")
    check("Sumo Deadlift, Hex Bar, and Trap Bar Deadlift classify as posterior",
          fb.classify_movement_pattern("Sumo Deadlift (Barbell)", "Legs", "Quads") == "posterior"
          and fb.classify_movement_pattern("Hex Bar Deadlift", "Legs", None) == "posterior"
          and fb.classify_movement_pattern("Trap Bar Deadlift", "Back", None) == "posterior"
          and fb.classify_movement_pattern("Hex Bar Pull", None, None) == "posterior")
    check("Trap Bar Carry stays core and Trap Bar Shrug stays pull",
          fb.classify_movement_pattern("Trap Bar Carry", None, None) == "core"
          and fb.classify_movement_pattern("Trap Bar Shrug", None, None) == "pull")
    check("Back Squat classifies as quads",
          fb.classify_movement_pattern("Squat (Barbell)", "Legs", "Quads") == "quads")
    check("Bench Press classifies as push",
          fb.classify_movement_pattern("Bench Press (Barbell)", "Chest", "Chest") == "push")
    check("Weighted Pull-Up classifies as pull",
          fb.classify_movement_pattern("Pull Up (Weighted)", "Back", "Lats") == "pull")
    check("Farmer's Carry classifies as core",
          fb.classify_movement_pattern("Farmer's Carry", None, None) == "core")
    check("Cardio/Warmup categories return None",
          fb.classify_movement_pattern("Treadmill", "Cardio", None) is None
          and fb.classify_movement_pattern("Mobility", "Warmup", None) is None)


def test_muscle_balance() -> None:
    lib = {
        "bench press (barbell)": ("Chest", "Chest"),
        "pull up": ("Back", "Lats"),
        "squat (barbell)": ("Legs", "Quads"),
        "romanian deadlift (barbell)": ("Legs", "Hamstrings"),
    }
    rows = [
        {"exercise_name": "Bench Press", "hard_sets": 48},       # 12/wk -> ok
        {"exercise_name": "Pull Up", "hard_sets": 40},           # 10/wk -> ok
        {"exercise_name": "Squat (Barbell)", "hard_sets": 36},   # 9/wk -> ok
        {"exercise_name": "Romanian Deadlift (Barbell)", "hard_sets": 16},  # 4/wk -> low
    ]
    bal = {b["key"]: b for b in fb.compute_muscle_balance(rows, lib)}
    check("push weekly average is 12.0 and ok", bal["push"]["weekly_sets"] == 12.0 and bal["push"]["status"] == "ok", bal["push"])
    check("posterior weekly average is 4.0 and flagged low", bal["posterior"]["weekly_sets"] == 4.0 and bal["posterior"]["status"] == "low", bal["posterior"])
    check("core with 0 sets flagged low when other training exists", bal["core"]["weekly_sets"] == 0.0 and bal["core"]["status"] == "low")
    empty_bal = {b["key"]: b for b in fb.compute_muscle_balance([], lib)}
    check("empty 28d sets report status 'none' (not false 'low')", all(v["status"] == "none" for v in empty_bal.values()))


def test_lifts_and_strength_index() -> None:
    today = date(2026, 11, 26)
    lib = {
        "bench press (barbell)": ("Chest", "Chest"),
        "overhead press (barbell)": ("Shoulders", "Front Delts"),
    }
    sets = [
        # Bench climbs from 90 kg e1RM -> 98.7 kg e1RM (+9.7%)
        {"workout_id": 1, "day": "2026-08-20", "exercise_name": "Bench Press", "weight_kg": 90, "reps": 1},
        {"workout_id": 2, "day": "2026-10-05", "exercise_name": "Bench Press (Barbell)", "weight_kg": 80, "reps": 6},
        {"workout_id": 3, "day": "2026-11-20", "exercise_name": "Bench Press (Barbell)", "weight_kg": 85, "reps": 6},
        # OHP plateaus across 4 sessions over > 28 days
        {"workout_id": 4, "day": "2026-10-18", "exercise_name": "OHP", "weight_kg": 52.5, "reps": 5},
        {"workout_id": 5, "day": "2026-10-28", "exercise_name": "Overhead Press (Barbell)", "weight_kg": 52.5, "reps": 5},
        {"workout_id": 6, "day": "2026-11-08", "exercise_name": "Overhead Press (Barbell)", "weight_kg": 52.5, "reps": 5},
        {"workout_id": 7, "day": "2026-11-22", "exercise_name": "Overhead Press (Barbell)", "weight_kg": 52.5, "reps": 5},
    ]
    lifts, idx = fb.compute_lifts_and_index(sets, None, lib, today)
    by_name = {l["exercise_name"]: l for l in lifts}
    check("aliases merge into canonical Bench Press (Barbell)", "Bench Press (Barbell)" in by_name)
    check("Bench Press 90d delta is positive and marked PR",
          by_name["Bench Press (Barbell)"]["delta_90d_pct"] == 9.7 and by_name["Bench Press (Barbell)"]["is_pr"] is True,
          by_name["Bench Press (Barbell)"])
    check("OHP detects 4-session plateau", by_name["Overhead Press (Barbell)"]["plateau"] is True, by_name["Overhead Press (Barbell)"])
    check("Composite strength index reports positive delta & series",
          idx["delta_90d_pct"] is not None and idx["delta_90d_pct"] > 0 and len(idx["series"]) == 7, idx)


def test_deadlift_variation_pickup() -> None:
    today = date(2026, 11, 26)
    lib: dict[str, tuple] = {}
    # Lifter pulled 140 kg Conventional ~95d ago, then rotated to heavier Sumo + Hex Bar,
    # with one light technique day of Conventional (115 kg) recently — must NOT report -18% drop!
    mixed_sets = [
        {"workout_id": 1, "day": "2026-08-22", "exercise_name": "Bench Press (Barbell)", "weight_kg": 80, "reps": 5},
        {"workout_id": 2, "day": "2026-11-10", "exercise_name": "Bench Press (Barbell)", "weight_kg": 85, "reps": 5},
        {"workout_id": 3, "day": "2026-08-22", "exercise_name": "Deadlift (Barbell)", "weight_kg": 125, "reps": 5},
        {"workout_id": 4, "day": "2026-10-15", "exercise_name": "Sumo Deadlift (Barbell)", "weight_kg": 135, "reps": 5},
        {"workout_id": 5, "day": "2026-11-08", "exercise_name": "Hex Bar Deadlift", "weight_kg": 145, "reps": 5},
        {"workout_id": 6, "day": "2026-11-18", "exercise_name": "Sumo Deadlift (Barbell)", "weight_kg": 140, "reps": 5},
        # Isolated light/technique Conventional day 3 days later
        {"workout_id": 7, "day": "2026-11-21", "exercise_name": "Deadlift (Barbell)", "weight_kg": 102, "reps": 5},
    ]

    # 1. Default focus_lifts with Deadlift (Barbell) unifies Sumo, Hex, and Conventional into ONE Deadlift trend
    lifts_mix, idx_mix = fb.compute_lifts_and_index(
        mixed_sets,
        ["Bench Press (Barbell)", "Deadlift (Barbell)"],
        lib,
        today,
    )
    dl_entries = [l for l in lifts_mix if l["display_name"] == "Deadlift"]
    check("unifies mixed Sumo, Hex Bar, and Conventional into one Deadlift lift with positive 90d delta",
          len(dl_entries) == 1
          and dl_entries[0]["delta_90d_pct"] is not None
          and dl_entries[0]["delta_90d_pct"] > 0
          and len(dl_entries[0].get("variations", [])) == 3
          and "Sumo" in dl_entries[0]["role"] and "Hex Bar" in dl_entries[0]["role"],
          dl_entries)
    check("composite strength index stays positive (no phantom -18% drag from light conventional day)",
          idx_mix["delta_90d_pct"] is not None and idx_mix["delta_90d_pct"] > 5.0 and idx_mix["declining_count"] == 0,
          idx_mix)

    # 2. Single-lift deload protection vs. sustained detraining
    deload_sets = [
        {"workout_id": 10, "day": "2026-08-20", "exercise_name": "Squat (Barbell)", "weight_kg": 100, "reps": 5},
        {"workout_id": 11, "day": "2026-11-10", "exercise_name": "Squat (Barbell)", "weight_kg": 110, "reps": 5},
        {"workout_id": 12, "day": "2026-11-22", "exercise_name": "Squat (Barbell)", "weight_kg": 90, "reps": 5},  # light deload day
    ]
    lifts_deload, _ = fb.compute_lifts_and_index(deload_sets, ["Squat (Barbell)"], lib, today)
    check("rolling 42d peak protects Squat from a single light deload day",
          lifts_deload[0]["delta_90d_pct"] == 10.0, lifts_deload[0])

    detrain_sets = [
        {"workout_id": 20, "day": "2026-08-20", "exercise_name": "Squat (Barbell)", "weight_kg": 110, "reps": 5},
        {"workout_id": 21, "day": "2026-10-25", "exercise_name": "Squat (Barbell)", "weight_kg": 95, "reps": 5},
        {"workout_id": 22, "day": "2026-11-20", "exercise_name": "Squat (Barbell)", "weight_kg": 95, "reps": 5},
    ]
    lifts_detrain, _ = fb.compute_lifts_and_index(detrain_sets, ["Squat (Barbell)"], lib, today)
    check("genuine 6+ week strength drop still reports negative delta",
          lifts_detrain[0]["delta_90d_pct"] is not None and lifts_detrain[0]["delta_90d_pct"] < -10.0,
          lifts_detrain[0])

    # 3. Stale lift untouched for >90 days reports delta None (does not drag index)
    stale_sets = [
        {"workout_id": 30, "day": "2026-06-01", "exercise_name": "Overhead Press (Barbell)", "weight_kg": 60, "reps": 5},
        {"workout_id": 31, "day": "2026-07-01", "exercise_name": "Overhead Press (Barbell)", "weight_kg": 50, "reps": 5},
    ]
    lifts_stale, idx_stale = fb.compute_lifts_and_index(stale_sets, ["Overhead Press (Barbell)"], lib, today)
    check("stale lift untouched for >90 days has delta_90d_pct None",
          lifts_stale[0]["delta_90d_pct"] is None and idx_stale["delta_90d_pct"] is None,
          (lifts_stale[0]["delta_90d_pct"], idx_stale))

    # 4. When only RDL is logged, falls back to RDL for the hinge slot
    rdl_only = [
        {"workout_id": 1, "day": "2026-09-10", "exercise_name": "Bench Press (Barbell)", "weight_kg": 80, "reps": 5},
        {"workout_id": 2, "day": "2026-11-10", "exercise_name": "Bench Press (Barbell)", "weight_kg": 85, "reps": 5},
        {"workout_id": 3, "day": "2026-09-12", "exercise_name": "Romanian Deadlift (Barbell)", "weight_kg": 90, "reps": 8},
        {"workout_id": 4, "day": "2026-11-12", "exercise_name": "Romanian Deadlift (Barbell)", "weight_kg": 95, "reps": 8},
    ]
    lifts_rdl, _ = fb.compute_lifts_and_index(
        rdl_only,
        ["Bench Press (Barbell)", "Deadlift (Barbell)"],
        lib,
        today,
    )
    check("falls back to logged Romanian Deadlift when no primary deadlift exists",
          {l["exercise_name"] for l in lifts_rdl} == {"Bench Press (Barbell)", "Romanian Deadlift (Barbell)"},
          [l["exercise_name"] for l in lifts_rdl])

    # 5. Explicit focus_lifts without Deadlift does NOT inject deadlifts
    lifts_no_dl, _ = fb.compute_lifts_and_index(
        mixed_sets,
        ["Bench Press (Barbell)"],
        lib,
        today,
    )
    check("explicit focus_lifts without Deadlift respects user choice",
          [l["exercise_name"] for l in lifts_no_dl] == ["Bench Press (Barbell)"],
          [l["exercise_name"] for l in lifts_no_dl])

    # 6. Auto-pick (focus_lifts=None) keeps main compound lifts ONLY (never light rehab/isolation drills)
    #    and never reaches back >115 days into archived Strong peaks.
    real_world = [
        # Old March archive peak (must NOT be used as 90-day baseline!)
        {"workout_id": 1, "day": "2026-03-20", "exercise_name": "Bench Press (Barbell)", "weight_kg": 115, "reps": 5},
        # First 4 weeks of 90d window (Aug 28 - Sep 25)
        {"workout_id": 2, "day": "2026-09-02", "exercise_name": "Sumo Deadlift (Barbell)", "weight_kg": 117.5, "reps": 5},  # 132.2 e1RM
        {"workout_id": 3, "day": "2026-09-04", "exercise_name": "Bench Press (Barbell)", "weight_kg": 100, "reps": 4},     # 109.1 e1RM
        {"workout_id": 4, "day": "2026-09-06", "exercise_name": "Squat (Barbell)", "weight_kg": 112.5, "reps": 5},         # 126.6 e1RM
        {"workout_id": 5, "day": "2026-09-08", "exercise_name": "Hip Thrust (Barbell)", "weight_kg": 120, "reps": 8},      # 149.0 e1RM
        {"workout_id": 6, "day": "2026-09-10", "exercise_name": "Lat Pulldown (Cable)", "weight_kg": 60, "reps": 8},       # 74.5 e1RM
        # Last 4 weeks of 90d window (Oct 29 - Nov 26)
        {"workout_id": 7, "day": "2026-11-23", "exercise_name": "Sumo Deadlift (Barbell)", "weight_kg": 135, "reps": 3},   # 142.9 e1RM (+8.1%)
        {"workout_id": 8, "day": "2026-11-26", "exercise_name": "Bench Press (Barbell)", "weight_kg": 100, "reps": 3},     # 105.9 e1RM (-2.9% flat!)
        {"workout_id": 9, "day": "2026-11-20", "exercise_name": "Squat (Barbell)", "weight_kg": 112.5, "reps": 5},         # 126.6 e1RM (0% flat!)
        {"workout_id": 10, "day": "2026-11-18", "exercise_name": "Hip Thrust (Barbell)", "weight_kg": 140, "reps": 8},     # 173.8 e1RM (+16.6%)
        {"workout_id": 11, "day": "2026-11-21", "exercise_name": "Lat Pulldown (Cable)", "weight_kg": 70, "reps": 8},      # 86.9 e1RM (+16.6%)
    ]
    # High-frequency light shoulder rehab drills where weight intentionally dropped (-35%)
    for i in range(10):
        real_world.append({"workout_id": 200 + i, "day": f"2026-09-{5 + i:02d}", "exercise_name": "Big Three", "weight_kg": 8, "reps": 10})
        real_world.append({"workout_id": 220 + i, "day": f"2026-11-{5 + i:02d}", "exercise_name": "Big Three", "weight_kg": 5, "reps": 10})
        real_world.append({"workout_id": 240 + i, "day": f"2026-09-{5 + i:02d}", "exercise_name": "Shoulder Rotation Prone", "weight_kg": 8, "reps": 10})
        real_world.append({"workout_id": 260 + i, "day": f"2026-11-{5 + i:02d}", "exercise_name": "Shoulder Rotation Prone", "weight_kg": 5.5, "reps": 10})

    lifts_rw, idx_rw = fb.compute_lifts_and_index(real_world, None, lib, today)
    rw_names = {l["exercise_name"] for l in lifts_rw}
    bench_rw = next((l for l in lifts_rw if l["exercise_name"] == "Bench Press (Barbell)"), None)
    check("auto-pick excludes light rehab drills (Big Three, Shoulder Rotation Prone) and picks main compounds",
          "Big Three" not in rw_names and "Shoulder Rotation Prone" not in rw_names
          and {"Sumo Deadlift (Barbell)", "Bench Press (Barbell)", "Squat (Barbell)", "Hip Thrust (Barbell)", "Lat Pulldown (Cable)"} <= rw_names,
          rw_names)
    check("90-day baseline ignores March archive peak and ±3% deadband keeps Bench -2.9% flat with positive composite index",
          bench_rw is not None and bench_rw["delta_90d_pct"] == -2.9
          and idx_rw["delta_90d_pct"] is not None and idx_rw["delta_90d_pct"] > 7.0
          and idx_rw["improving_count"] == 3 and idx_rw["declining_count"] == 0,
          (bench_rw and bench_rw["delta_90d_pct"], idx_rw))


def test_vo2_sources_and_unit_filter() -> None:
    check("accepts relative mL/kg/min and unitless VO2 max in 10..95",
          fb.is_relative_vo2_reading(46.2, "mL/kg/min")
          and fb.is_relative_vo2_reading(44.0, None)
          and fb.is_relative_vo2_reading(39.5, "ml/min/kg"))
    check("rejects absolute L/min, mL/min without /kg, % values, and out-of-range numbers",
          not fb.is_relative_vo2_reading(3.8, "L/min")
          and not fb.is_relative_vo2_reading(38.0, "mL/min")
          and not fb.is_relative_vo2_reading(45.0, "%")
          and not fb.is_relative_vo2_reading(120.0, "mL/kg/min"))
    ah = [
        {"day": "2025-02-10", "value": 42.1, "source_bundle_id": "com.apple.health", "test_type": "predicted_submax"},
        {"day": "2025-09-15", "value": 44.0, "source_bundle_id": "com.apple.health", "test_type": "predicted_submax"},
    ]
    labs = [
        {"test_date": "2025-09-15", "biomarker_name": "VO2 Max (CPET)", "value": 47.4, "unit": "mL/kg/min"},
        {"test_date": "2025-09-15", "biomarker_name": "VO2 Max Absolute", "value": 3.9, "unit": "L/min"},
    ]
    merged = fb.merge_vo2_readings(ah, labs)
    check("merges all-time Apple Health + Lab VO2 max, preferring Lab on same day and ignoring L/min",
          len(merged) == 2
          and merged[0]["date"] == "2025-02-10" and merged[0]["source"] == "apple_health"
          and merged[1]["date"] == "2025-09-15" and merged[1]["value"] == 47.4 and merged[1]["source"] == "lab",
          merged)

    # HUD-489: one wearable's estimates, never two. Oura's when Oura has any.
    oura = [
        {"day": "2025-09-20", "vo2_max": 47, "timestamp": "2025-09-20T09:00:00+00:00"},
        {"day": "2025-09-20", "vo2_max": 45, "timestamp": "2025-09-20T07:00:00+00:00"},
        {"day": "2025-02-10", "vo2_max": 46, "timestamp": "2025-02-10T07:00:00+00:00"},
        {"day": "2024-12-01", "vo2_max": 45, "timestamp": None},
        {"day": "2024-11-01", "vo2_max": 250, "timestamp": None},
    ]
    ah_with_test = ah + [{"day": "2025-03-01", "value": 51.0, "source_bundle_id": "com.lab.app", "test_type": "max_exercise"}]
    both = fb.merge_vo2_readings(ah_with_test, labs, oura_rows=oura)
    got = [(m["date"], m["value"], m["method"], m["source"]) for m in both]
    check("with Oura estimates, the wearable series is Oura's alone: same-day and other-day Watch estimates are left out",
          got == [("2024-12-01", 45.0, "Oura estimate", "oura"),
                  ("2025-02-10", 46.0, "Oura estimate", "oura"),
                  ("2025-03-01", 51.0, "maximal exercise test", "lab"),
                  ("2025-09-15", 47.4, "Lab / CPET test", "lab"),
                  ("2025-09-20", 47.0, "Oura estimate", "oura")], got)
    check("no Apple Watch estimate sits in a series with Oura's",
          not any(m["method"] == "Apple Watch estimate" for m in both))
    check("without Oura estimates nothing changes",
          fb.merge_vo2_readings(ah, labs, oura_rows=[]) == merged and fb.merge_vo2_readings(ah, labs, oura_rows=None) == merged)
    check("an implausible Oura value alone doesn't displace the Watch",
          fb.merge_vo2_readings(ah, [], oura_rows=[{"day": "2025-01-01", "vo2_max": 250}])
          == fb.merge_vo2_readings(ah, []))
    src = open(fb.__file__).read()
    check("the Oura VO2 lookup is scoped to the person and guarded by its own savepoint",
          "FROM oura_vo2_max\n            WHERE user_id = %s" in src
          and "ROLLBACK TO SAVEPOINT fb_vo2_oura" in src and "RELEASE SAVEPOINT fb_vo2_oura" in src)


def test_vigorous_thresholds_and_sql_scoping() -> None:
    z4, z5 = fb.resolve_vigorous_thresholds([{"zone": 4, "min_bpm": 152}, {"zone": 5, "min_bpm": 168}], 185)
    check("reads zone 4 and 5 min_bpm from stored hr_zones", (z4, z5) == (152, 168), (z4, z5))
    z4f, z5f = fb.resolve_vigorous_thresholds(None, 180)
    check("falls back cleanly to 80%/90% of max_hr", (z4f, z5f) == (144, 162), (z4f, z5f))
    z4a, z5a = fb.resolve_vigorous_thresholds('{"bad":"shape"}', "not-a-num", age_years=65.0)
    check("malformed hr_zones/max_hr uses Tanaka age estimate (208 - 0.7*65 = 162 -> 130/146)",
          (z4a, z5a) == (130, 146), (z4a, z5a))

    src = open(fb.__file__).read()
    check("every manual_sets join scopes ms.user_id = mw.user_id",
          "mw.user_id = ms.user_id" in src and "WHERE mw.user_id = %s" in src)
    check("all HR queries filter on user_id = %s", src.count("WHERE user_id = %s") >= 2)
    check("does not query nonexistent user_profile.sex column",
          "SELECT date_of_birth, sex" not in src and "genome_qc_reports" in src)
    check("savepoints release on try/except paths, never inside finally",
          "finally:\n" not in src and "ROLLBACK TO SAVEPOINT fb_zones" in src and "RELEASE SAVEPOINT fb_zones" in src)


def main() -> int:
    test_brzycki_e1rm()
    test_movement_classification()
    test_muscle_balance()
    test_lifts_and_strength_index()
    test_deadlift_variation_pickup()
    test_vo2_sources_and_unit_filter()
    test_vigorous_thresholds_and_sql_scoping()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
