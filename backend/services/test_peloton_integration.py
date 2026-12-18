#!/usr/bin/env python3
"""Unit tests for Peloton API client, workout matching, and registration invariants (HUD-572).

Hand-rolled, no pytest: `python backend/services/test_peloton_integration.py`.
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from pipeline import peloton_client as PC
from backend.services import peloton_matching as PM
from backend.services import workout_home as WH
from backend.services import account_data
from backend.services import fitness_insights_brief as FIB
from backend.migrations import m270_peloton_integration as M270

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:400]}")
        failures.append(name)


def test_parse_performance_graph() -> None:
    graph = {
        "duration": 1800,
        "seconds_since_pedaling_start": list(range(0, 1800, 5)),
        "summaries": [
            {"slug": "total_output", "display_unit": "kj", "value": 312.4},
            {"slug": "distance", "display_unit": "mi", "value": 10.0},
            {"slug": "calories", "display_unit": "kcal", "value": 420},
        ],
        "average_summaries": [
            {"slug": "avg_output", "display_unit": "watts", "value": 173},
            {"slug": "avg_cadence", "display_unit": "rpm", "value": 84},
            {"slug": "avg_resistance", "display_unit": "%", "value": 42},
            {"slug": "avg_speed", "display_unit": "mph", "value": 20.0},
        ],
        "metrics": [
            {"slug": "output", "display_unit": "watts", "average_value": 173, "max_value": 325, "values": [150] * 360},
            {"slug": "cadence", "display_unit": "rpm", "average_value": 84, "max_value": 108, "values": [84] * 360},
            {"slug": "resistance", "display_unit": "%", "average_value": 42, "max_value": 58, "values": [42] * 360},
            {
                "slug": "heart_rate",
                "display_unit": "bpm",
                "average_value": 148.2,
                "max_value": 176,
                "values": [145] * 360,
                "zones": [{"slug": "zone2", "display_name": "Zone 2", "min_value": 115, "max_value": 135, "duration": 600}],
            },
        ],
    }
    parsed = PC.parse_performance_graph(graph)
    check("graph total_work_kj parsed", parsed.get("total_work_kj") == 312.4, parsed)
    check("graph distance converted mi -> meters", abs((parsed.get("distance_meters") or 0) - 16093.4) < 0.5, parsed)
    check("graph speed converted mph -> km/h", abs((parsed.get("avg_speed_kmh") or 0) - 32.19) < 0.1, parsed)
    check("graph max output parsed", parsed.get("max_output_watts") == 325.0, parsed)
    check("graph HR avg/max parsed", parsed.get("average_heart_rate") == 148.2 and parsed.get("max_heart_rate") == 176, parsed)

    series = json.loads(parsed["performance_graph_json"])
    check("graph series bounded <= MAX_GRAPH_POINTS", len(series["seconds"]) <= PC.MAX_GRAPH_POINTS, len(series["seconds"]))
    check("graph hr_zones preserved", len(series.get("hr_zones") or []) == 1, series)

    # Very long ride gets downsampled cleanly
    long_graph = {
        "seconds_since_pedaling_start": list(range(0, 7200, 5)),
        "metrics": [{"slug": "output", "average_value": 150, "max_value": 250, "values": [150] * 1440}],
    }
    long_parsed = PC.parse_performance_graph(long_graph)
    long_series = json.loads(long_parsed["performance_graph_json"])
    check("long ride downsampled <= 360 points", len(long_series["seconds"]) <= PC.MAX_GRAPH_POINTS, len(long_series["seconds"]))

    # Float-string seconds & None entries stay aligned without crashing int()
    messy_graph = {
        "seconds_since_pedaling_start": ["0", "10.5", None, "20.0"],
        "summaries": [
            {"slug": "total_output", "display_unit": "joules", "value": 250000},
            {"slug": "distance", "display_unit": "km", "value": 12.5},
        ],
        "average_summaries": [
            {"slug": "avg_speed", "display_unit": "km/h", "value": 30.0},
        ],
        "metrics": [
            {"slug": "output", "values": [100, 150, 999, 200]},
        ],
    }
    messy = PC.parse_performance_graph(messy_graph)
    messy_s = json.loads(messy["performance_graph_json"])
    check("metric units parsed (joules->kJ, km->m, km/h)",
          messy.get("total_work_kj") == 250.0
          and messy.get("distance_meters") == 12500.0
          and messy.get("avg_speed_kmh") == 30.0, messy)
    check("float-string & None seconds align parallel arrays cleanly",
          messy_s.get("seconds") == [0, 10, 20] and messy_s.get("output") == [100, 150, 200], messy_s)


def test_normalize_peloton_workout() -> None:
    raw_in_progress = {
        "id": "p-ip-1",
        "status": "IN_PROGRESS",
        "start_time": 1760000000,
        "fitness_discipline": "cycling",
    }
    check("IN_PROGRESS workout skipped", PC.normalize_peloton_workout(raw_in_progress) is None)

    raw_complete = {
        "id": "p-ride-1",
        "status": "COMPLETE",
        "created_at": 1760000000,
        "start_time": 1760000000,
        "end_time": 1760001800,
        "timezone": "Europe/London",
        "fitness_discipline": "cycling",
        "workout_type": "class",
        "total_work": 312400.0,
        "is_total_work_personal_record": True,
        "is_outdoor": False,
        "leaderboard_rank": 420,
        "total_leaderboard_users": 12000,
        "effort_zones": {"total_effort_points": 42.5},
        "ride": {
            "id": "ride-xyz",
            "title": "30 min Power Zone Endurance Ride",
            "duration": 1800,
            "instructor": {"name": "Matt Wilpers"},
        },
    }
    norm = PC.normalize_peloton_workout(raw_complete, default_tz="Europe/London")
    check("complete ride normalized", norm is not None)
    assert norm is not None
    check("title and instructor extracted", norm["title"] == "30 min Power Zone Endurance Ride" and norm["instructor_name"] == "Matt Wilpers")
    check("total_work joules -> kJ", norm["total_work_kj"] == 312.4, norm["total_work_kj"])
    check("PR flag & leaderboard rank", norm["is_total_work_personal_record"] is True and norm["leaderboard_rank"] == 420)
    check("strive score", norm["strive_score"] == 42.5)
    check("caesar discipline maps to rowing", PC._normalize_activity("caesar") == "rowing")
    check("bike_bootcamp maps to HIIT", PC._normalize_activity("bike_bootcamp") == "HIIT")
    check("strength maps to strength_training", PC._normalize_activity("strength") == "strength_training")
    check("boxing maps to boxing", PC._normalize_activity("boxing") == "boxing")

    # Paused ride prefers graph.duration (active pedaling) over wall-clock end - start
    paused = {**raw_complete, "end_time": 1760003600}  # 60m elapsed (30m paused)
    norm_paused = PC.normalize_peloton_workout(paused, graph={"duration": 1800}, default_tz="Europe/London")
    check("paused ride uses active graph.duration (1800s, not 3600s)",
          norm_paused is not None and norm_paused["duration_seconds"] == 1800, norm_paused)

    # Path-traversal workout ID rejected
    bad_id = {**raw_complete, "id": "../me"}
    check("path-traversal peloton_workout_id rejected", PC.normalize_peloton_workout(bad_id) is None)


def test_matching_and_dedupe() -> None:
    p_ride = {
        "peloton_workout_id": "pel-1",
        "day": "2026-12-10",
        "start_time": "2026-12-10T08:00:00Z",
        "end_time": "2026-12-10T08:30:00Z",
        "timezone": "Europe/London",
        "duration_seconds": 1800,
        "fitness_discipline": "cycling",
        "activity_type": "cycling",
        "title": "30 min Power Zone Ride",
        "instructor_name": "Matt Wilpers",
        "total_work_kj": 315.0,
        "avg_output_watts": 175.0,
        "calories": 380.0,
        "average_heart_rate": None,
        "max_heart_rate": None,
        "distance_meters": 15200.0,
        "is_total_work_personal_record": True,
        "performance_graph_json": json.dumps({
            "seconds": [0, 60, 120, 180, 240, 300],
            "heart_rate": [110, 125, 130, 128, 122, 118],
        }),
    }
    hk_ride = {
        "id": "501",
        "source": "healthkit",
        "date": "2026-12-10",
        "start_time": "2026-12-10T08:00:15Z",
        "end_time": "2026-12-10T08:30:10Z",
        "timezone": "Europe/London",
        "duration_seconds": 1795,
        "activity_type": "cycling",
        "name": "Cycling (Peloton)",
        "source_app": "Peloton",
        "calories": 375.0,
        "average_heart_rate": 144.0,
        "max_heart_rate": 168,
        "status": "completed",
    }
    oura_ride = {
        "id": "oura-w-1",
        "source": "oura",
        "day": "2026-12-10",
        "start_datetime": "2026-12-10T08:01:00+00:00",
        "end_datetime": "2026-12-10T08:31:00+00:00",
        "duration": 1800,
        "activity": "cycling",
        "calories": 360.0,
        "distance": 15000.0,
        "intensity": "moderate",
        "average_heart_rate": 142.0,
        "max_heart_rate": 165,
    }
    manual_lift = {
        "id": "502",
        "source": "manual",
        "date": "2026-12-10",
        "start_time": "2026-12-10T17:00:00Z",
        "end_time": "2026-12-10T17:45:00Z",
        "timezone": "Europe/London",
        "duration_seconds": 2700,
        "activity_type": "strength_training",
        "name": "Upper Body",
        "status": "completed",
        "hard_sets": 12,
        "tonnage_sets": 12,
        "tonnage_kg": 4500.0,
    }

    matches = PM.match_peloton_workouts([p_ride], [hk_ride], [oura_ride])
    check("Peloton matched HealthKit ride", matches["pel-1"]["healthkit"] is not None and matches["pel-1"]["healthkit"]["id"] == "501")
    check("Peloton matched Oura ride", matches["pel-1"]["oura"] is not None and matches["pel-1"]["oura"]["id"] == "oura-w-1")

    unified = PM.build_unified_peloton_row(p_ride, matched_hk=hk_ride, matched_oura=oura_ride)
    check("unified name uses Peloton title + instructor", unified["name"] == "30 min Power Zone Ride · Matt Wilpers", unified["name"])
    check("unified matched_sources lists all three", unified["matched_sources"] == ["peloton", "healthkit", "oura"], unified["matched_sources"])
    # HR hierarchy: Peloton HRM > Apple Watch (HealthKit 144/168) > Oura (142/165)
    check("unified HR prioritizes Apple Watch over Oura when Peloton lacks HR",
          unified["average_heart_rate"] == 144.0 and unified["max_heart_rate"] == 168, unified)
    p_with_hrm = {**p_ride, "average_heart_rate": 152.0, "max_heart_rate": 178}
    unified_hrm = PM.build_unified_peloton_row(p_with_hrm, matched_hk=hk_ride, matched_oura=oura_ride)
    check("unified HR prioritizes Peloton chest-strap HRM over Apple Watch/Oura",
          unified_hrm["average_heart_rate"] == 152.0 and unified_hrm["max_heart_rate"] == 178, unified_hrm)

    # workout_home.sessions_from_rows collapses Peloton + HealthKit + Oura -> 1 cardio + 1 manual lift = 2 sessions total
    # Also excludes Peloton meditation, stretching, <10m warmups, and overlapping manual strength
    p_med = {**p_ride, "peloton_workout_id": "p-med", "activity_type": "meditation", "fitness_discipline": "meditation", "start_time": "2026-12-10T21:00:00Z", "end_time": "2026-12-10T21:15:00Z", "duration_seconds": 900}
    p_warmup = {**p_ride, "peloton_workout_id": "p-wu", "start_time": "2026-12-10T07:50:00Z", "end_time": "2026-12-10T07:55:00Z", "duration_seconds": 300}
    p_str_overlap = {**p_ride, "peloton_workout_id": "p-str", "activity_type": "strength_training", "fitness_discipline": "strength", "start_time": "2026-12-10T17:00:00Z", "end_time": "2026-12-10T17:45:00Z", "duration_seconds": 2700}
    sessions = WH.sessions_from_rows([hk_ride, manual_lift], [oura_ride], [p_ride, p_med, p_warmup, p_str_overlap])
    check("sessions_from_rows collapses ride, skips meditation/warmup, dedupes overlapping strength (= 2)",
          len(sessions) == 2, [(s.source, s.id, s.activity_type) for s in sessions])
    sources = sorted(s.source for s in sessions)
    check("surviving sessions are manual + peloton", sources == ["manual", "peloton"], sources)

    # Ambiguous timestamp-less same-day Oura fallback refuses to guess
    oura_no_ts = {"id": "o-nots", "day": "2026-12-10", "activity": "cycling", "duration": 1800}
    m_ambig = PM.match_peloton_workouts([p_ride, {**p_ride, "peloton_workout_id": "pel-2", "start_time": "2026-12-10T18:00:00Z", "end_time": "2026-12-10T18:30:00Z"}], [], [oura_no_ts])
    check("ambiguous timestamp-less Oura fallback refuses to match",
          m_ambig["pel-1"]["oura"] is None and m_ambig["pel-2"]["oura"] is None, m_ambig)
    m_uniq = PM.match_peloton_workouts([p_ride], [], [oura_no_ts])
    check("unique timestamp-less Oura fallback matches",
          m_uniq["pel-1"]["oura"] is not None and m_uniq["pel-1"]["oura"]["id"] == "o-nots", m_uniq)

    # Malformed duration does not raise
    check("malformed duration handled safely",
          PM.match_score(p_ride, {"id": "bad", "day": "2026-12-10", "activity": "cycling", "duration": ""}, other_kind="oura") is None)

    # Muscle heatmap non-cardio classification guard (no false cycling on Peloton stretches/meditation)
    from backend.services import muscle_heatmap as MH
    check("Stretching (Peloton) is NOT misclassified as cycling",
          MH.classify_cardio_activity("stretching", "Stretching (Peloton)") is None)
    check("Peloton Meditation is NOT misclassified as cycling",
          MH.classify_cardio_activity("meditation", "Peloton Meditation") is None)
    check("Peloton boxing maps to boxing muscle profile",
          (MH.classify_cardio_activity("boxing", "20 min Shadowboxing") or {}).get("key") == "boxing")

    # Relaxed activity match when HealthKit bundle is com.onepeloton.*
    p_boot = {**p_ride, "peloton_workout_id": "pel-boot", "fitness_discipline": "bike_bootcamp", "activity_type": "HIIT"}
    hk_other = {**hk_ride, "id": "509", "activity_type": "other", "source_bundle_id": "com.onepeloton.callisto"}
    m2 = PM.match_peloton_workouts([p_boot], [hk_other], [])
    check("Peloton bootcamp matches HealthKit 'other' with com.onepeloton bundle", m2["pel-boot"]["healthkit"] is not None)

    # Two separate rides same day pair 1-to-1 without cross-matching
    p_am = {**p_ride, "peloton_workout_id": "p-am", "start_time": "2026-12-10T07:00:00Z", "end_time": "2026-12-10T07:30:00Z"}
    p_pm = {**p_ride, "peloton_workout_id": "p-pm", "start_time": "2026-12-10T18:00:00Z", "end_time": "2026-12-10T18:30:00Z"}
    hk_am = {**hk_ride, "id": "601", "start_time": "2026-12-10T07:00:10Z", "end_time": "2026-12-10T07:30:05Z"}
    hk_pm = {**hk_ride, "id": "602", "start_time": "2026-12-10T18:00:20Z", "end_time": "2026-12-10T18:30:10Z"}
    m3 = PM.match_peloton_workouts([p_am, p_pm], [hk_am, hk_pm], [])
    check("two same-day rides pair 1-to-1 cleanly",
          m3["p-am"]["healthkit"]["id"] == "601" and m3["p-pm"]["healthkit"]["id"] == "602", m3)

    # Peloton HR sample extraction for Zone 2 fallback
    samples = PM.extract_peloton_hr_samples(p_ride)
    check("extract_peloton_hr_samples parses 6 aware UTC points",
          len(samples) == 6 and samples[0][0].tzinfo == timezone.utc and samples[1][1] == 125, samples[:2])


def test_auth_safety_and_invariants() -> None:
    # Password is never leaked in auth errors, and allow_redirects=False is enforced
    secret_pw = "SuperSecretPelotonPass123!"
    fake_resp = mock.Mock(status_code=403)
    fake_resp.json.return_value = {"error": "access_denied", "error_description": "mfa_required"}
    with mock.patch("pipeline.peloton_client.requests.post", return_value=fake_resp) as m_post:
        try:
            PC.exchange_password_for_tokens("user@example.com", secret_pw)
            check("MFA 403 raises PelotonAuthError", False)
        except PC.PelotonAuthError as exc:
            check("MFA 403 raises PelotonAuthError without leaking password",
                  secret_pw not in str(exc) and "MFA" in str(exc), str(exc))
        _, kwargs = m_post.call_args
        check("Auth0 POST pins allow_redirects=False", kwargs.get("allow_redirects") is False)
        check("Auth0 POST targets auth.onepeloton.com", m_post.call_args[0][0] == PC.PELOTON_AUTH_URL)

    # Non-JSON 200 HTML response raises clean PelotonAuthError (not unhandled ValueError)
    html_resp = mock.Mock(status_code=200)
    html_resp.json.side_effect = ValueError("not json")
    with mock.patch("pipeline.peloton_client.requests.post", return_value=html_resp):
        try:
            PC.exchange_password_for_tokens("user@example.com", secret_pw)
            check("non-JSON 200 raises PelotonAuthError", False)
        except PC.PelotonAuthError as exc:
            check("non-JSON 200 raises PelotonAuthError cleanly", secret_pw not in str(exc), str(exc))

    # Strict ID validation refuses path/query injection
    for bad in ("../me", "abc/def", "abc?x=1", "abc#frag", ""):
        try:
            PC.validate_peloton_id(bad)
            check(f"validate_peloton_id rejects {bad!r}", False)
        except PC.PelotonAuthError:
            check(f"validate_peloton_id rejects {bad!r}", True)

    # Fitness Brief auto-refresh eligibility for Peloton (including 10-min floor)
    today = date(2026, 12, 16)
    check("Peloton cycling triggers Fitness Brief auto-refresh",
          FIB.should_auto_refresh_for_workout(source="peloton", activity_type="cycling", name="30 min PZ Ride", duration_seconds=1800, workout_day=today, today=today))
    check("Peloton <10m warmup ride does NOT trigger Fitness Brief auto-refresh",
          not FIB.should_auto_refresh_for_workout(source="peloton", activity_type="cycling", name="5 min Warm Up Ride", duration_seconds=300, workout_day=today, today=today))
    check("Peloton rowing triggers Fitness Brief auto-refresh",
          FIB.should_auto_refresh_for_workout(source="peloton", activity_type="rowing", name="20 min Row", duration_seconds=1200, workout_day=today, today=today))
    check("Peloton strength does NOT trigger Fitness Brief auto-refresh",
          not FIB.should_auto_refresh_for_workout(source="peloton", activity_type="strength_training", name="20 min Core Strength", duration_seconds=1200, workout_day=today, today=today))
    check("Peloton walking does NOT trigger Fitness Brief auto-refresh",
          not FIB.should_auto_refresh_for_workout(source="peloton", activity_type="walking", name="30 min Outdoor Walk", duration_seconds=1800, workout_day=today, today=today))
    check("Peloton yoga does NOT trigger Fitness Brief auto-refresh",
          not FIB.should_auto_refresh_for_workout(source="peloton", activity_type="yoga", name="20 min Yoga Flow", duration_seconds=1200, workout_day=today, today=today))

    # Registration invariants
    check("peloton_workouts in account_data.BY_USER_ID", "peloton_workouts" in account_data.BY_USER_ID)
    check("peloton_sync_state in account_data.BY_USER_ID", "peloton_sync_state" in account_data.BY_USER_ID)
    sys.path.insert(0, str(ROOT / "mcp_server"))
    import dna_server
    check("peloton_workouts in dna_server._SQL_OWNED_TABLES", "peloton_workouts" in dna_server._SQL_OWNED_TABLES)
    check("peloton_sync_state in dna_server._SQL_OWNED_TABLES", "peloton_sync_state" in dna_server._SQL_OWNED_TABLES)

    # Migration m270 DDL check
    class _RecConn:
        def __init__(self):
            self.stmts: list[str] = []
            self.committed = False
        def execute(self, sql, params=None):
            self.stmts.append(str(sql))
            return self
        def commit(self):
            self.committed = True

    c = _RecConn()
    M270.migrate(c)
    check("m270 creates peloton_workouts", any("CREATE TABLE IF NOT EXISTS peloton_workouts" in s for s in c.stmts))
    check("m270 creates peloton_sync_state", any("CREATE TABLE IF NOT EXISTS peloton_sync_state" in s for s in c.stmts))
    check("m270 commits", c.committed)

    # On-demand Peloton enrichment trigger rules (cycling or Peloton HealthKit source, <=7d)
    today = date(2026, 12, 16)
    check("on-demand triggers on recent Oura cycling",
          PM.should_trigger_peloton_enrichment([{"source": "oura", "activity_type": "cycling", "day": "2026-12-16"}], today=today))
    check("on-demand triggers on recent Oura running/rowing",
          PM.should_trigger_peloton_enrichment([{"source": "oura", "activity_type": "rowing", "day": "2026-12-16"}], today=today))
    check("on-demand triggers on recent Peloton HealthKit strength",
          PM.should_trigger_peloton_enrichment([{"source": "healthkit", "activity_type": "strength_training", "name": "Strength Training (Peloton)", "day": "2026-12-15"}], today=today))
    check("on-demand ignores Oura walking",
          not PM.should_trigger_peloton_enrichment([{"source": "oura", "activity_type": "walking", "day": "2026-12-16"}], today=today))
    check("on-demand ignores >7d cycling backfill",
          not PM.should_trigger_peloton_enrichment([{"source": "oura", "activity_type": "cycling", "day": "2026-11-01"}], today=today))


def _run() -> int:
    test_parse_performance_graph()
    test_normalize_peloton_workout()
    test_matching_and_dedupe()
    test_auth_safety_and_invariants()
    if failures:
        print(f"\nFAIL: {len(failures)} checks failed: {failures}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
