#!/usr/bin/env python3
"""The dashboard Workouts card's rules, without a database (HUD-135).

services/workout_home.py keeps what counts as a session, when two sessions
are one, what a hard set is and which day a session is on as pure functions
over rows. These pin each acceptance criterion that is a rule:

  3   a 67-min manual strength session at 07:00 and Oura's 67-min
      strengthTraining at 08:39 the same day are one session; manual listed
  4   eight Oura walks and nothing else: no session, no figure moves
  5   Oura cycling of 9 min is out, 10 min is in
  6   3 warm-up and 14 working sets: 14 hard sets (the SQL's set list is the
      same constant; test_workouts_home_pg.py runs that SQL)
  7   23:30 in New York, viewed from London the next morning: the New York date
  8   the 8-week average is over 8 full ISO weeks before this one, empty
      weeks counted as zero
  HUD-141 `weeks`: exactly 12 Monday weeks ending with this one, whatever
      weekday today is and in a non-UTC zone; tonnage summed from the
      sessions' counted sets, a manual copy's sets once (Oura's copy adds
      nothing), null with no strength and null for an Oura-only strength
      week, 0 kept as 0; zone 2 null when unread, goal met at the goal

Synthetic fixtures only. Postgres-side checks (scoping, the real SQL) are in
backend/routers/test_workouts_home_pg.py.
"""

import os
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import workout_home as H  # noqa: E402
from backend.services import workout_log as L  # noqa: E402

failures: list[str] = []
LDN = ZoneInfo("Europe/London")
NY = ZoneInfo("America/New_York")
TODAY = date(2026, 10, 14)          # a Wednesday; week starts Mon Oct 12


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:300]}")
        failures.append(name)


_ids = iter(range(1, 10_000))


def manual(day, hhmm="07:00", minutes=67, *, tz=LDN, activity=None, hard=0, status="completed",
           name="Full body with Justas", source="manual", tonnage=None, tonnage_sets=None):
    h, m = map(int, hhmm.split(":"))
    start = datetime(day.year, day.month, day.day, h, m, tzinfo=tz).astimezone(timezone.utc)
    return {"id": next(_ids), "source": source, "name": name, "status": status,
            "start_time": start, "end_time": start + timedelta(minutes=minutes),
            "timezone": tz.key, "duration_seconds": minutes * 60, "activity_type": activity,
            "calories": 400, "exercise_count": 5, "set_count": hard, "total_volume": 1000.0,
            "hard_sets": hard, "average_heart_rate": None, "max_heart_rate": None,
            "tonnage_kg": tonnage or 0,
            "tonnage_sets": tonnage_sets if tonnage_sets is not None else (1 if tonnage is not None else 0)}


def oura(day, hhmm="08:39", minutes=67, activity="strengthTraining", label=None):
    start = datetime(day.year, day.month, day.day, *map(int, hhmm.split(":")), tzinfo=LDN)
    return {"id": f"oura-{next(_ids)}", "day": day.isoformat(), "activity": activity, "label": label,
            "start_datetime": start.isoformat(),
            "end_datetime": (start + timedelta(minutes=minutes)).isoformat(),
            "duration": minutes * 60, "calories": 300.0, "distance": None, "intensity": "moderate",
            "average_heart_rate": 110.0, "max_heart_rate": 150}


def walks(day, n=8):
    return [oura(day, f"{8 + i}:05", 12 + i, activity="walking") for i in range(n)]


def home(manual_rows, oura_rows, today=TODAY):
    return H.figures(H.sessions_from_rows(manual_rows, oura_rows), today)


# ─── 3: dedupe ─────────────────────────────────────────────────────────────

def test_mcp_session_and_oura_strength_count_once():
    m = manual(TODAY, "07:00", 67, hard=17)
    o = oura(TODAY, "08:39", 67)
    out = home([m], [o, *walks(TODAY)])
    t = out["today"]
    check("one session today", len(t["sessions"]) == 1, t)
    check("the manual copy is listed", t["sessions"][0]["id"] == str(m["id"])
          and t["sessions"][0]["source"] == "manual", t)
    check("minutes count once", t["minutes"] == 67, t)
    check("hard sets from the manual copy", t["hard_sets"] == 17, t)
    check("the week counts it once", out["week"]["sessions"] == 1, out["week"])
    check("recent lists it once", [r["id"] for r in out["recent"]] == [str(m["id"])], out["recent"])


def test_dedupe_boundaries():
    # Not overlapping (07:00 vs 15:00), durations 60 vs 70: within 10 min.
    check("10 min apart in length is the same session",
          len(H.sessions_from_rows([manual(TODAY, "07:00", 60)], [oura(TODAY, "15:00", 70)])) == 1)
    # 60 vs 71: 11 min, and 20% of 71 is 14.2 min -> still the same.
    check("within 20% of the longer is the same session",
          len(H.sessions_from_rows([manual(TODAY, "07:00", 60)], [oura(TODAY, "15:00", 71)])) == 1)
    # 30 vs 45: 15 min apart, 20% of 45 is 9 -> max(10, 9) = 10 -> different.
    check("15 min apart on a 45-min session is two sessions",
          len(H.sessions_from_rows([manual(TODAY, "07:00", 30)], [oura(TODAY, "15:00", 45)])) == 2)
    # Overlapping but very different lengths: still one.
    check("overlapping intervals are one session whatever the lengths",
          len(H.sessions_from_rows([manual(TODAY, "07:00", 90)], [oura(TODAY, "07:20", 20)])) == 1)
    check("a different activity is never merged",
          len(H.sessions_from_rows([manual(TODAY, "07:00", 67)],
                                   [oura(TODAY, "07:00", 67, activity="cycling")])) == 2)
    check("a different day is never merged",
          len(H.sessions_from_rows([manual(TODAY, "07:00", 67)],
                                   [oura(TODAY - timedelta(days=1), "07:00", 67)])) == 2)
    check("a manual run matches Oura running",
          len(H.sessions_from_rows([manual(TODAY, "07:00", 30, activity="running")],
                                   [oura(TODAY, "07:05", 31, activity="running")])) == 1)
    check("HealthKit's traditional_strength_training matches strengthTraining",
          len(H.sessions_from_rows([manual(TODAY, "07:00", 60, activity="traditional_strength_training",
                                           source="healthkit")],
                                   [oura(TODAY, "07:00", 60)])) == 1)
    # Two Oura strength sessions, one manual: only one is absorbed, the closer.
    m = manual(TODAY, "07:00", 67)
    near, far = oura(TODAY, "07:05", 66), oura(TODAY, "18:00", 60)
    kept = H.sessions_from_rows([m], [near, far])
    check("one manual absorbs one Oura session, the overlapping one",
          sorted(s.id for s in kept) == sorted([str(m["id"]), far["id"]]), [s.id for s in kept])


def test_manual_with_no_duration():
    """Match a manual entry without duration only to a unique same-day session."""
    m = manual(TODAY, "07:00", 45, hard=8)
    m["duration_seconds"] = None
    m["end_time"] = None
    o = oura(TODAY, "08:20", 45)
    out = home([m], [o])
    check("no duration, one same-day strength session: counted once, manual listed",
          [s["id"] for s in out["today"]["sessions"]] == [str(m["id"])], out["today"])
    check("its minutes are the manual copy's (none)", out["today"]["minutes"] == 0, out["today"])
    two = H.sessions_from_rows([m], [oura(TODAY, "08:20", 45), oura(TODAY, "18:00", 40)])
    check("with two Oura candidates neither is absorbed", len(two) == 3, [s.id for s in two])
    other = H.sessions_from_rows([m], [oura(TODAY, "08:20", 45, activity="cycling")])
    check("a different activity is still not absorbed", len(other) == 2)
    yday = H.sessions_from_rows([m], [oura(TODAY - timedelta(days=1), "08:20", 45)])
    check("nor one on another day", len(yday) == 2)
    walks_only = H.sessions_from_rows([m], [oura(TODAY, "08:00", 30), *walks(TODAY)])
    check("walks are not candidates", len(walks_only) == 1, [s.id for s in walks_only])


# ─── 4 and 5: what counts ──────────────────────────────────────────────────

def test_walks_alone_are_no_session():
    out = home([], walks(TODAY, 8))
    check("no session today", out["today"]["sessions"] == [] and out["today"]["minutes"] == 0)
    check("no week figure", out["week"]["sessions"] == 0 and out["week"]["hard_sets"] == 0)
    check("no recent rows", out["recent"] == [])
    check("house and yard work are ambient too",
          home([], [oura(TODAY, activity="houseWork"), oura(TODAY, activity="yardwork")])["today"]["sessions"] == [])
    check("a HealthKit walk in manual_workouts is not a session either",
          home([manual(TODAY, activity="walking", source="healthkit")], [])["today"]["sessions"] == [])


def test_ten_minute_floor():
    check("cycling 9 min is out", home([], [oura(TODAY, "10:00", 9, activity="cycling")])["today"]["sessions"] == [])
    check("cycling 10 min is in", len(home([], [oura(TODAY, "10:00", 10, activity="cycling")])["today"]["sessions"]) == 1)
    check("a short manual session still counts (the floor is Oura's)",
          len(home([manual(TODAY, minutes=5)], [])["today"]["sessions"]) == 1)
    check("an in-progress manual workout is not a session",
          home([manual(TODAY, status="in_progress")], [])["today"]["sessions"] == [])
    mixed = home([], [oura(TODAY, "09:00", 55, activity="pilates"), oura(TODAY, "18:00", 45, activity="yoga"),
                      *walks(TODAY, 6)])
    check("pilates and yoga count, walks don't", mixed["today"]["minutes"] == 100
          and len(mixed["today"]["sessions"]) == 2, mixed["today"])
    check("several sessions: listed newest first",
          [s["activity_type"] for s in mixed["today"]["sessions"]] == ["yoga", "pilates"], mixed["today"])


# ─── 6: hard sets ──────────────────────────────────────────────────────────

def test_hard_sets():
    sets = ([("warmup", False)] * 3) + ([("working", False)] * 14)
    check("3 warm-up and 14 working is 14", sum(L.is_hard_set(t, w) for t, w in sets) == 14)
    check("failure and drop sets are hard", L.is_hard_set("failure") and L.is_hard_set("drop"))
    check("a working set of a warm-up exercise is not", not L.is_hard_set("working", True))
    check("an unset type is a working set", L.is_hard_set(None))
    check("a placeholder set (nothing counted) is not hard", not L.is_hard_set("working", False, False))
    check("the SQL leaves placeholders out too",
          all(f"ms.{c} IS NOT NULL" in H.MANUAL_SQL for c in L.SET_DATA_FIELDS))
    check("the sets join names the owner", "ms.user_id = mw.user_id" in H.MANUAL_SQL)
    check("the SQL counts the same types", all(f"'{t}'" in H.MANUAL_SQL for t in L.HARD_SET_TYPES)
          and "'warmup'" not in H.MANUAL_SQL.split("hard_sets")[0].split("total_volume")[-1]
          and "is_warmup_exercise" in H.MANUAL_SQL)


# ─── 7: local day ──────────────────────────────────────────────────────────

def test_new_york_evening_seen_from_london():
    ny_day = date(2026, 10, 13)
    m = manual(ny_day, "23:30", 60, tz=NY, hard=10)
    check("the instant is already the 14th in London",
          m["start_time"].astimezone(LDN).date() == date(2026, 10, 14))
    check("the session's day is New York's", H.manual_local_day(m["start_time"], "America/New_York") == ny_day)
    out = home([m], [], today=date(2026, 10, 14))
    check("not on London's today", out["today"]["sessions"] == [], out["today"])
    check("last strength was yesterday",
          out["last_strength"] and out["last_strength"]["date"] == "2026-10-13"
          and out["last_strength"]["days_ago"] == 1, out["last_strength"])
    check("listed under its New York date", out["recent"][0]["date"] == "2026-10-13", out["recent"])


def test_legacy_naive_timestamps_are_london():
    naive = datetime(2026, 7, 1, 23, 30)      # BST: 22:30 UTC
    check("a naive timestamp is read as London",
          H.manual_local_day(naive, None) == date(2026, 7, 1))


# ─── 8: weeks ──────────────────────────────────────────────────────────────

def test_weeks_and_eight_week_average():
    ws = H.week_start(TODAY)
    check("weeks start on Monday", ws == date(2026, 10, 12) and ws.weekday() == 0)
    check("a Monday is its own week start", H.week_start(date(2026, 10, 12)) == date(2026, 10, 12))
    check("a Sunday belongs to the week before", H.week_start(date(2026, 10, 18)) == date(2026, 10, 12))
    rows = []
    # Prior weeks: 3 sessions in week -1 (5 hard sets each), 2 in week -3,
    # nothing in the other six. And one 9 weeks back, which is outside.
    for d in range(3):
        rows.append(manual(ws - timedelta(days=7 - d), hard=5))
    for d in range(2):
        rows.append(manual(ws - timedelta(days=21 - d), hard=4))
    rows.append(manual(ws - timedelta(days=60), hard=50))
    # This week: Monday and today.
    rows += [manual(ws, hard=6), manual(TODAY, hard=7)]
    out = home(rows, [])
    w = out["week"]
    check("this week's sessions", w["sessions"] == 2, w)
    check("this week's hard sets", w["hard_sets"] == 13, w)
    check("avg sessions = 5 / 8, empty weeks are zeros", w["avg_sessions_8w"] == round(5 / 8, 1), w)
    check("avg hard sets = 23 / 8", w["avg_hard_sets_8w"] == round(23 / 8, 1), w)
    check("week_start is Monday", w["week_start"] == "2026-10-12", w)
    check("the 8th week back counts, the 9th doesn't",
          home([manual(ws - timedelta(days=56))], [])["week"]["avg_sessions_8w"] == round(1 / 8, 1)
          and home([manual(ws - timedelta(days=57))], [])["week"]["avg_sessions_8w"] == 0.0)


def test_last_strength_and_recent():
    out = home([manual(TODAY - timedelta(days=2), hard=12, name="Legs")],
               [oura(TODAY, "18:00", 40, activity="cycling")])
    ls = out["last_strength"]
    check("last strength is the strength session, not the latest", ls["name"] == "Legs" and ls["days_ago"] == 2, ls)
    check("recent holds at most 2, newest first",
          [r["source"] for r in out["recent"]] == ["oura", "manual"], out["recent"])
    check("recent rows are UnifiedWorkout-shaped plus hard_sets",
          all(set(r) >= {"id", "source", "date", "start_time", "name", "duration_seconds", "activity_type",
                         "calories", "distance", "exercise_count", "set_count", "total_volume", "intensity",
                         "average_heart_rate", "max_heart_rate", "status", "hard_sets"} for r in out["recent"]))
    check("ids are strings", all(isinstance(r["id"], str) for r in out["recent"]))
    check("Oura strength is strength too",
          home([], [oura(TODAY)])["last_strength"]["source"] == "oura")
    check("no strength at all is null", home([], [oura(TODAY, activity="cycling")])["last_strength"] is None)
    many = home([manual(TODAY - timedelta(days=i)) for i in range(5)], [])
    check("only two recent", len(many["recent"]) == 2)


def test_the_shape():
    out = home([], [])
    check("top-level keys from figures", set(out) == {"today", "week", "last_strength", "recent"}, set(out))
    check("today keys", set(out["today"]) == {"date", "sessions", "minutes", "hard_sets"})
    check("week keys", set(out["week"]) == {"sessions", "hard_sets", "avg_sessions_8w", "avg_hard_sets_8w",
                                           "week_start"})
    src = open(os.path.join(ROOT, "backend", "services", "workout_home.py")).read()
    body = src[src.index("def build_home("):]
    for k in ("active", "has_any", "oura_connected", "weeks", "zone2_goal_minutes", "zone2_range"):
        check(f"build_home adds {k}", f'out["{k}"]' in body)


# ─── HUD-141: weeks ────────────────────────────────────────────────────────

def test_twelve_monday_weeks_any_weekday():
    for today in [date(2026, 10, 12) + timedelta(days=i) for i in range(7)] + [date(2026, 1, 1), date(2026, 3, 29)]:
        weeks = H.trend_weeks([], today, {}, 180)
        starts = [date.fromisoformat(w["week_start"]) for w in weeks]
        check(f"{today} ({today:%a}): 12 weeks", len(weeks) == 12, len(weeks))
        check(f"{today}: all Mondays", all(d.weekday() == 0 for d in starts), starts)
        check(f"{today}: consecutive, oldest first",
              all(b - a == timedelta(days=7) for a, b in zip(starts, starts[1:])), starts)
        check(f"{today}: the last is this week", starts[-1] == H.week_start(today) and starts[-1] <= today
              < starts[-1] + timedelta(days=7), starts[-1])
    check("Sunday Oct 11 2026's 12 weeks start Jul 20",
          H.trend_weeks([], date(2026, 10, 11), {}, 180)[0]["week_start"] == "2026-07-20")


def test_weeks_in_a_non_utc_zone():
    # 23:30 Sunday Oct 11 in New York is 03:30 Monday UTC and 04:30 London:
    # it is the New York Sunday, so the week of Oct 5, not Oct 12.
    s = manual(date(2026, 10, 11), "23:30", 45, tz=NY, activity="strength_training", tonnage=500)
    weeks = {w["week_start"]: w for w in H.trend_weeks(H.sessions_from_rows([s], []), TODAY, {}, 180)}
    check("NY Sunday 23:30 is in the week of Oct 5",
          weeks["2026-10-05"]["strength_sessions"] == 1 and weeks["2026-10-12"]["strength_sessions"] == 0,
          (weeks["2026-10-05"], weeks["2026-10-12"]))
    # Tokyo, Monday 06:00 local is Sunday 21:00 UTC: Monday's week.
    t = manual(date(2026, 10, 12), "06:00", 45, tz=ZoneInfo("Asia/Tokyo"), tonnage=300)
    weeks = {w["week_start"]: w for w in H.trend_weeks(H.sessions_from_rows([t], []), TODAY, {}, 180)}
    check("Tokyo Monday 06:00 is in the week of Oct 12", weeks["2026-10-12"]["tonnage_kg"] == 300,
          weeks["2026-10-12"])


def test_tonnage():
    ws = H.week_start(TODAY)
    rows = [
        # This week: two manual strength sessions, 8420.4 kg and 1000 kg.
        manual(ws, tonnage=8420.4, tonnage_sets=12),
        manual(TODAY, "18:00", 30, tonnage=1000, tonnage_sets=3),
        # A cycling session with weights logged: not strength, adds nothing.
        manual(TODAY, "12:00", 40, activity="cycling", tonnage=9999, tonnage_sets=4),
        # Week -1: manual strength with sets plus Oura's copy of it: one session.
        manual(ws - timedelta(days=5), tonnage=4000, tonnage_sets=10),
        # Week -2: sets logged, all at bodyweight (weight 0): 0, not null.
        manual(ws - timedelta(days=12), tonnage=0, tonnage_sets=6),
        # Week -4: a strength session with no counted sets (warm-ups only).
        manual(ws - timedelta(days=26), tonnage=None, tonnage_sets=0),
    ]
    ouras = [
        oura(ws - timedelta(days=5)),                 # absorbed by the manual copy
        oura(ws - timedelta(days=19)),                # week -3: Oura-only strength
        oura(TODAY, "06:00", 40, activity="running"),
    ]
    weeks = H.trend_weeks(H.sessions_from_rows(rows, ouras), TODAY, {}, 180)
    by = {w["week_start"]: w for w in weeks}
    w0, w1, w2, w3, w4 = (by[(ws - timedelta(weeks=i)).isoformat()] for i in range(5))
    check("this week: 2 strength sessions, 9420 kg (rounded, cycling excluded)",
          w0["strength_sessions"] == 2 and w0["tonnage_kg"] == 9420, w0)
    check("tonnage is an int", isinstance(w0["tonnage_kg"], int), type(w0["tonnage_kg"]))
    check("manual + Oura copy: 1 session, its sets once",
          w1["strength_sessions"] == 1 and w1["tonnage_kg"] == 4000, w1)
    check("bodyweight sets: 0 kg, not null", w2["strength_sessions"] == 1 and w2["tonnage_kg"] == 0, w2)
    check("Oura-only strength week: 1 session, null tonnage",
          w3["strength_sessions"] == 1 and w3["tonnage_kg"] is None, w3)
    check("strength with no counted sets: null tonnage",
          w4["strength_sessions"] == 1 and w4["tonnage_kg"] is None, w4)
    empty = [w for w in weeks if w["week_start"] < (ws - timedelta(weeks=4)).isoformat()]
    check("no strength: 0 sessions and null tonnage",
          len(empty) == 7 and all(w["strength_sessions"] == 0 and w["tonnage_kg"] is None for w in empty), empty)
    check("a session's tonnage reads from tonnage_sets, not the sum",
          H.manual_session(manual(TODAY, tonnage=0, tonnage_sets=0)).tonnage_kg is None
          and H.manual_session(manual(TODAY, tonnage=0, tonnage_sets=2)).tonnage_kg == 0.0)
    check("an Oura session has no tonnage", H.oura_session(oura(TODAY)).tonnage_kg is None)
    check("a week from before the window is not in it",
          all(w["week_start"] >= (ws - timedelta(weeks=11)).isoformat() for w in
              H.trend_weeks(H.sessions_from_rows([manual(ws - timedelta(weeks=12), tonnage=1)], []), TODAY, {}, 1))
          and sum(w["strength_sessions"] for w in
                  H.trend_weeks(H.sessions_from_rows([manual(ws - timedelta(weeks=12), tonnage=1)], []),
                                TODAY, {}, 1)) == 0)


def test_weekly_hard_sets():
    ws = H.week_start(TODAY)
    rows = [
        manual(ws, hard=12, tonnage=5000, tonnage_sets=12),
        manual(TODAY, "18:00", 30, hard=5, tonnage=1000, tonnage_sets=5),
        # Not strength: its hard sets stay out of the strength band.
        manual(TODAY, "12:00", 40, activity="cycling", hard=4),
        # Week -1: manual + Oura's copy, counted once.
        manual(ws - timedelta(days=5), hard=9, tonnage=4000, tonnage_sets=9),
        # Week -2: timed-only sets (planks): hard sets, no tonnage.
        manual(ws - timedelta(days=12), hard=6, tonnage=None, tonnage_sets=0),
    ]
    ouras = [oura(ws - timedelta(days=5)), oura(ws - timedelta(days=19))]   # week -3 Oura only
    weeks = H.trend_weeks(H.sessions_from_rows(rows, ouras), TODAY, {}, 180)
    w = [weeks[-1 - i] for i in range(4)]
    check("this week: 12 + 5 strength hard sets, cycling's out", w[0]["hard_sets"] == 17, w[0])
    check("manual + Oura copy: the manual's 9 once", w[1]["hard_sets"] == 9 and w[1]["strength_sessions"] == 1, w[1])
    check("timed-only sets: hard_sets > 0, tonnage null",
          w[2]["hard_sets"] == 6 and w[2]["tonnage_kg"] is None and w[2]["strength_sessions"] == 1, w[2])
    check("Oura-only strength: 0 hard sets", w[3]["hard_sets"] == 0 and w[3]["strength_sessions"] == 1, w[3])
    check("no strength: 0, an int", all(x["hard_sets"] == 0 and isinstance(x["hard_sets"], int)
                                        for x in weeks[:8]), weeks[:8])
    check("counted from the same per-session figure as week.hard_sets",
          H.figures(H.sessions_from_rows(rows[:2], []), TODAY)["week"]["hard_sets"] == w[0]["hard_sets"])


def test_tonnage_set_predicate():
    # The SQL that picks the sets: the same hard-set types, not a warm-up
    # exercise, a weight and reps. test_workouts_home_pg.py runs it.
    p = H._TONNAGE_SET
    check("hard types only (warm-up sets out)", all(f"'{t}'" in p for t in L.HARD_SET_TYPES)
          and "'warmup'" not in p, p)
    check("warm-up exercises out", "NOT COALESCE(ms.is_warmup_exercise, FALSE)" in p, p)
    check("needs a weight and reps (placeholder sets out)",
          "ms.weight_kg IS NOT NULL" in p and "ms.reps IS NOT NULL" in p, p)
    check("the manual SQL sums weight_kg x reps under it",
          "SUM(ms.weight_kg * ms.reps) FILTER (WHERE " + p in H.MANUAL_SQL)


def test_zone2_in_weeks():
    ws = H.week_start(TODAY)
    by_week = {ws.isoformat(): 180, (ws - timedelta(weeks=1)).isoformat(): 179,
               (ws - timedelta(weeks=20)).isoformat(): 999}
    weeks = H.trend_weeks([], TODAY, by_week, 180)
    check("this week at the goal is met", weeks[-1]["zone2_minutes"] == 180 and weeks[-1]["zone2_goal_met"] is True,
          weeks[-1])
    check("one under is not", weeks[-2]["zone2_minutes"] == 179 and weeks[-2]["zone2_goal_met"] is False, weeks[-2])
    check("a missing week is 0", weeks[0]["zone2_minutes"] == 0 and weeks[0]["zone2_goal_met"] is False, weeks[0])
    unread = H.trend_weeks([], TODAY, None, 180)
    check("unread zone 2 is null, never 0",
          all(w["zone2_minutes"] is None and w["zone2_goal_met"] is None for w in unread), unread[0])
    check("week keys", set(weeks[0]) == {"week_start", "zone2_minutes", "zone2_goal_met",
                                         "strength_sessions", "hard_sets", "tonnage_kg"}, set(weeks[0]))


def test_zone2_weekly_matches_the_endpoint_math():
    # services/zone2 is what /api/oura/zone2 and /home both call. Over the
    # card's window, its weeks are the 12 card weeks.
    from backend.services import zone2 as Z
    start = H.week_start(TODAY) - timedelta(weeks=11)
    by_day = {(start + timedelta(days=i)).isoformat(): (i % 7) * 5 for i in range(0, 84, 3)}
    weekly = Z.weekly_minutes(Z.daily(by_day, start, TODAY))
    check("12 weekly buckets over the card's window", len(weekly) == 12, sorted(weekly))
    weeks = H.trend_weeks([], TODAY, weekly, 180)
    check("card weeks carry the endpoint's weekly minutes",
          [w["zone2_minutes"] for w in weeks] == [weekly[k] for k in sorted(weekly)])
    src = open(os.path.join(ROOT, "backend", "routers", "oura.py")).read()
    body = src[src.index("def get_zone2("):src.index("class HRZone")]
    check("/api/oura/zone2 reads through services/zone2",
          all(f"_zone2.{f}(" in body for f in ("settings", "minutes_by_day", "daily", "weekly_minutes"))
          and "oura_heart_rate" not in body, body[:200])


def test_daily_tonnage():
    """HUD-560: the Body comp lane's tonnage by local day, counted as the
    weekly tonnage counts it."""
    rows = [
        manual(TODAY, tonnage=1000),
        manual(TODAY, "18:00", 30, tonnage=500.4),
        manual(TODAY, "12:00", 40, activity="cycling", tonnage=9999),
        # 23:30 in New York is Oct 12 there, Oct 13 in UTC and London.
        manual(date(2026, 10, 12), "23:30", 45, tz=NY, tonnage=2000),
        manual(TODAY - timedelta(days=40), tonnage=777),            # before the window
        manual(TODAY - timedelta(days=3), tonnage=None, tonnage_sets=0),  # nothing counted
    ]
    seen = {}
    real = H._manual

    def fake(conn, user_id, where, params, tail=""):
        seen["where"], seen["params"] = where, params
        return rows
    H._manual = fake
    try:
        got = H.daily_tonnage(None, 1, TODAY - timedelta(days=30), TODAY)
    finally:
        H._manual = real
    check("daily tonnage: same-day sessions add, cycling and stale rows don't",
          got == {"2026-10-14": 1500, "2026-10-12": 2000}, got)
    check("daily tonnage is ints", all(isinstance(v, int) for v in got.values()), got)
    check("daily tonnage reads by local day, on the indexed start_time range",
          "_LOCAL_DAY" not in seen["where"] and "mw.start_time >= %s::timestamp" in seen["where"]
          and "BETWEEN %s AND %s" in seen["where"], seen)


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
