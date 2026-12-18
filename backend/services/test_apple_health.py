#!/usr/bin/env python3
"""Apple Health (HUD-25): sessions from sleep segments, the primary source per
metric, and that every statement is scoped to its person.

The parts worth pinning are the ones that would look right in a screenshot
and be wrong in the numbers:

  * an iPhone "in bed" window and the Watch's staged night are two sessions,
    never one, and only a session with time asleep is a night's sleep;
  * overlapping segments (in bed over asleep, a stage written twice) are a
    union, not a sum;
  * Oura's HRV (RMSSD) and Apple's (SDNN) are never reported as one measure;
  * the order a summary picks sources in is the documented one.

`python backend/services/test_apple_health.py`.
"""

import ast
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import apple_health as ah  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


UTC = timezone.utc
NIGHT = datetime(2026, 10, 8, 22, 0, tzinfo=UTC)   # 11pm in London (BST)


def seg(stage, start_min, end_min, source="com.apple.health.watch", name="Alex's Watch",
        tz="Europe/London"):
    return {"stage": stage, "start_at": NIGHT + timedelta(minutes=start_min),
            "end_at": NIGHT + timedelta(minutes=end_min), "timezone": tz,
            "source_bundle_id": source, "source_name": name, "device_name": "Apple Watch"}


def test_union_not_sum():
    a = NIGHT
    spans = [(a, a + timedelta(hours=2)), (a + timedelta(hours=1), a + timedelta(hours=3)),
             (a + timedelta(hours=5), a + timedelta(hours=6))]
    check("overlapping spans count once", ah._union_seconds(spans) == 4 * 3600,
          ah._union_seconds(spans))
    check("an empty or inverted span is nothing",
          ah._union_seconds([(a, a), (a + timedelta(hours=1), a)]) == 0)


def test_staged_night():
    segs = [seg("in_bed", 0, 480), seg("asleep_core", 15, 120), seg("asleep_deep", 120, 180),
            seg("asleep_rem", 180, 240), seg("awake", 240, 250), seg("asleep_core", 250, 470)]
    sessions = ah.build_sessions(segs)
    check("one session", len(sessions) == 1, len(sessions))
    s = sessions[0]
    check("filed under the morning it ended, local", s["day"] == date(2026, 10, 9), s["day"])
    check("asleep is the union of asleep stages", s["asleep_seconds"] == (225 + 220) * 60,
          s["asleep_seconds"])
    check("deep and REM by stage", s["deep_seconds"] == 3600 and s["rem_seconds"] == 3600)
    check("in bed from in_bed", s["in_bed_seconds"] == 480 * 60)
    check("awake", s["awake_seconds"] == 600)
    check("has stages", s["has_stages"])


def test_gap_splits_and_sources_do_not_merge():
    segs = [seg("asleep_core", 0, 60), seg("asleep_core", 200, 260),
            seg("in_bed", 0, 480, source="com.apple.Health", name="iPhone")]
    sessions = ah.build_sessions(segs)
    watch = [s for s in sessions if s["source_bundle_id"] == "com.apple.health.watch"]
    phone = [s for s in sessions if s["source_bundle_id"] == "com.apple.Health"]
    check("a gap over an hour is two sessions", len(watch) == 2, len(watch))
    check("the iPhone's in-bed is its own session", len(phone) == 1 and phone[0]["asleep_seconds"] == 0)
    ah.mark_primary(sessions)
    primaries = [s for s in sessions if s["is_primary"]]
    check("one primary per night", len(primaries) == 1, len(primaries))
    check("in bed alone is never the night's sleep", not phone[0]["is_primary"])


def test_primary_prefers_stages_then_apple():
    unstaged = [seg("asleep_unspecified", 0, 500, source="com.example.sleepapp", name="SleepApp")]
    staged = [seg("asleep_core", 0, 300), seg("asleep_deep", 300, 400)]
    sessions = ah.mark_primary(ah.build_sessions(unstaged + staged))
    pick = next(s for s in sessions if s["is_primary"])
    check("staged beats a longer unstaged session", pick["source_bundle_id"] == "com.apple.health.watch")
    a = [seg("asleep_core", 0, 300, source="com.ouraring.oura", name="Oura")]
    b = [seg("asleep_core", 0, 200)]
    sessions = ah.mark_primary(ah.build_sessions(a + b))
    pick = next(s for s in sessions if s["is_primary"])
    check("Apple's device beats a copy written by another app", pick["source_bundle_id"].startswith("com.apple."))


def test_absurd_sessions_dropped():
    segs = [seg("asleep_core", 0, 60 * 30)]
    check("a 30-hour session is not sleep", ah.build_sessions(segs) == [])


def test_pick_order_is_documented():
    doc = ah.__doc__
    for metric, order in ah.PRIMARY_ORDER.items():
        names = {"oura": "Oura", "apple_health": "Apple Health", "withings": "Withings"}
        line = re.search(rf"^\s*{metric}\s+(.*)$", doc, re.M)
        check(f"{metric}: the module docstring states its order", bool(line), metric)
        if line:
            bare = re.sub(r"\([^)]*\)", "", line.group(1))
            listed = [n.strip() for n in re.split(r"→", bare)]
            want = [names[o] for o in order]
            check(f"{metric}: docstring order matches PRIMARY_ORDER", listed == want,
                  f"{listed} vs {want}")


def test_pick():
    got = ah.pick("sleep", {"oura": {"value": 27000}, "apple_health": {"value": 25000}})
    check("sleep: Oura first", got["source"] == "oura" and got["value"] == 27000)
    check("both kept", got["by_source"] == {"oura": 27000, "apple_health": 25000})
    got = ah.pick("steps", {"oura": {"value": 9000}, "apple_health": {"value": 11000}})
    check("steps: Apple first", got["source"] == "apple_health" and got["value"] == 11000)
    got = ah.pick("hrv", {"oura": None, "apple_health": {"value": 48.0}})
    check("hrv falls back to Apple and says SDNN", got["source"] == "apple_health" and got["measure"] == "sdnn")
    got = ah.pick("hrv", {"oura": {"value": 61.0}, "apple_health": {"value": 48.0}})
    check("hrv from Oura says RMSSD", got["measure"] == "rmssd")
    got = ah.pick("body_mass", {"withings": {"value": 75.0}, "apple_health": {"value": 75.5}})
    check("body mass: Withings first", got["source"] == "withings")
    check("nothing is None", ah.pick("vo2_max", {"oura": None, "apple_health": None}) is None)
    check("a zero is a value", ah.pick("steps", {"apple_health": {"value": 0}})["value"] == 0)


def test_hrv_and_rhr_name_their_statistic():
    got = ah.pick("hrv", {"oura": {"value": 45.0}, "apple_health": {"value": 38.0}})
    check("HRV by_source keys name the measure",
          got["by_source"] == {"oura_rmssd": 45.0, "apple_health_sdnn": 38.0}, got["by_source"])
    got = ah.pick("resting_heart_rate", {"oura": {"value": 48.0}, "apple_health": {"value": 58.0}})
    check("resting HR carries its definition", got["definition"] == "lowest_overnight")
    check("resting HR by_source keys name the definition",
          got["by_source"] == {"oura_lowest_overnight": 48.0, "apple_health_daytime_estimate": 58.0},
          got["by_source"])
    got = ah.pick("resting_heart_rate", {"apple_health": {"value": 58.0}})
    check("Apple resting HR is a daytime estimate", got["definition"] == "daytime_estimate")


def test_one_source_per_window_for_hrv_and_rhr():
    days = [f"2026-10-0{i}" for i in range(9, 2, -1)]          # 7 days
    oura = {d: {"hrv": {"value": 50.0}, "resting_heart_rate": {"value": 48.0}} for d in days if d != "2026-10-06"}
    apple = {d: {"hrv": {"value": 35.0}, "resting_heart_rate": {"value": 57.0}} for d in days[:3]}
    rows = {r["day"]: r for r in ah.summarize(days, oura, apple, {})}
    measures = {r["hrv"]["measure"] for r in rows.values() if r["hrv"]}
    check("one HRV measure across the window", measures == {"rmssd"}, measures)
    check("the day Oura missed is a gap, not SDNN", "2026-10-06" not in rows or rows["2026-10-06"]["hrv"] is None)
    defs = {r["resting_heart_rate"]["definition"] for r in rows.values() if r["resting_heart_rate"]}
    check("one resting-HR definition across the window", defs == {"lowest_overnight"}, defs)
    # Apple has more days: then Apple for the whole window.
    oura2 = {days[0]: {"hrv": {"value": 50.0}}}
    apple2 = {d: {"hrv": {"value": 35.0}} for d in days}
    rows2 = ah.summarize(days, oura2, apple2, {})
    check("the source with most days wins the window",
          {r["hrv"]["measure"] for r in rows2 if r["hrv"]} == {"sdnn"})
    check("steps still pick per day", ah.summarize(["2026-10-09"], {"2026-10-09": {"steps": {"value": 5}}},
                                                   {}, {})[0]["steps"]["source"] == "oura")


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _FakeConn:
    def __init__(self, rows_by_table):
        self.rows_by_table = rows_by_table

    def execute(self, sql, params=None):
        for table, rows in self.rows_by_table.items():
            if f"FROM {table}" in sql:
                return _Rows(rows)
        return _Rows([])


def test_oura_resting_hr_is_the_lowest():
    conn = _FakeConn({"oura_sleep_sessions": [{
        "day": "2026-10-09", "total_sleep_duration": 27000, "deep_sleep_duration": 1, "rem_sleep_duration": 1,
        "light_sleep_duration": 1, "awake_time": 1, "time_in_bed": 1, "average_hrv": 52.0,
        "lowest_heart_rate": 47}]})
    got = ah.oura_daily(conn, 7, date(2026, 10, 9), date(2026, 10, 9))["2026-10-09"]
    check("Oura resting HR is lowest_heart_rate", got["resting_heart_rate"]["value"] == 47.0, got)
    check("Oura HRV says RMSSD", got["hrv"]["measure"] == "rmssd")
    src = open(os.path.join(ROOT, "backend", "services", "apple_health.py")).read()
    check("the Oura loader does not read the average", "average_heart_rate" not in src)


def test_vo2_max_method():
    t = NIGHT
    watch = [{"value": 44.1, "start_at": t, "source_bundle_id": "com.apple.health.x", "source_name": "Watch",
              "test_type": "predicted_submax"}]
    check("an Apple Watch value is an estimate",
          ah.daily_sample_value("vo2_max", watch)["method"] == "Apple Watch estimate")
    lab = [{"value": 52.0, "start_at": t, "source_bundle_id": "com.lab.app", "source_name": "Lab",
            "test_type": "max_exercise"}]
    check("a maximal test says so", ah.daily_sample_value("vo2_max", lab)["method"] == "maximal exercise test")
    check("unknown is said as unknown", ah.vo2_method(None, "com.other") == "test type not recorded")
    mig = open(os.path.join(ROOT, "backend", "migrations", "m177_apple_health.py")).read()
    check("test_type is stored", "test_type TEXT" in mig)


def test_vo2_max_is_oura_then_apple_health():
    """HUD-489: Oura's VO2 max ranks above Apple Health's."""
    check("the order", ah.PRIMARY_ORDER["vo2_max"] == ("oura", "apple_health"), ah.PRIMARY_ORDER["vo2_max"])
    both = ah.pick("vo2_max", {"oura": {"value": 47.0, "method": ah.OURA_VO2_METHOD},
                               "apple_health": {"value": 44.1, "method": "Apple Watch estimate"}})
    check("both measured the day: Oura's figure", both["source"] == "oura" and both["value"] == 47.0, both)
    check("and it says whose estimate it is", both["detail"] == {"method": "Oura estimate"}, both)
    check("Apple Health's stays under by_source", both["by_source"] == {"oura": 47.0, "apple_health": 44.1}, both)


def test_vo2_max_uses_one_source_per_window_by_rank():
    """Two models' estimates are never one series: a switch between them
    reads as a change in fitness (personal-trainer review, HUD-489)."""
    check("VO2 max is picked once per window", "vo2_max" in ah.WINDOW_PICKED and "vo2_max" in ah.WINDOW_BY_RANK)
    check("HRV and resting HR still go to the source with most days",
          "hrv" not in ah.WINDOW_BY_RANK and "resting_heart_rate" not in ah.WINDOW_BY_RANK)
    days = [f"2026-11-{d:02d}" for d in range(10, 0, -1)]
    apple_every_day = {d: {"vo2_max": {"value": 44.0, "method": "Apple Watch estimate"}} for d in days}
    one_oura = {"2026-11-03": {"vo2_max": {"value": 47.0, "method": ah.OURA_VO2_METHOD}}}
    by_src = {"oura": one_oura, "apple_health": apple_every_day, "withings": {}}
    check("one Oura estimate takes the window from ten Apple Watch days",
          ah.window_source("vo2_max", days, by_src) == "oura")
    rows = {r["day"]: r["vo2_max"] for r in ah.summarize(days, one_oura, apple_every_day, {})}
    got = {d: v for d, v in rows.items() if v}
    check("the window shows Oura's estimate and only Oura's",
          set(got) == {"2026-11-03"} and got["2026-11-03"]["source"] == "oura"
          and got["2026-11-03"]["value"] == 47.0, got)
    check("with Apple Health's figure for that day still under by_source",
          got["2026-11-03"]["by_source"] == {"oura": 47.0, "apple_health": 44.0}, got)
    check("a day Oura has nothing for is not the Watch's figure", rows.get("2026-11-04") is None, rows.get("2026-11-04"))

    no_oura = ah.summarize(days, {}, apple_every_day, {})
    check("a window Oura has nothing in is Apple Health's, every day, named",
          len(no_oura) == 10 and all(r["vo2_max"]["source"] == "apple_health"
                                     and r["vo2_max"]["detail"] == {"method": "Apple Watch estimate"} for r in no_oura),
          no_oura[:2])
    oura_no_value = {"2026-11-03": {"vo2_max": {"value": None}}, "2026-11-02": {"sleep": {"value": 27000}}}
    check("an Oura day with no VO2 value doesn't take the window",
          ah.window_source("vo2_max", days, {"oura": oura_no_value, "apple_health": apple_every_day}) == "apple_health")
    check("nothing anywhere is no source", ah.window_source("vo2_max", days, {"oura": {}, "apple_health": {}}) is None)
    # Rank, not recency or count: far more than WINDOW_PICK_DAYS of Apple history.
    long_days = [(date(2026, 11, 10) - timedelta(days=i)).isoformat() for i in range(400)]
    apple_long = {d: {"vo2_max": {"value": 44.0}} for d in long_days}
    old_oura = {long_days[-1]: {"vo2_max": {"value": 46.0}}}
    check("an Oura estimate anywhere in a long window still takes it",
          ah.window_source("vo2_max", long_days, {"oura": old_oura, "apple_health": apple_long}) == "oura")


def test_oura_vo2_loader():
    conn = _FakeConn({"oura_vo2_max": [{"day": "2026-11-03", "vo2_max": 47}]})
    got = ah.oura_vo2_daily(conn, 7, date(2026, 11, 1), date(2026, 11, 3))
    check("a day's row becomes a vo2_max candidate with its method",
          got == {"2026-11-03": {"vo2_max": {"value": 47.0, "method": "Oura estimate"}}}, got)
    src = open(os.path.join(ROOT, "backend", "services", "apple_health.py")).read()
    q = src[src.index("FROM oura_vo2_max"):][:200]
    check("the day's latest estimate is the one read", "timestamp DESC" in q, q)

    merged = ah.merge_days({"2026-11-03": {"sleep": {"value": 27000}}, "2026-11-02": {"steps": {"value": 9}}},
                           {"2026-11-03": {"vo2_max": {"value": 47.0}}, "2026-11-01": {"vo2_max": {"value": 46.0}}})
    check("VO2 max joins the day's other Oura metrics without replacing them",
          merged["2026-11-03"] == {"sleep": {"value": 27000}, "vo2_max": {"value": 47.0}}
          and merged["2026-11-02"] == {"steps": {"value": 9}}
          and merged["2026-11-01"] == {"vo2_max": {"value": 46.0}}, merged)

    class NoVo2Table(_FakeConn):
        rolled_back = False

        def execute(self, sql, params=None):
            if "oura_vo2_max" in sql:
                raise Exception('relation "oura_vo2_max" does not exist')
            return super().execute(sql, params)

        def rollback(self):
            self.rolled_back = True

    conn = NoVo2Table({"oura_daily_activity": [{"day": "2026-11-03", "steps": 9000, "active_calories": 400}]})
    rows = ah.load_summary(conn, 7, date(2026, 11, 3), date(2026, 11, 3))
    check("a database without the VO2 table still gets the rest of Oura",
          rows and rows[0]["steps"]["source"] == "oura" and rows[0]["vo2_max"] is None and conn.rolled_back, rows)


def test_summarize_drops_empty_days():
    rows = ah.summarize(["2026-10-09", "2026-10-08"],
                        {"2026-10-09": {"sleep": {"value": 1}}}, {}, {})
    check("only days with something", [r["day"] for r in rows] == ["2026-10-09"])


def test_daily_sample_value():
    t = NIGHT
    rows = [{"value": 50, "start_at": t, "source_bundle_id": "com.apple.health.x", "source_name": "Watch"},
            {"value": 70, "start_at": t, "source_bundle_id": "com.apple.health.x", "source_name": "Watch"},
            {"value": 10, "start_at": t, "source_bundle_id": "com.other", "source_name": "Other"}]
    v = ah.daily_sample_value("hrv_sdnn", rows)
    check("mean of Apple's own samples when there are any", v["value"] == 60.0 and v["sources"] == ["Watch"], v)
    rows = [{"value": 96.0, "start_at": t, "source_bundle_id": "com.withings.wiScaleNG", "source_name": "Health Mate"},
            {"value": 95.5, "start_at": t + timedelta(hours=3), "source_bundle_id": "com.withings.wiScaleNG",
             "source_name": "Health Mate"}]
    check("body mass: the day's last reading", ah.daily_sample_value("body_mass", rows)["value"] == 95.5)


def test_local_day():
    late = datetime(2026, 10, 9, 3, 30, tzinfo=UTC)
    check("11:30pm in New York is the 8th", ah.local_day(late, "America/New_York") == date(2026, 10, 8))
    check("an unknown zone falls back to UTC", ah.local_day(late, "Mars/Olympus") == date(2026, 10, 9))


# ─── Every statement names its person ────────────────────────────────────

SQL_FILES = ["backend/services/apple_health.py", "backend/routers/apple_health.py"]
OWNED = re.compile(r"\b(?:FROM|INTO|UPDATE)\s+(apple_health_\w+|oura_\w+|withings_\w+|\{t\})", re.I)


def test_every_statement_is_scoped():
    seen = 0
    for rel in SQL_FILES:
        tree = ast.parse(open(os.path.join(ROOT, rel)).read())
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "execute"):
                continue
            if not node.args:
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                sql = arg.value
            elif isinstance(arg, ast.JoinedStr):
                sql = "".join(v.value if isinstance(v, ast.Constant) else "{t}" for v in arg.values)
            else:
                continue
            if not OWNED.search(sql):
                continue
            seen += 1
            scoped = re.search(r"\buser_id\s*=\s*\?", sql) or re.search(r"INSERT\s+INTO\s+\w+\s*\(\s*user_id", sql, re.I)
            check(f"{rel}:{node.lineno} is scoped to user_id", bool(scoped), sql[:80])
    check("statements were found (not vacuous)", seen >= 15, seen)


def test_tables_are_registered():
    src = open(os.path.join(ROOT, "mcp_server", "dna_server.py")).read()
    owned = src[src.index("_SQL_OWNED_TABLES = {"):src.index("_SQL_PARENT_OWNED")]
    for t in ah.APPLE_TABLES:
        check(f"{t} is in _SQL_OWNED_TABLES", f'"{t}"' in owned)
    mig = open(os.path.join(ROOT, "backend", "migrations", "m177_apple_health.py")).read()
    for t in ah.APPLE_TABLES:
        check(f"{t} is created by m177", f"CREATE TABLE IF NOT EXISTS {t} (" in mig)


def test_account_export_and_deletion_cover_every_table():
    from backend.services import account_data as A
    for t in ah.APPLE_TABLES:
        check(f"{t} is erased by user_id (HUD-34)", t in A.BY_USER_ID)
    for t in ah.APPLE_DATA_TABLES:
        check(f"{t} is exported", t not in A.NOT_EXPORTED)
        check(f"{t} is described in the export", A.describe(t) != A.UNDESCRIBED)
    for t in ah.APPLE_DERIVED_TABLES:
        check(f"{t} is erased but not exported, with a reason", bool(A.NOT_EXPORTED.get(t)))
    src = open(os.path.join(ROOT, "backend", "services", "account_data.py")).read()
    check("account_data reads the service's list, not a copy",
          "from .apple_health import APPLE_DERIVED_TABLES, APPLE_TABLES" in src
          and '"apple_health_samples"' not in src.split("DICTIONARY = {")[0])


def test_old_apple_history_does_not_outvote_the_ring():
    from datetime import date, timedelta
    days = [(date(2026, 10, 9) - timedelta(days=i)).isoformat() for i in range(3 * 365)]   # newest first
    oura = {d: {"hrv": {"value": 50.0}} for d in days[:365]}
    apple = {d: {"hrv": {"value": 35.0}} for d in days}
    check("three years of Apple vs one of Oura: Oura for the window",
          ah.window_source("hrv", days, {"oura": oura, "apple_health": apple}) == "oura")
    only_old = {d: {"hrv": {"value": 35.0}} for d in days[200:]}
    check("nothing recent anywhere: the whole window counts",
          ah.window_source("hrv", days, {"oura": {}, "apple_health": only_old}) == "apple_health")


def test_no_health_values_leave_for_analytics():
    """The router and service never call analytics or email."""
    for rel in SQL_FILES:
        src = open(os.path.join(ROOT, rel)).read()
        check(f"{rel} imports no analytics or mail",
              not re.search(r"import .*\b(analytics|posthog|mail|outbox|funnel)\b|from \.+services\.(analytics|mail|funnel)", src))


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:  # a crash is a failure, not a skip
            import traceback
            traceback.print_exc()
            failures.append(f"{t.__name__} raised {type(e).__name__}: {e}")
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print(f"\n{len(tests)}/{len(tests)} passed")


if __name__ == "__main__":
    _run()
