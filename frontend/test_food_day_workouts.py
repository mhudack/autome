#!/usr/bin/env python3
"""The Food Log lists the day's workouts (HUD-476).

The section shows sessions, never plans, and only the day the page is on.
Oura's one-row-per-day walk opens the day's walks; every other row opens its
own session. The header says the calories are already in active burn, and
says it only when a session is listed. Rows carry no date there and keep it
on /workouts. With no list yet the section draws nothing, and a refresh
that fails keeps the list it had.

The component and its logic are TypeScript, so this bundles the real modules
with esbuild and runs them under node: the two functions directly, and the
section rendered to HTML from a seeded query cache. Two things are read from
the source instead, because rendering the whole Food Log needs the app: where
the page puts the section, and that /workouts uses the walking day both
pages now share.
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
SRC = FRONTEND / "src"
ESBUILD = FRONTEND / "node_modules" / ".bin" / "esbuild"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


DAY = "2026-11-14"


def row(id, source, name, **kw):
    """A /api/workouts/list row, every field the type has."""
    base = {"id": id, "source": source, "date": DAY, "start_time": None, "name": name,
            "duration_seconds": None, "activity_type": None, "calories": None, "distance": None,
            "exercise_count": None, "set_count": None, "total_volume": None, "intensity": None,
            "average_heart_rate": None, "max_heart_rate": None, "status": None}
    return {**base, **kw}


LIFT = row("41", "manual", "Upper body", status="completed", duration_seconds=3600, calories=412)
RIDE = row("a1b2", "oura", "cycling", activity_type="cycling", duration_seconds=2700, calories=305)
WALK = row(f"walking:{DAY}", "oura", "Walking (3)", activity_type="walking", duration_seconds=1800)
PLAN = row("42", "manual", "Planned legs", status="planned", exercise_count=5, set_count=15)
STALE = row("40", "manual", "Yesterday's lift", status="completed", date="2026-11-13")
STAMPED = row("7", "healthkit", "Morning swim", date=f"{DAY}T07:30:00")

ENTRY = """
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { DayWorkouts } from "./src/components/workouts/DayWorkouts"
import { WalkingDayModal } from "./src/components/workouts/WalkingDayModal"
import { WorkoutRow } from "./src/components/workouts/WorkoutRow"
import { daySessions, sessionTarget, openTarget } from "./src/components/workouts/daySessions"

const input = %s
const key = (day: string) => ["workouts", "list", 50, 0, "all", day, day, undefined, undefined]

function page(seed: (c: QueryClient) => void, node: any) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  seed(client)
  return renderToStaticMarkup(
    <QueryClientProvider client={client}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>)
}

// {failed: rows}: a list already cached whose refresh then failed. A failure
// with nothing cached can't be staged in a static render (the hook reports it
// as still loading); the component takes the same no-list branch for both.
const section = (rows: any) => page((c) => {
  const cached = rows && rows.failed ? rows.failed : rows
  if (cached) c.setQueryData(key(input.day), cached)
  if (rows && rows.failed) {
    c.getQueryCache().find({ queryKey: key(input.day) })!
      .setState({ status: "error", error: new Error("500"), fetchStatus: "idle" })
  }
}, <DayWorkouts date={input.day} />)

const opened = input.rows.map((w: any) => {
  const calls: any[] = []
  openTarget(sessionTarget(w), {
    walkingDay: (day: string) => calls.push(["walkingDay", day]),
    session: (s: any) => calls.push(["session", s]),
  })
  return calls
})

process.stdout.write(JSON.stringify({
  sessions: input.lists.map(([rows, day]: [any, string]) => daySessions(rows, day).map((w: any) => w.id)),
  targets: input.rows.map((w: any) => sessionTarget(w)),
  opened,
  html: input.sections.map(section),
  rowDated: page(() => {}, <WorkoutRow workout={input.lift} onClick={() => {}} />),
  rowUndated: page(() => {}, <WorkoutRow workout={input.lift} hideDate onClick={() => {}} />),
  walkingLoading: page(() => {}, <WalkingDayModal day={input.day} onClose={() => {}} />),
  walkingLoaded: page((c) => {
    c.setQueryData(["workouts", "oura-walking", input.day], input.walkingDay)
  }, <WalkingDayModal day={input.day} onClose={() => {}} />),
}))
"""


def run(payload):
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "day.cjs"
        # stdin, so imports resolve from frontend/ (its node_modules and src).
        b = subprocess.run([str(ESBUILD), "--bundle", "--format=cjs", "--platform=node", "--jsx=automatic",
                            "--loader=tsx", "--log-level=error", '--define:import.meta.env={"MODE":"test"}',
                            f"--outfile={out}"], input=ENTRY % json.dumps(payload),
                           text=True, capture_output=True, cwd=FRONTEND)
        if b.returncode != 0:
            raise AssertionError(f"esbuild failed: {b.stderr[:1500]}")
        res = subprocess.run(["node", str(out)], capture_output=True, text=True)
        if res.returncode != 0:
            raise AssertionError(f"node failed: {res.stderr[:1500]}")
    return json.loads(res.stdout)


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&amp;", "&").strip()


def main():
    if not ESBUILD.exists():
        # A missing prerequisite is a failure, except under ./scripts/test.sh
        # (CLAUDE.md, "Run the whole suite").
        print("needs frontend/node_modules (npm ci)")
        import os
        return 0 if os.environ.get("FULLDNA_TEST_SUITE") == "1" else 1

    out = run({
        "day": DAY,
        "lift": LIFT,
        "lists": [[[LIFT, RIDE, WALK, PLAN, STALE, STAMPED], DAY], [None, DAY], [[PLAN], DAY]],
        "rows": [LIFT, RIDE, WALK, row(9, "strong", "Squat day"), row(f"walking:{DAY}", "manual", "Walk")],
        "sections": [[LIFT, RIDE, WALK, PLAN], [PLAN], [], None, {"failed": [LIFT]}],
        "walkingDay": {
            "day": DAY,
            "totals": {"sessions": 2, "duration_seconds": 3600, "calories": 280, "distance": 4500},
            "sessions": [
                {"id": "w1", "start_datetime": f"{DAY}T08:15:00Z", "duration": 1800, "calories": 140, "distance": 2200},
                {"id": "w2", "start_datetime": f"{DAY}T17:30:00Z", "duration": 1800, "calories": 140, "distance": 2300},
            ],
        },
    })

    # ---- which rows, and what a row opens ---------------------------------
    ids = out["sessions"][0]
    check("the day's sessions are listed in the order sent", ids == ["41", "a1b2", f"walking:{DAY}", "7"], ids)
    check("a plan is not listed", "42" not in ids)
    check("another day's session is not listed", "40" not in ids)
    check("a date carrying a time still counts as its day", "7" in ids)
    check("no response lists nothing", out["sessions"][1] == [])
    check("a day with only a plan lists nothing", out["sessions"][2] == [])

    t = out["targets"]
    check("a manual session opens itself", t[0] == {"kind": "session", "id": "41", "source": "manual"}, t[0])
    check("an Oura session opens itself", t[1] == {"kind": "session", "id": "a1b2", "source": "oura"}, t[1])
    check("Oura's walking row opens the day's walks", t[2] == {"kind": "walking-day", "day": DAY}, t[2])
    check("a numeric id is sent on as a string", t[3] == {"kind": "session", "id": "9", "source": "strong"}, t[3])
    check("only an Oura row is a walking day", t[4]["kind"] == "session", t[4])

    o = out["opened"]
    check("opening a session selects it for the detail sheet, and nothing else",
          o[0] == [["session", {"id": "41", "source": "manual"}]], o[0])
    check("opening the walking row asks for that day's walks, and nothing else",
          o[2] == [["walkingDay", DAY]], o[2])

    # ---- the section, rendered ---------------------------------------------
    full, plan_only, empty, pending, failed_refresh = out["html"]
    ft = text(full)
    check("a day with three sessions and a plan draws three rows", full.count("<button") == 3, full.count("<button"))
    check("the manual session is named", "Upper body" in ft, ft)
    check("the Oura session reads as its activity", "Cycling" in ft, ft)
    check("the walking row keeps the name the server gave it", "Walking (3)" in ft, ft)
    check("the plan is not drawn", "Planned legs" not in ft, ft)
    check("calories are on the row", "412 kcal" in ft and "305 kcal" in ft, ft)
    check("the header says the calories are already in active burn", "Included in active burn" in ft, ft)
    check("the title links to /workouts", re.search(r'<a[^>]*href="/workouts"[^>]*>Workouts</a>', full) is not None)
    check("rows carry no date on the Food Log", "Nov 14" not in ft, ft)

    for name, html in (("a day with only a plan", plan_only), ("a day with nothing", empty)):
        tt = text(html)
        check(f"{name} says no workouts logged", "No workouts logged" in tt, tt)
        check(f"{name} draws no rows", "<button" not in html)
        check(f"{name} makes no claim about active burn", "Included in active burn" not in tt, tt)

    check("no list yet draws nothing", pending == "", pending[:80])
    check("a refresh that fails keeps the list it had",
          "Upper body" in text(failed_refresh) and failed_refresh.count("<button") == 1, text(failed_refresh))

    check("a row keeps its date unless told otherwise", "Nov 14, 2026" in text(out["rowDated"]), text(out["rowDated"]))
    check("hideDate drops it", "Nov 14" not in text(out["rowUndated"]), text(out["rowUndated"]))

    # ---- shared WalkingDayModal (native <dialog> via ModalDialog) ----------
    wl_load = out["walkingLoading"]
    wl_full = out["walkingLoaded"]
    wl_text = text(wl_full)
    check("WalkingDayModal uses native <dialog> via ModalDialog",
          "<dialog" in wl_load and "<dialog" in wl_full and 'aria-label="Walking — Sat, Nov 14, 2026"' in wl_full,
          wl_full[:240])
    check("WalkingDayModal close button has type=button and aria-label",
          'type="button"' in wl_full and 'aria-label="Close"' in wl_full, wl_full[:300])
    check("WalkingDayModal renders session count, totals, and per-session rows",
          "2 sessions" in wl_text and "Total time" in wl_text and "280" in wl_text
          and "4.50" in wl_text and wl_text.count("140 kcal") == 2, wl_text)

    # ---- read from the source ----------------------------------------------
    food = (SRC / "pages" / "Food.tsx").read_text()
    meals = food.find("MEAL_ORDER.map((meal) => (")
    section = food.find("{!newcomer && <DayWorkouts date={date} />}")
    imported = food.find("<ImportedNutrition")
    check("the Food Log draws the section for its day, once there is food to show", section != -1)
    check("below the meals and above imported nutrition", -1 < meals < section < imported, (meals, section, imported))

    comp = (SRC / "components" / "workouts" / "DayWorkouts.tsx").read_text()
    check("a tap goes through openTarget", "openTarget(target, {" in comp)
    check("the section can show both things a row opens",
          "<WorkoutDetailSheet" in comp and "<WalkingDayModal" in comp)

    page = (SRC / "pages" / "Workouts.tsx").read_text()
    check("/workouts opens the shared walking day",
          "from '../components/workouts/WalkingDayModal'" in page
          and "<WalkingDayModal day={walkingDay}" in page
          and "function WalkingDayModal" not in page)

    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


def _run():
    sys.exit(main())


if __name__ == "__main__":
    _run()
