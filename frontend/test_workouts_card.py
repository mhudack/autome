#!/usr/bin/env python3
"""The dashboard workouts card picks the right face (HUD-135, HUD-141, Option 2 Brief).

Spec criterion 15: a failed /api/workouts/home shows "Couldn't load
workouts." and Retry, never a slab of zeros. A failed *background* refetch
with data already cached keeps showing that data. Criterion 16: the empty
state offers "Connect Oura" only when the server says Oura is not connected
(`oura_connected === false`); true or unknown offers nothing.

Also the estimate's error wording: a network failure or a code-less 5xx says
the server couldn't be reached, not that the text couldn't be read.

HUD-141's trend bands (upgraded to calm synced native SVGs): 12 Monday-aligned
weeks, the same rows in both bands, a week without strength is a gap and an
Oura-only week a stub, zone 2 that couldn't be read leaves its band out, and
the band labels and hover readouts. Plus Option 2 Training Brief Snapshot
helpers: 90d lift tone deadband, signed percentage formatting, hard-set band
helpers, and top gap selection.

The logic is TypeScript, so this bundles the real module with esbuild and
runs it under node rather than testing a Python copy of it.
"""

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "frontend", "src", "components", "dashboard", "workoutsCardState.ts")
ESBUILD = os.path.join(ROOT, "frontend", "node_modules", ".bin", "esbuild")

failures = []
checked = []


def check(name, cond, detail=""):
    checked.append(name)
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


DRIVER = """
import { workoutsCardState, estimateErrorText } from %s
import { ApiRequestError } from %s
import * as mod from %s
const input = JSON.parse(process.argv[2])
const states = input.states.map((c: any) => workoutsCardState(c))
const errors = input.errors.map((e: any) =>
  estimateErrorText(e === 'network' ? new TypeError('Failed to fetch')
    : new ApiRequestError(e.status, e.code ?? null, e.detail ?? null)))
const calls = input.calls.map(([fn, args]: [string, any[]]) => (mod as any)[fn](...args))
console.log(JSON.stringify({ states, errors, calls }))
"""


def run(states, errors, calls):
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "driver.ts")
        api = os.path.join(ROOT, "frontend", "src", "lib", "api.ts")
        with open(mod, "w") as fh:
            fh.write(DRIVER % (json.dumps(SRC[:-3]), json.dumps(api[:-3]), json.dumps(SRC[:-3])))
        built = os.path.join(tmp, "driver.js")
        r = subprocess.run([ESBUILD, mod, "--bundle", "--platform=node",
                            "--format=cjs", f"--outfile={built}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-400:]}")
        out = subprocess.run(["node", built, json.dumps({"states": states, "errors": errors, "calls": calls})],
                             capture_output=True, text=True)
        if out.returncode != 0:
            raise AssertionError(f"node failed: {out.stderr[-400:]}")
        return json.loads(out.stdout)


HOME = {"has_any": True, "active": None, "oura_connected": True,
        "today": {"sessions": [], "minutes": 0, "hard_sets": 0}}


def main():
    if not os.path.exists(ESBUILD):
        # A missing prerequisite is a failure, except under ./scripts/test.sh
        # (CLAUDE.md, "Run the whole suite").
        print("needs frontend/node_modules (npm ci)")
        return 0 if os.environ.get("FULLDNA_TEST_SUITE") == "1" else 1

    states = [
        {"isLoading": True, "isError": False, "data": None},                 # 0
        {"isLoading": False, "isError": True, "data": None},                 # 1
        {"isLoading": False, "isError": True, "data": HOME},                 # 2
        {"isLoading": False, "isError": False, "data": HOME},                # 3
        {"isLoading": False, "isError": False,                               # 4
         "data": {**HOME, "has_any": False, "oura_connected": False}},
        {"isLoading": False, "isError": False,                               # 5
         "data": {**HOME, "has_any": False, "oura_connected": True}},
        {"isLoading": False, "isError": False,                               # 6
         "data": {**HOME, "has_any": False, "oura_connected": None}},
        {"isLoading": False, "isError": False,                               # 7
         "data": {**HOME, "has_any": False, "active": {"id": 1}}},
        {"isLoading": False, "isError": False,                               # 8
         "data": {**HOME, "has_any": None}},
    ]
    errors = [
        "network",                                                           # 0
        {"status": 502},                                                     # 1
        {"status": 422, "code": "unreadable",                                # 2
         "detail": "Couldn't read a workout from that."},
        {"status": 409, "code": "claude_not_connected", "detail": "Connect Claude first."},  # 3
        {"status": 502, "code": "claude_failed", "detail": "AI estimation failed."},          # 4
        {"status": 413},                                                     # 5
    ]
    calls, names = [], {}

    def call(name, fn, *args):
        names[name] = len(calls)
        calls.append([fn, list(args)])

    # 2026-10-11 is a Sunday; 10-12 a Monday.
    call("mi_sun", "mondayIndex", "2026-10-11")
    call("mi_mon", "mondayIndex", "2026-10-12")
    call("starts", "weekStarts", "2026-10-11")
    call("starts_mon", "weekStarts", "2026-10-12")

    # Shaped as docs/plans/hud-141-api.md.
    weeks = [{"week_start": w, "zone2_minutes": 40 * (i % 3), "zone2_goal_met": False,
              "strength_sessions": 0, "tonnage_kg": None}
             for i, w in enumerate(["2026-07-20", "2026-07-27", "2026-08-03", "2026-08-10",
                                    "2026-08-17", "2026-08-24", "2026-08-31", "2026-09-07",
                                    "2026-09-14", "2026-09-21", "2026-09-28", "2026-10-05"])]
    weeks[0] = {**weeks[0], "strength_sessions": 2, "tonnage_kg": 8420.4}   # tonnage
    weeks[2] = {**weeks[2], "strength_sessions": 1, "tonnage_kg": None}     # Oura-only
    weeks[3] = {**weeks[3], "strength_sessions": 1, "tonnage_kg": 0}        # bodyweight
    weeks[5] = {**weeks[5], "zone2_minutes": 185, "zone2_goal_met": True}
    weeks[11] = {**weeks[11], "strength_sessions": 1, "tonnage_kg": 500}
    weeks[6] = {**weeks[6], "strength_sessions": 1, "tonnage_kg": None, "hard_sets": 3}  # timed only
    weeks[7] = {**weeks[7], "strength_sessions": 1, "tonnage_kg": 8420, "hard_sets": 14}
    call("rows", "trendRows", "2026-10-11", weeks)
    call("rows_noweeks", "trendRows", "2026-10-11", None)
    call("rows_badweeks", "trendRows", "2026-10-11", [{"week_start": None}, {"week_start": "nope"}])
    zero_z2 = [{**w, "zone2_minutes": 0} for w in weeks]
    call("rows_zero_z2", "trendRows", "2026-10-11", zero_z2)
    null_z2 = [{**w, "zone2_minutes": None, "zone2_goal_met": None} for w in weeks]
    call("rows_null_z2", "trendRows", "2026-10-11", null_z2)
    z2_only = [{**w, "strength_sessions": 0, "tonnage_kg": None} for w in weeks]
    call("rows_z2_only", "trendRows", "2026-10-11", z2_only)

    call("meta_none", "strengthMeta", None)
    call("meta_neg", "strengthMeta", -1)
    call("meta_0", "strengthMeta", 0)
    call("meta_1", "strengthMeta", 1)
    call("meta_3", "strengthMeta", 3)
    call("frame_0", "sessionsFrame", 0)
    call("frame_1", "sessionsFrame", 1)
    call("frame_4", "sessionsFrame", 4)
    call("clock", "ongoingClock", "2026-10-11T06:00:00Z", "Europe/London")
    call("clock_pm", "ongoingClock", "2026-10-11T17:05:00Z", "Europe/London")
    call("clock_null", "ongoingClock", None)
    call("clock_bad", "ongoingClock", "not a time")

    # Option 2 Training Brief helpers
    call("tone_up", "liftTone", 4.2)
    call("tone_flat", "liftTone", 2.9)
    call("tone_down", "liftTone", -3.0)
    call("tone_null", "liftTone", None)
    call("pct_pos", "formatSignedPct", 4.24)
    call("pct_neg", "formatSignedPct", -2.9)
    call("pct_zero", "formatSignedPct", -0.02)
    sample_brief = {
        "muscle_balance": [
            {"key": "posterior", "label": "Posterior chain (glutes/hams)", "weekly_sets": 4, "total_sets_28d": 16, "target_low": 8, "status": "low"},
            {"key": "pull", "label": "Pull (back/biceps)", "weekly_sets": 6, "total_sets_28d": 24, "target_low": 10, "status": "low"},
            {"key": "push", "label": "Push (chest/shoulders)", "weekly_sets": 12, "total_sets_28d": 48, "target_low": 10, "status": "ok"},
        ],
        "cardio_zones": {"available": True, "vigorous_minutes_28d": 0, "days_since_vigorous": 34},
        "lifts": [{"exercise_name": "Bench Press", "display_name": "Bench Press", "delta_90d_pct": -5.1, "plateau": False}],
    }
    call("gaps_both", "dashboardBriefGaps", sample_brief, True)
    call("gaps_no_cardio", "dashboardBriefGaps", sample_brief, False)
    call("gaps_lift_only", "dashboardBriefGaps", {
        "muscle_balance": [],
        "cardio_zones": {"available": True, "vigorous_minutes_28d": 25, "days_since_vigorous": 2},
        "lifts": [{"exercise_name": "Bench Press", "display_name": "Bench Press", "delta_90d_pct": -5.1, "plateau": False}],
    }, True)
    call("gaps_clean", "dashboardBriefGaps", {
        "muscle_balance": [{"key": "push", "label": "Push", "weekly_sets": 12, "total_sets_28d": 48, "target_low": 10, "status": "ok"}],
        "cardio_zones": {"available": True, "vigorous_minutes_28d": 25, "days_since_vigorous": 2},
        "lifts": [{"exercise_name": "Squat", "display_name": "Squat", "delta_90d_pct": 4.0, "plateau": False}],
    }, True)

    got = run(states, errors, calls)
    s, e = got["states"], got["errors"]
    c = {k: got["calls"][i] for k, i in names.items()}

    print("\ntest_loading")
    check("loading before anything arrives", s[0] == {"kind": "loading"}, s[0])

    print("\ntest_error_is_not_zeros (criterion 15)")
    check("error with no data shows the error", s[1] == {"kind": "error"}, s[1])
    check("error with cached data keeps the data", s[2] == {"kind": "data"}, s[2])
    check("loaded data shows the data", s[3] == {"kind": "data"}, s[3])

    print("\ntest_empty_and_connect_oura (criterion 16)")
    check("empty, Oura not connected: Connect Oura", s[4] == {"kind": "empty", "connectOura": True}, s[4])
    check("empty, Oura connected: no Connect Oura", s[5] == {"kind": "empty", "connectOura": False}, s[5])
    check("empty, Oura unknown: no Connect Oura", s[6] == {"kind": "empty", "connectOura": False}, s[6])
    check("a live session is not empty", s[7] == {"kind": "data"}, s[7])
    check("has_any unknown is not empty", s[8] == {"kind": "data"}, s[8])

    print("\ntest_estimate_error_wording")
    reach = "Couldn't reach the server. Try again."
    parse = "Couldn't read a workout from that."
    check("no response: couldn't reach", e[0] == reach, e[0])
    check("5xx without a code: couldn't reach", e[1] == reach, e[1])
    check("unreadable: couldn't read", e[2] == parse, e[2])
    check("no Claude: the server's sentence", e[3] == "Connect Claude first.", e[3])
    check("claude_failed: the server's sentence", e[4] == "AI estimation failed.", e[4])
    check("413: couldn't read", e[5] == parse, e[5])

    print("\ntest_twelve_monday_weeks (HUD-141)")
    check("Sunday is index 6", c["mi_sun"] == 6, c["mi_sun"])
    check("Monday is index 0", c["mi_mon"] == 0, c["mi_mon"])
    st = c["starts"]
    check("12 weeks", len(st) == 12, st)
    check("oldest week is Jul 20", st[0] == "2026-07-20", st[0])
    check("this week is Oct 5", st[-1] == "2026-10-05", st[-1])
    check("a Monday starts its own week", c["starts_mon"][-1] == "2026-10-12", c["starts_mon"][-1])

    print("\ntest_trend_rows (HUD-141)")
    r = c["rows"]
    check("12 rows from /home's weeks", [x["date"] for x in r] == [w["week_start"] for w in weeks])
    check("only the last row is current", [x["current"] for x in r] == [False] * 11 + [True])
    check("tonnage rounded", r[0]["tonnage"] == 8420 and r[0]["strength"] == 8420, r[0])
    check("a week without strength is a gap, not 0",
          r[1]["strength"] is None and not r[1]["stub"], r[1])
    check("an Oura-only strength week is a stub",
          r[2]["stub"] and r[2]["strength"] == 0 and r[2]["tonnage"] is None, r[2])
    check("zone 2 joined by week", r[1]["z2"] == 40 and r[2]["z2"] == 80, (r[1], r[2]))
    check("the server's goal verdict is kept", r[5]["z2met"] is True and r[4]["z2met"] is False, (r[4], r[5]))
    check("bodyweight sets: 0 kg, drawn as a stub", r[3]["tonnage"] == 0 and r[3]["stub"]
          and r[3]["strength"] == 0, r[3])
    check("unread zone 2 is null, not 0", c["rows_null_z2"][1]["z2"] is None
          and c["rows_null_z2"][1]["z2met"] is None, c["rows_null_z2"][1])
    check("no /home weeks: 12 rows from today",
          [x["date"] for x in c["rows_noweeks"]] == st, c["rows_noweeks"])
    check("malformed weeks fall back to today's",
          [x["date"] for x in c["rows_badweeks"]] == st)

    print("\ntest_band_visibility (HUD-141)")
    calls2 = [["showZone2", [c["rows"]]], ["showStrength", [c["rows"]]],
              ["showZone2", [c["rows_zero_z2"]]], ["showZone2", [c["rows_null_z2"]]],
              ["showStrength", [c["rows_z2_only"]]], ["showZone2", [c["rows_z2_only"]]],
              ["strengthMax", [c["rows"]]], ["strengthMax", [c["rows_noweeks"]]],
              ["strengthTip", [r[0]]], ["strengthTip", [r[1]]], ["strengthTip", [r[2]]],
              ["strengthTip", [r[11]]], ["strengthTip", [{**r[2], "sessions": 2}]],
              ["strengthTip", [{**r[1], "current": True}]], ["strengthTip", [r[3]]],
              ["strengthTip", [r[6]]], ["strengthTip", [r[7]]],
              ["strengthTip", [{**r[3], "hardSets": 6}]], ["strengthTip", [{**r[7], "hardSets": 1}]],
              ["strengthTip", [{**r[2], "hardSets": 0}]],
              ["showZone2", [c["rows_noweeks"]]], ["showStrength", [c["rows_noweeks"]]],
              ["showHardSets", [c["rows"]]], ["hardSetsMax", [c["rows"]]], ["hardSetsAvg", [c["rows"]]]]
    v = run([], [], calls2)["calls"]
    check("zone 2 drawn with minutes", v[0] is True, v[0])
    check("strength drawn with a session", v[1] is True, v[1])
    check("zone 2 omitted when every week is 0", v[2] is False, v[2])
    check("zone 2 omitted when it couldn't be read", v[3] is False, v[3])
    check("strength omitted with no session", v[4] is False, v[4])
    check("zone 2 shows without strength", v[5] is True, v[5])
    check("y max is the peak above the floor", v[6] == 8420, v[6])
    check("y max floors at 1,000 kg", v[7] == 1000, v[7])
    check("tooltip: tonnage and sessions, en-US", v[8] == "8,420 kg · 2 sessions", v[8])
    check("tooltip: gap", v[9] == "No strength", v[9])
    check("tooltip: stub", v[10] == "1 session, no sets logged", v[10])
    check("tooltip: current week says so far", v[11] == "500 kg · 1 session · so far", v[11])
    check("tooltip: stub, plural", v[12] == "2 sessions, no sets logged", v[12])
    check("tooltip: current gap says so far", v[13] == "No strength · so far", v[13])
    check("tooltip: bodyweight week", v[14] == "1 session, bodyweight", v[14])
    check("tooltip: timed sets only", v[15] == "1 session, no weighted sets · 3 hard sets", v[15])
    check("tooltip: hard sets with tonnage", v[16] == "8,420 kg · 1 session · 14 hard sets", v[16])
    check("tooltip: bodyweight with hard sets", v[17] == "1 session, bodyweight · 6 hard sets", v[17])
    check("tooltip: one hard set", v[18] == "8,420 kg · 1 session · 1 hard set", v[18])
    check("tooltip: zero hard sets is no sets logged", v[19] == "1 session, no sets logged", v[19])
    check("no weeks from /home: neither band", v[20] is False and v[21] is False, (v[20], v[21]))
    check("hard sets absent: null, not 0", c["rows"][2]["hardSets"] is None
          and c["rows"][6]["hardSets"] == 3, (c["rows"][2], c["rows"][6]))
    check("hard sets band visibility and peak/avg", v[22] is True and v[23] == 14 and v[24] == 8.5, v[22:25])

    print("\ntest_training_brief_snapshot")
    check("liftTone ±3% deadband",
          c["tone_up"] == "good" and c["tone_flat"] == "neutral" and c["tone_down"] == "bad" and c["tone_null"] == "neutral",
          (c["tone_up"], c["tone_flat"], c["tone_down"], c["tone_null"]))
    check("signed pct uses real minus and unsigned zero",
          c["pct_pos"] == "+4.2%" and c["pct_neg"] == "−2.9%" and c["pct_zero"] == "0.0%",
          (c["pct_pos"], c["pct_neg"], c["pct_zero"]))
    check("gaps pair 1 muscle + 1 cardio when both exist",
          [g["id"] for g in c["gaps_both"]] == ["gap-posterior", "gap-z5"]
          and "Posterior chain at 4 / 8 sets/wk" in c["gaps_both"][0]["text"]
          and "34 days" in c["gaps_both"][1]["text"],
          c["gaps_both"])
    check("gaps take top 2 muscle groups when no cardio history",
          [g["id"] for g in c["gaps_no_cardio"]] == ["gap-posterior", "gap-pull"],
          c["gaps_no_cardio"])
    check("gaps surface declining key lift when balance & cardio are ok",
          [g["id"] for g in c["gaps_lift_only"]] == ["gap-lift-Bench Press"],
          c["gaps_lift_only"])
    check("no gaps when balance, cardio, and lifts are healthy",
          c["gaps_clean"] == [], c["gaps_clean"])

    print("\ntest_labels (HUD-141)")
    check("no last strength: kg lifted", c["meta_none"] == "kg lifted", c["meta_none"])
    check("negative days: kg lifted", c["meta_neg"] == "kg lifted", c["meta_neg"])
    check("today", c["meta_0"] == "kg lifted · last today", c["meta_0"])
    check("yesterday", c["meta_1"] == "kg lifted · last yesterday", c["meta_1"])
    check("3 days", c["meta_3"] == "kg lifted · last 3 days ago", c["meta_3"])
    check("0 sessions this week", c["frame_0"] == " sessions this week", c["frame_0"])
    check("1 session this week", c["frame_1"] == " session this week", c["frame_1"])
    check("4 sessions this week", c["frame_4"] == " sessions this week", c["frame_4"])
    check("ongoing start, 24h local", c["clock"] == "07:00", c["clock"])
    check("ongoing start, afternoon is 18:05", c["clock_pm"] == "18:05", c["clock_pm"])
    check("no start time: nothing", c["clock_null"] == "", c["clock_null"])
    check("bad start time: nothing", c["clock_bad"] == "", c["clock_bad"])

    print("\ntest_card_source (HUD-141 + Option 2)")
    src = os.path.join(ROOT, "frontend", "src")
    read = lambda *p: open(os.path.join(src, *p)).read()
    card = read("components", "dashboard", "WorkoutsCard.tsx")
    dash = read("pages", "Dashboard.tsx")
    add = read("components", "common", "CardAddButton.tsx")
    dash_dir = os.path.join(src, "components", "dashboard")
    in_dash_dir = "".join(open(os.path.join(dash_dir, f)).read()
                          for f in os.listdir(dash_dir) if f.endswith((".ts", ".tsx")))
    check("Zone2Panel is off the dashboard page", "Zone2Panel" not in dash)
    check("Zone2Panel is not in components/dashboard", "Zone2Panel" not in in_dash_dir)
    for name in ("MetricSlab", "WorkoutSessionPill", "EmptyState }", "<EmptyState", "WorkoutRow"):
        check(f"no {name} in the card", name not in card)
    check("workouts card uses CardAddButton", '<CardAddButton label="New workout"' in card)
    check("food card uses CardAddButton", '<CardAddButton label="Add food"' in dash)
    check("the plus is drawn in one place",
          dash.count("M12 4v16m8-8H4") == 0 and card.count("M12 4v16m8-8H4") == 0)
    check("CardAddButton is a button with a label",
          'type="button"' in add and "aria-label={label}" in add)
    check("CardAddButton has a 44px touch target", "after:-inset-2" in add)
    bands = read("components", "dashboard", "WorkoutTrendBands.tsx")
    kit = read("components", "charts", "colors.ts")
    check("calm SVG bands measure width and reserve 16px axis",
          "useMeasuredWidth(" in bands and "const AXIS_H = 16" in bands and "recharts" not in bands)
    check("goal key is a dashed line, not '--'", "<GoalKey />" in bands and "-- {" not in bands)
    check("strength label is one string at every width", "sm:hidden" not in bands)
    check("weekly hover readouts head with the week", bands.count("weekOf(hovered.date)") == 2
          and "return `Week of ${fmtDay(v)}`" in kit)
    check("zone 2 readout names the unit", "% of {zone2.goal} min" in bands)
    # HUD-361: the goal is Zone 2+, with no upper bound anywhere it is shown.
    panel = read("components", "charts", "Zone2Panel.tsx")
    row = read("components", "workouts", "WorkoutRow.tsx")
    check("zone 2+ labels", 'title="Zone 2+"' in bands and 'title="Zone 2+"' in panel
          and "min in zone 2+" in bands and "min Z2+`" in row)
    check("zone 2+ shows a floor, not a band", "}+ bpm" in bands and "}+ bpm" in panel
          and "maxBpm}" not in bands and "max_bpm}" not in panel)
    check("headline figure holds 28px at every width", "leading-7 sm:leading-7" in card)
    check("card wires Fitness Brief without header subtitle or view toggle",
          "useFitnessBrief()" in card and "Open full brief" in card
          and "· Fitness Brief" not in card and "12w trends" not in card)

    total = len(checked)
    print(f"\n{total - len(failures)}/{total} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
