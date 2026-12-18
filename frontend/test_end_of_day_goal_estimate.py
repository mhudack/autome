#!/usr/bin/env python3
"""HUD-458: the End of Day Goal Estimate replaces "Planned Burn".

Renders the real CalorieMeter and the EnergyBalance ledger (react-dom/server,
through the esbuild vite ships, with the data hooks stubbed) and checks today
in deficit mode, every fallback, and that the old prop is gone. All figures
here are synthetic.

`python frontend/test_end_of_day_goal_estimate.py`.
"""
import json
import re
import subprocess
import sys
import tempfile
from html import unescape
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"
failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {str(detail)[:400]}'}")
    if not cond:
        failures.append(name)


ENTRY = """
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CalorieMeter } from './src/components/common/CalorieMeter'
import { EnergyBalance } from './src/components/EnergyBalance'
const meters = __METERS__
const ledgers = __LEDGERS__
console.log(JSON.stringify({
  meters: meters.map((p) => renderToStaticMarkup(h(CalorieMeter, p))),
  ledgers: ledgers.map((d) => {
    globalThis.__energy = d
    return renderToStaticMarkup(h(EnergyBalance, { date: '2026-11-08' }))
  }),
}))
"""

BUILD = """
const esbuild = require(process.argv[2])
const [cwd, entry, out] = process.argv.slice(3)
const stubs = {
  useFood: 'export const useEnergyBalance = () => ({ data: globalThis.__energy, isLoading: false, isError: false })',
  useUnits: "export const useUnits = () => ({ body_weight: 'kg' })",
}
esbuild.build({
  stdin: { contents: entry, resolveDir: cwd, loader: 'tsx' },
  bundle: true, format: 'cjs', platform: 'node', jsx: 'automatic', logLevel: 'error', outfile: out,
  plugins: [{
    name: 'stub-hooks',
    setup(b) {
      b.onResolve({ filter: /hooks\\/(useFood|useUnits)$/ }, (a) => ({ path: a.path.split('/').pop(), namespace: 'stub' }))
      b.onLoad({ filter: /.*/, namespace: 'stub' }, (a) => ({ contents: stubs[a.path], loader: 'ts' }))
    },
  }],
}).catch(() => process.exit(1))
"""


def render(meters, ledgers):
    esbuild = FRONTEND / "node_modules/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    entry = ENTRY.replace("__METERS__", json.dumps(meters)).replace("__LEDGERS__", json.dumps(ledgers))
    with tempfile.TemporaryDirectory() as d:
        script, entry_file, out = Path(d) / "build.cjs", Path(d) / "entry.tsx", Path(d) / "out.cjs"
        script.write_text(BUILD.replace("process.argv.slice(3)", "[process.argv[3], require('fs').readFileSync(process.argv[4], 'utf8'), process.argv[5]]"))
        entry_file.write_text(entry)
        subprocess.run(["node", str(script), str(esbuild), str(FRONTEND), str(entry_file), str(out)], check=True)
        return json.loads(subprocess.run(["node", str(out)], check=True, capture_output=True, text=True, cwd=FRONTEND).stdout)


def text(html):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html.replace("<!-- -->", "")))).strip()


# The estimate's label has a phone form and a desktop form (HUD-479), both in
# the markup and one hidden by CSS. These drop the form the width wouldn't show.
def desktop(html):
    return re.sub(r'<span class="sm:hidden">[^<]*</span>', "", html)


def phone(html):
    return re.sub(r'<span class="hidden sm:inline">[^<]*</span>', "", html)


def aside_classes(html):
    m = re.search(r'<span data-meter-aside="true" class="([^"]*)"', html)
    return set(m.group(1).split()) if m else set()


def energy(goal=None, burn=None, intake=None):
    g = {"mode": "deficit", "base_goal": 2100, "calorie_deficit": 700, "adjusted_calorie_goal": 1500,
         "floored": False, "min_deficit_goal": 1200, "planning_burn": 2200, "typical_burn": None,
         "burn_basis": "so_far", "typical_days": 0, "end_of_day_goal_estimate": None,
         "end_of_day_burn_estimate": None}
    g.update(goal or {})
    b = {"total_calories": 2200, "active_calories": 300, "resting_calories": 1900, "source": "oura"}
    b.update(burn or {})
    return {"body": {"lean_mass_kg": None, "weight_kg": None, "fat_ratio": None, "measured_on": None},
            "bmr": {"value": None, "formula": "x", "oura_implied_resting": None},
            "burn": b, "goal": g,
            "intake": {"calories": 900, "entries": 2, "remaining": 600, "net_vs_burn": -1300, **(intake or {})},
            "workouts": []}


def target(html):
    t = text(html)
    return t[t.index("Target"):t.index("Intake")]


NOTE = "Resting + active so far + typical active still to come"
EST = {"endOfDayGoalEstimate": 2450, "activeCalories": 612}
METERS = [
    {"calories": 1840, "goal": 2200, "burn": 2900, **EST},                                     # 0 today, deficit
    {"calories": 1840, "goal": 2200, "burn": 2900, "aside": "Target −700 kcal · 7-day avg −512", **EST},  # 1 dashboard
    {"calories": 1840, "goal": 2200, "burn": 2900, "endOfDayGoalEstimate": 2450, "activeCalories": None},  # 2 no active
    {"calories": 1840, "goal": 2200, "burn": 2900},                                            # 3 no estimate
    {"calories": 1840, "goal": 2200, "burn": 2900, "endOfDayGoalEstimate": None, "activeCalories": 612},  # 4 null estimate
    {"calories": 1840, "goal": 2200, "burn": 2900, "aside": "Target −700 kcal · 7-day avg −512"},  # 5 dashboard, no estimate
    {"calories": 1840, "goal": 2200, "burn": None},                                            # 6 no burn
    {"calories": 3000, "goal": 2200, "burn": 2900, **EST},                                     # 7 ate past burn: tick inside
    {"calories": 3000, "goal": 2200, "burn": 2900},                                            # 8 same, no estimate
    {"calories": 1840, "goal": 2200, "burn": 2900, "goalFromBurnSoFar": True},                 # 9 today, no estimate
    {"calories": 2500, "goal": 2200, "burn": 2900, "goalFromBurnSoFar": True},                 # 10 over the goal
    {"calories": 3000, "goal": 2200, "burn": 2900, "goalFromBurnSoFar": True},                 # 11 over the burn
    {"calories": 2500, "goal": 2200, "burn": 2900},                                            # 12 past day, over goal
    {"calories": 1840, "goal": 2200, "burn": 2900, "goalFromBurnSoFar": True, **EST},          # 13 estimate wins
    {"calories": 1840, "goal": 2200, "burn": None, **EST},                                     # 14 estimate, no burn yet
    {"calories": 1840, "goal": 2200, "burn": 0, **EST},                                        # 15 estimate, zero burn
    # Homepage Food Log widget (summary="remaining")
    {"calories": 1840, "goal": 1500, "burn": 2200, "endOfDayGoalEstimate": 2450,
     "endOfDayBurnEstimate": 3150, "summary": "remaining"},                                    # 16 today, deficit w/ estimates
    {"calories": 1840, "goal": 2500, "burn": 3200, "endOfDayGoalEstimate": 2450,
     "endOfDayBurnEstimate": 3150, "summary": "remaining"},                                    # 17 real burn/goal beat estimate
    {"calories": 500, "goal": 2100, "burn": 0, "endOfDayGoalEstimate": 2450,
     "endOfDayBurnEstimate": 3300, "summary": "remaining"},                                    # 18 zero burn yet, uses estimates
    {"calories": 1840, "goal": 2200, "burn": 2900, "summary": "remaining"},                    # 19 no estimate
    {"calories": 1840, "goal": 2200, "burn": None, "summary": "remaining"},                    # 20 no burn and no estimate
    {"calories": 2600, "goal": 1500, "burn": 2200, "endOfDayGoalEstimate": 2450,
     "endOfDayBurnEstimate": 3150, "summary": "remaining"},                                    # 21 over estimated goal, under burn
    {"calories": 3300, "goal": 1500, "burn": 2200, "endOfDayGoalEstimate": 2450,
     "endOfDayBurnEstimate": 3150, "summary": "remaining"},                                    # 22 over estimated burn too
    {"calories": 1, "goal": 2, "burn": 100, "summary": "remaining"},                           # 23 singular calorie
    {"calories": 1840, "goal": 2450, "burn": 3150, "endOfDayGoalEstimate": 2450,
     "endOfDayBurnEstimate": 3150, "summary": "remaining"},                                    # 24 equal to estimate boundary
    {"calories": 2200.4, "goal": 2200, "burn": 2900, "summary": "remaining"},                  # 25 fractional rounding at goal
    {"calories": 0, "goal": 2100, "burn": None, "endOfDayGoalEstimate": 2450,
     "endOfDayBurnEstimate": 3300, "summary": "remaining"},                                    # 26 zero eaten, null burn w/ est
    {"calories": 2201, "goal": 2200, "burn": 2900, "summary": "remaining"},                    # 27 singular calorie over
]
LEDGERS = [
    energy({"end_of_day_goal_estimate": 2450, "end_of_day_burn_estimate": 3150, "typical_burn": 3300,
            "typical_days": 26}),                                                              # 0 today
    energy({"typical_burn": 3150, "typical_days": 26}),                                        # 1 no estimate
    energy({"burn_basis": "actual"}),                                                          # 2 past day
    energy({"mode": "fixed", "planning_burn": None, "burn_basis": None}),                      # 3 fixed
    energy({"mode": "activity", "planning_burn": None, "burn_basis": None}),                   # 4 activity
    energy({"planning_burn": None, "burn_basis": "none", "adjusted_calorie_goal": 2100,
            "end_of_day_goal_estimate": 2450, "end_of_day_burn_estimate": 3300, "typical_burn": 3300,
            "typical_days": 26},
           {"total_calories": 0, "active_calories": 0}),                                       # 5 no burn yet
    energy({"end_of_day_goal_estimate": 2450, "end_of_day_burn_estimate": 3150, "typical_burn": None, "floored": True,
            "adjusted_calorie_goal": 1200}, {"total_calories": 1500}),                         # 6 floored, no typical
    energy({"burn_basis": "typical", "planning_burn": 3150, "typical_burn": 3150, "typical_days": 26,
            "adjusted_calorie_goal": 2450}, {"total_calories": 0, "active_calories": 0}),      # 7 future day
    energy({"end_of_day_goal_estimate": 1200, "end_of_day_burn_estimate": 1850, "floored": True,
            "adjusted_calorie_goal": 1200}, {"total_calories": 1500}),                         # 8 estimate at the floor
    energy({"burn_basis": "actual"}, None, {"remaining": -200}),                               # 9 past day, over
    energy({}, None, {"remaining": -200}),                                                     # 10 today, over
    energy({"mode": "fixed", "planning_burn": None, "burn_basis": None}, None, {"remaining": -200}),  # 11 fixed, over
]


def in_order(t, *labels):
    at = -1
    for label in labels:
        at = t.find(label, at + 1)
        if at < 0:
            return False
    return True


def _run():
    out = render(METERS, LEDGERS)
    m = [text(desktop(h)) for h in out["meters"]]
    p = [text(phone(h)) for h in out["meters"]]
    h = out["meters"]

    print("Meter, today in deficit mode")
    check("left is eaten / goal and total burn",
          m[0].startswith("1,840 / 2,200 Goal (2,900 Total Burn) 2,450"), m[0])
    check("right is the estimate and active", m[0].endswith("2,450 End of Day Goal Estimate · 612 Active"), m[0])
    check("no planned burn parenthetical", "Planned Burn" not in m[0], m[0])
    check("no burn yet: no burn parenthetical",
          m[14].startswith("1,840 / 2,200 Goal 2,450") and "Total Burn" not in m[14], m[14])
    check("zero burn: no burn parenthetical", m[15] == m[14], m[15])
    check("no 'to goal'", "to goal" not in m[0], m[0])
    check("takes the place of the dashboard's aside, so the screens match", m[1] == m[0], m[1])
    check("wraps between parts, never inside one",
          re.search(r'<span class="whitespace-nowrap">2,450 (?:<!-- -->)?<span class="sm:hidden">EOD Estimate</span>'
                    r'<span class="hidden sm:inline">End of Day Goal Estimate</span></span>', h[0])
          and re.search(r'<span class="whitespace-nowrap">612(?:<!-- -->)? (?:<!-- -->)?Active</span>', h[0]), h[0])

    print("Meter, today in deficit mode, on a phone (HUD-479)")
    check("left keeps total burn on a phone", p[0].startswith("1,840 / 2,200 Goal (2,900 Total Burn) 2,450"), p[0])
    check("short label on a phone", p[0].endswith("2,450 EOD Estimate · 612 Active"), p[0])
    check("the dashboard reads the same", p[1] == p[0], p[1])
    check("its own line, left aligned, below sm",
          {"basis-full", "text-left"} <= aside_classes(h[0])
          and not {"text-right", "ml-auto"} & aside_classes(h[0]), aside_classes(h[0]))
    check("on the right from sm up, as before",
          {"sm:basis-auto", "sm:ml-auto", "sm:text-right"} <= aside_classes(h[0]), aside_classes(h[0]))
    for i, what in ((3, "to goal"), (5, "the dashboard's deficit aside")):
        check(f"without the estimate, {what} keeps its place",
              {"ml-auto", "text-right"} <= aside_classes(h[i]) and "basis-full" not in aside_classes(h[i]),
              aside_classes(h[i]))
    check("no long label on a phone, no short one on desktop",
          "End of Day" not in p[0] and "EOD" not in m[0], (p[0], m[0]))
    check("a null active leaves the estimate on its own",
          m[2].endswith("2,450 End of Day Goal Estimate") and "Active" not in m[2], m[2])

    print("Meter, fallbacks")
    check("no estimate: Total Burn and to-goal", m[3] == "1,840 / 2,200 Goal (2,900 Total Burn) 360 to goal", m[3])
    check("a null estimate reads the same, active unused", m[4] == m[3], m[4])
    check("dashboard's aside still shows without an estimate",
          m[5] == "1,840 / 2,200 Goal (2,900 Total Burn) Target −700 kcal · 7-day avg −512", m[5])
    check("no burn, no parenthetical", m[6] == "1,840 / 2,200 Goal 360 to goal", m[6])
    check("over burn still reads over burn", m[8].endswith("100 over burn"), m[8])
    check("today from burn so far, under the goal", m[9].endswith("360 to goal so far"), m[9])
    check("today from burn so far, over the goal", m[10].endswith("300 over so far"), m[10])
    check("today from burn so far, over the burn", m[11].endswith("100 over burn so far"), m[11])
    check("past day over the goal is unchanged", m[12].endswith("300 over goal"), m[12])
    check("an estimate still takes the frame", m[13] == m[0], m[13])

    print("Meter, burn tick")
    tick = "w-px bg-neutral-400"
    check("hidden when burn is the ceiling", tick not in h[0] and tick not in h[3])
    check("shown when burn falls inside, estimate or not", tick in h[7] and tick in h[8])

    print("Meter, homepage remaining summary")
    check("today with estimates uses estimated goal and estimated burn",
          m[16] == "1,840 calories eaten, 610 calories to estimated goal, 1,310 to burn", m[16])
    check("real burn/goal overtaking estimate drops 'estimated' and uses real figures",
          m[17] == "1,840 calories eaten, 660 calories to goal, 1,360 to burn", m[17])
    check("no burn yet falls back to estimates",
          m[18] == "500 calories eaten, 1,950 calories to estimated goal, 2,800 to burn", m[18])
    check("no estimate uses actual goal and burn",
          m[19] == "1,840 calories eaten, 360 calories to goal, 1,060 to burn", m[19])
    check("no burn and no estimate omits burn clause",
          m[20] == "1,840 calories eaten, 360 calories to goal", m[20])
    check("over estimated goal, under burn",
          m[21] == "2,600 calories eaten, 150 calories over estimated goal, 550 to burn", m[21])
    check("over burn too, burn tick shown inside track",
          m[22] == "3,300 calories eaten, 850 calories over estimated goal, 150 over burn" and tick in h[22], m[22])
    check("bar scales to estimated burn (tick hidden while under estimated burn)",
          tick not in h[16] and tick not in h[21])
    bands_16 = [float(x) for x in re.findall(r'width:([0-9.]+)%', h[16])]
    goal_16 = float(re.search(r'left:([0-9.]+)%', h[16]).group(1))
    check("bar scales to estimated goal (no amber band under estimated goal, goal tick at estGoal/estBurn)",
          len(bands_16) == 3 and bands_16[1] == 0.0 and bands_16[2] == 0.0 and abs(goal_16 - (2450 / 3150 * 100)) < 0.2,
          (bands_16, goal_16))
    bands_21 = [float(x) for x in re.findall(r'width:([0-9.]+)%', h[21])]
    check("bar draws amber band when over estimated goal and under estimated burn",
          len(bands_21) == 3 and bands_21[1] > 0.0 and bands_21[2] == 0.0, bands_21)
    check("singular calorie wording",
          m[23] == "1 calorie eaten, 1 calorie to goal, 99 to burn", m[23])
    check("equal-to-estimate boundary drops 'estimated'",
          m[24] == "1,840 calories eaten, 610 calories to goal, 1,310 to burn", m[24])
    check("fractional rounding at goal reads 0 calories to goal (never over)",
          m[25] == "2,200 calories eaten, 0 calories to goal, 700 to burn", m[25])
    check("zero eaten and null burn still uses estimates",
          m[26] == "0 calories eaten, 2,450 calories to estimated goal, 3,300 to burn", m[26])
    check("singular calorie over wording",
          m[27] == "2,201 calories eaten, 1 calorie over goal, 699 to burn", m[27])

    print("Ledger")
    t = [target(x) for x in out["ledgers"]]
    check("today: adds up, then the estimate, then the typical day",
          in_order(t[0], "Burned so far", "2,200", "Programmed deficit", "−700", "Today's goal", "1,500",
                   "End of Day Goal Estimate", "2,450", "End of Day Burn Estimate", "3,150",
                   NOTE) and "25th percentile" not in t[0] and "3,300" not in t[0], t[0])
    check("today: burned so far is said once", t[0].count("Burned so far") == 1, t[0])
    check("no estimate: unchanged order and no estimate row",
          in_order(t[1], "Burned so far", "Typical day's burn", "Programmed deficit", "Today's goal")
          and "End of Day Goal Estimate" not in t[1], t[1])
    check("past day: Oura total burn", in_order(t[2], "Oura total burn", "Programmed deficit", "Today's goal")
          and "Burned so far" not in t[2] and "End of Day" not in t[2], t[2])
    check("fixed mode unchanged", in_order(t[3], "Base goal", "Today's goal", "Oura total burn") and "End of Day" not in t[3], t[3])
    check("activity mode unchanged", in_order(t[4], "Base goal", "Active calories", "Today's goal", "Oura total burn")
          and "End of Day" not in t[4], t[4])
    check("no burn yet: base goal, then the estimate, no subtraction",
          in_order(t[5], "Base goal", "Today's goal", "End of Day Goal Estimate", "End of Day Burn Estimate", NOTE)
          and "Programmed deficit" not in t[5], t[5])
    check("floored, estimate above the floor: says when the floor lifts",
          "Floored at 1,200 until burn so far reaches 1,900" in t[6] and "would go below" not in t[6], t[6])
    check("the note carries no figure of its own, and needs no typical_burn",
          in_order(t[6], "End of Day Burn Estimate", "3,150", NOTE) and "Typical day's burn" not in t[6], t[6])
    check("floored, estimate at the floor too: the existing caption",
          "Floored at 1,200 — the full deficit would go below it." in t[8] and "until burn" not in t[8], t[8])
    whole = [text(x) for x in out["ledgers"]]
    check("today, from burn so far: left so far", "Left so far 600" in whole[1] and "Left today" not in whole[1], whole[1])
    check("today, from burn so far, over: over so far", "Over so far 200" in whole[10], whole[10])
    check("past day keeps its wording, under and over",
          "Left today 600" in whole[2] and "Over 200" in whole[9] and "so far 200" not in whole[9], whole[9])
    check("fixed mode keeps its wording", "Left today 600" in whole[3] and "Over 200" in whole[11], whole[11])
    check("a day not yet reached still plans from the typical day",
          in_order(t[7], "Typical day's burn", "3,150", "25th percentile of 26 days", "Programmed deficit", "Today's goal")
          and "End of Day" not in t[7], t[7])

    print("Source")
    tree = {p: p.read_text() for p in SRC.rglob("*.ts*")}
    for needle in ("plannedBurn", "Planned Burn"):
        hits = [str(p.relative_to(SRC)) for p, s in tree.items() if needle in s]
        check(f"no {needle!r} in frontend/src", not hits, hits)
    food = (SRC / "pages/Food.tsx").read_text()
    check("Food reads the estimate from the server",
          "energy?.goal?.end_of_day_goal_estimate" in food and "energy?.burn?.active_calories" in food
          and "goalFromBurnSoFar={energy?.goal?.burn_basis === 'so_far'}" in food
          and 'summary="remaining"' not in food)
    demo = (SRC / "demo/pages/DemoOverview.tsx").read_text()
    check("Demo keeps default CalorieMeter summary", 'summary="remaining"' not in demo)
    dash = (SRC / "pages/Dashboard.tsx").read_text()
    check("Dashboard reads both estimates and uses the remaining summary",
          "energy?.goal?.end_of_day_goal_estimate" in dash
          and "energy?.goal?.end_of_day_burn_estimate" in dash
          and 'summary="remaining"' in dash)
    check("the dashboard's goal comes from the estimate's response first",
          "const calorieGoal = energy?.goal?.adjusted_calorie_goal ||" in dash)
    check("the food log's goal comes from the estimate's response first",
          re.search(r"const calorieGoal =\s+energy\?\.goal\?\.adjusted_calorie_goal \|\|\s+nutrition\?\.adjusted_calorie_goal \|\|", food))
    goals = (SRC / "pages/FoodGoals.tsx").read_text()
    check("the goals preview no longer plans from a typical day", "typicalBurn" not in goals and "typical day" not in goals)
    meter = (SRC / "components/common/CalorieMeter.tsx").read_text()
    check("the meter never computes the estimate", "typical" not in meter.lower())

    print(f"{'FAILED: ' + str(len(failures)) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
