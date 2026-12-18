#!/usr/bin/env python3
"""Display units, the frontend (HUD-425).

`src/lib/units.ts` holds every conversion, format and parse. This compiles it
with esbuild and runs the real functions under node (as `test_glp1.py` does),
rather than reimplementing them in Python and testing the copy:

- each conversion and format, with the spec's rounding (stone as
  "15 st 3 lb", ft-in to the whole inch, km and mi to 0.01, metres under
  1 km);
- temperature deltas scale by 1.8 with no +32; pace and elevation follow
  the distance unit;
- round trips: a figure typed in lb (every 0.1 lb), in stone and pounds, or
  in feet and inches, saved as canonical (through a float32 column, which is
  what `weight_kg REAL` is) and read back, shows exactly what was typed;
- the preferences answer resolves to valid units, metric for anything
  missing or unknown.

Then a static check over the screens listed in the HUD-425 inventory: none
still hard-codes "kg" or "km" beside a value, and each one gets its unit
from `useUnits` or the demo persona's.

`python frontend/test_units.py`.
"""

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


GOLDEN = ROOT.parent / "backend" / "services" / "units_golden.json"

# A localStorage for node, so the device copy and sign-out run for real.
FAKE_STORAGE = """
const __store = new Map<string, string>()
;(globalThis as any).localStorage = {
  getItem: (k: string) => (__store.has(k) ? __store.get(k)! : null),
  setItem: (k: string, v: string) => { __store.set(k, String(v)) },
  removeItem: (k: string) => { __store.delete(k) },
}
;(globalThis as any).window = globalThis
"""


def run(cases, modules=("lib/units.ts",), preamble="", is_async=False):
    """Bundle the modules and evaluate each JS expression against their
    exports (made globals, so a case reads like the call site)."""
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(preamble)
            for i, rel in enumerate(modules):
                fh.write(f"import * as M{i} from {json.dumps(str(SRC / rel))}\n")
                fh.write(f"Object.assign(globalThis, M{i})\n")
            if is_async:
                fh.write(";(async () => {\n")
            fh.write("declare const KG_PER_LB: number\n")
            fh.write("const out: any = {}\n")
            for name, expr in cases.items():
                fh.write(f"try {{ out[{json.dumps(name)}] = {'await ' if is_async else ''}{expr} }} "
                         f"catch (e: any) {{ out[{json.dumps(name)}] = 'THREW ' + e.message }}\n")
            fh.write("console.log(JSON.stringify(out))\n")
            if is_async:
                fh.write("})()\n")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-800:]}")
        res = subprocess.run(["node", built], capture_output=True, text=True)
        if res.returncode != 0:
            raise AssertionError(f"node failed: {res.stderr[-800:]}")
        return json.loads(res.stdout)


def test_body_weight():
    g = run({
        "kg": "formatBodyWeight(96.7, 'kg')",
        "lb": "formatBodyWeight(96.7, 'lb')",
        "st": "formatBodyWeight(96.7, 'st')",
        "st_carry": "formatBodyWeight(13.9 * 14 * KG_PER_LB, 'st')",   # 194.6 lb -> 195 lb = 13 st 13
        "st_carry14": "formatBodyWeight(13.98 * 14 * KG_PER_LB, 'st')",  # 195.7 -> 196 lb = 14 st 0
        "parts_kg": "bodyWeightParts(96.7, 'kg')",
        "parts_st": "bodyWeightParts(96.7, 'st')",
        "null": "[formatBodyWeight(null, 'kg'), formatBodyWeight(undefined, 'lb'), formatBodyWeight(NaN, 'st')]",
        "delta_kg": "[formatBodyWeightDelta(-1.26, 'kg'), formatBodyWeightDelta(0.4, 'kg'), formatBodyWeightDelta(0.04, 'kg')]",
        "delta_lb": "formatBodyWeightDelta(-1.26, 'lb')",
        "delta_st": "[formatBodyWeightDelta(-1.8, 'st'), formatBodyWeightDelta(-8, 'st'), formatBodyWeightDelta(0.1, 'st')]",
        "delta_unsigned": "formatBodyWeightDelta(-1.26, 'kg', { signed: false })",
        "rate": "[formatBodyWeightRate(0.5, 'kg'), formatBodyWeightRate(fromBodyWeight(1, 'lb'), 'lb'), formatBodyWeightRate(fromBodyWeight(1.5, 'lb'), 'st')]",
        "to": "[toBodyWeight(100, 'kg'), toBodyWeight(100, 'lb'), toBodyWeight(100, 'st')]",
        "chart": "[chartBodyWeight(100, 'kg'), chartBodyWeight(100, 'lb'), chartBodyWeight(100, 'st')]",
        "tick": "[bodyWeightTick(213, 'st'), bodyWeightTick(213.24, 'lb'), bodyWeightTick(96.0, 'kg')]",
        "parse": "[parseBodyWeight('213.2', 'lb'), parseBodyWeight('96,7', 'kg'), parseBodyWeight('', 'kg'), parseBodyWeight('abc', 'lb')]",
        "parse_st": "[parseBodyWeight('15', 'st', '3'), parseBodyWeight('15', 'st', ''), parseBodyWeight('', 'st', '7'), parseBodyWeight('', 'st', ''), parseBodyWeight('-1', 'st', '0')]",
        "input": "[bodyWeightInput(96.7, 'kg'), bodyWeightInput(96.7, 'lb'), bodyWeightInput(96.7, 'st'), bodyWeightInput(null, 'kg')]",
    })
    check("kg to 0.1", g["kg"] == "96.7 kg", g["kg"])
    check("lb to 0.1", g["lb"] == "213.2 lb", g["lb"])
    check("stone and whole pounds", g["st"] == "15 st 3 lb", g["st"])
    check("13 lb stays 13", g["st_carry"] == "13 st 13 lb", g["st_carry"])
    check("14 lb carries to a stone", g["st_carry14"] == "14 st 0 lb", g["st_carry14"])
    check("parts: kg", g["parts_kg"] == {"value": "96.7", "unit": "kg"}, g["parts_kg"])
    check("parts: stone", g["parts_st"] == {"value": "15 st 3", "unit": "lb"}, g["parts_st"])
    check("no value is a dash, never NaN", g["null"] == ["—", "—", "—"], g["null"])
    check("kg deltas: real minus, plus, zero unsigned", g["delta_kg"] == ["−1.3 kg", "+0.4 kg", "0.0 kg"], g["delta_kg"])
    check("lb delta", g["delta_lb"] == "−2.8 lb", g["delta_lb"])
    check("stone deltas: lb under a stone, st and lb over", g["delta_st"] == ["−4 lb", "−1 st 4 lb", "0 lb"], g["delta_st"])
    check("unsigned delta", g["delta_unsigned"] == "1.3 kg", g["delta_unsigned"])
    check("weekly rates: kg, lb, and lb for stone", g["rate"] == ["0.5 kg / wk", "1 lb / wk", "1.5 lb / wk"], g["rate"])
    to = g["to"]
    check("toBodyWeight", to[0] == 100 and abs(to[1] - 220.462262) < 1e-5 and abs(to[2] - 15.747304) < 1e-5, to)
    ch = g["chart"]
    check("charts plot pounds for stone", ch[0] == 100 and abs(ch[1] - ch[2]) < 1e-12 and abs(ch[1] - 220.462262) < 1e-5, ch)
    check("ticks", g["tick"] == ["15 st 3", "213.2", "96"], g["tick"])
    p = g["parse"]
    check("parse lb", abs(p[0] - 96.706) < 1e-9, p)
    check("parse a decimal comma", p[1] == 96.7, p)
    check("parse blank and junk are null", p[2] is None and p[3] is None, p)
    ps = g["parse_st"]
    check("parse stone + lb", abs(ps[0] - 96.615) < 1e-9, ps)
    check("parse stone with blank lb, lb with blank stone", abs(ps[1] - 95.254) < 1e-9 and abs(ps[2] - 3.175) < 1e-9, ps)
    check("parse stone: both blank or negative is null", ps[3] is None and ps[4] is None, ps)
    check("input prefill", g["input"] == [{"value": "96.7", "lb": ""}, {"value": "213.2", "lb": ""},
                                          {"value": "15", "lb": "3"}, {"value": "", "lb": ""}], g["input"])


def test_lifting():
    g = run({
        "lift": "[formatLift(100, 'kg'), formatLift(100, 'lb'), formatLift(62.5, 'kg'), formatLift(null, 'lb')]",
        "number": "[liftNumber(100, 'kg'), liftNumber(100, 'lb')]",
        "volume": "[formatVolume(820, 'kg'), formatVolume(8420, 'kg'), formatVolume(8420, 'lb')]",
        "full": "[formatVolumeFull(47303, 'kg'), formatVolumeFull(47303, 'lb')]",
        "chart": "[volumeChart(47303, 'kg'), volumeChartLabel('kg'), volumeChartLabel('lb')]",
        "parse": "[parseLift('225', 'lb'), parseLift('100', 'kg'), parseLift('', 'lb')]",
        "input": "[liftInput(102.058, 'lb'), liftInput(100, 'kg'), liftInput(null, 'kg'), liftInput(1000, 'lb')]",
    })
    check("loads", g["lift"] == ["100 kg", "220.5 lb", "62.5 kg", "—"], g["lift"])
    check("bare numbers", g["number"] == ["100", "220.5"], g["number"])
    check("volume: kg, tonnes, pounds", g["volume"] == ["820 kg", "8.4 t", "18,563 lb"], g["volume"])
    check("totals in full", g["full"] == ["47,303 kg", "104,285 lb"], g["full"])
    check("volume on a chart", abs(g["chart"][0] - 47.303) < 1e-9 and g["chart"][1:] == ["t", "k lb"], g["chart"])
    check("parse a load", g["parse"][0] == 102.058 and g["parse"][1] == 100 and g["parse"][2] is None, g["parse"])
    check("input text: no thousands comma", g["input"] == ["225", "100", "", "2204.6"], g["input"])


def test_round_trips():
    """Typed, saved as kg (through float32, as `weight_kg REAL` stores it),
    read back: the box shows what was typed. No 0.1 drift."""
    g = run({
        "lb": """(() => { const bad: string[] = []
            for (let t = 200; t <= 7000; t++) {   // 20.0 .. 700.0 lb in 0.1s
              const typed = String(t / 10)
              const kg = parseLift(typed, 'lb')!
              const back = liftInput(Math.fround(kg), 'lb')
              const shown = formatLift(Math.fround(kg), 'lb')
              if (back !== typed || shown !== typed.replace(/\\B(?=(\\d{3})+(?!\\d))/g, ',') + ' lb') bad.push(typed + '->' + back)
            }
            return bad.slice(0, 5) })()""",
        "body_lb": """(() => { const bad: string[] = []
            for (let t = 500; t <= 7000; t++) {
              const typed = String(t / 10)
              const kg = parseBodyWeight(typed, 'lb')!
              const back = bodyWeightInput(Math.fround(kg), 'lb').value
              const shown = formatBodyWeight(Math.fround(kg), 'lb')
              if (back !== typed || shown !== Number(typed).toLocaleString('en-US', { minimumFractionDigits: 1 }) + ' lb') bad.push(typed + '->' + back + '/' + shown)
            }
            return bad.slice(0, 5) })()""",
        "st": """(() => { const bad: string[] = []
            for (let st = 3; st <= 50; st++) for (let lb = 0; lb <= 13; lb++) {
              const kg = parseBodyWeight(String(st), 'st', String(lb))!
              const back = bodyWeightInput(Math.fround(kg), 'st')
              const shown = formatBodyWeight(Math.fround(kg), 'st')
              if (back.value !== String(st) || back.lb !== String(lb) || shown !== `${st} st ${lb} lb`) bad.push(`${st}/${lb}->${shown}`)
            }
            return bad.slice(0, 5) })()""",
        "kg": """(() => { const bad: string[] = []
            for (let t = 200; t <= 3000; t++) {
              const typed = String(t / 10)
              const kg = parseLift(typed, 'kg')!
              if (liftInput(Math.fround(kg), 'kg') !== typed) bad.push(typed)
            }
            return bad.slice(0, 5) })()""",
        "ftin": """(() => { const bad: string[] = []
            for (let ft = 3; ft <= 8; ft++) for (let i = 0; i <= 11; i++) {
              const cm = parseHeight(String(ft), 'ftin', String(i))!
              const back = heightInput(cm, 'ftin')
              if (back.value !== String(ft) || back.in !== String(i) || formatHeight(cm, 'ftin') !== `${ft}′${i}″`) bad.push(`${ft}/${i}`)
            }
            return bad.slice(0, 5) })()""",
        "cm": "[parseHeight('183', 'cm'), parseHeight('180.34', 'cm'), heightInput(183, 'cm'), formatHeight(183, 'cm'), formatHeight(182.9, 'ftin')]",
        "mi": """(() => { const bad: string[] = []
            for (let t = 1; t <= 5000; t++) {
              const typed = (t / 100).toFixed(2)
              const m = parseDistance(typed, 'mi')!
              if (formatDistanceLong(m, 'mi') !== Number(typed).toLocaleString('en-US', { minimumFractionDigits: 2 }) + ' mi') bad.push(typed)
            }
            return bad.slice(0, 5) })()""",
    })
    check("lb loads: 20.0 to 700.0 lb read back exactly", g["lb"] == [], g["lb"])
    check("lb body weight: 50.0 to 700.0 lb read back exactly", g["body_lb"] == [], g["body_lb"])
    check("stone and pounds read back exactly", g["st"] == [], g["st"])
    check("kg loads read back exactly", g["kg"] == [], g["kg"])
    check("feet and inches read back exactly (cm at 0.1)", g["ftin"] == [], g["ftin"])
    cm = g["cm"]
    check("cm: one decimal, the column's precision", cm[0] == 183 and cm[1] == 180.3, cm)
    check("cm input and format", cm[2] == {"value": "183", "in": ""} and cm[3] == "183 cm" and cm[4] == "6′0″", cm)
    check("miles typed read back to 0.01", g["mi"] == [], g["mi"])


def test_temperature():
    g = run({
        "c": "[formatTemp(18.4, 'c'), formatTemp(18.4, 'f'), formatTemp(-40, 'f'), formatTemp(0, 'f'), formatTemp(null, 'c')]",
        "label": "[tempLabel('c'), tempLabel('f')]",
        "delta": "[toTempDelta(0.5, 'f'), toTempDelta(-0.3, 'c'), formatTempDelta(-0.3, 'f'), formatTempDelta(0.25, 'c', 2), formatTempDelta(0, 'f')]",
    })
    check("absolute temperatures", g["c"] == ["18°C", "65°F", "-40°F", "32°F", "—"], g["c"])
    check("labels", g["label"] == ["°C", "°F"], g["label"])
    d = g["delta"]
    check("a delta is x1.8, never +32", abs(d[0] - 0.9) < 1e-12 and d[1] == -0.3, d)
    check("delta formats", d[2:] == ["−0.5°F", "+0.25°C", "0.0°F"], d)


def test_distance():
    g = run({
        "fmt": "[formatDistance(5230, 'km'), formatDistance(640, 'km'), formatDistance(5230, 'mi'), formatDistance(640, 'mi'), formatDistance(null, 'km')]",
        "long": "[formatDistanceLong(640, 'km'), formatDistanceLong(1609.344, 'mi')]",
        "km": "[formatKm(12.4, 'km'), formatKm(12.4, 'mi'), formatKm(5, 'mi', 1)]",
        "elev": "[formatElevation(120, 'km'), formatElevation(120, 'mi'), formatElevation(1500, 'mi')]",
        "pace": "[formatPace(332, 'km'), formatPace(332, 'mi'), formatPace(0, 'km'), formatPace(null, 'mi')]",
        "to": "[toDistance(1609.344, 'mi'), toDistance(1500, 'km')]",
        "parse": "[parseDistance('3.1', 'mi'), parseDistance('5', 'km'), parseDistance('x', 'km')]",
    })
    check("distance: km, metres under 1 km, miles", g["fmt"] == ["5.23 km", "640 m", "3.25 mi", "0.40 mi", "—"], g["fmt"])
    check("long form", g["long"] == ["0.64 km", "1.00 mi"], g["long"])
    check("from km (tide stations)", g["km"] == ["12 km", "8 mi", "3.1 mi"], g["km"])
    check("elevation follows distance: m or ft", g["elev"] == ["120 m", "394 ft", "4,921 ft"], g["elev"])
    check("pace follows distance", g["pace"] == ["5:32 /km", "8:54 /mi", "—", "—"], g["pace"])
    check("toDistance", g["to"] == [1, 1.5], g["to"])
    check("parse distance to metres", g["parse"] == [4989, 5000, None], g["parse"])


def test_lab_units_refetch_the_trends():
    """HUD-123: changing units.labs must refetch the series the Blood tests
    page draws. The key is the one useBloodTestTrends queries with."""
    hook = (SRC / "hooks" / "useBloodTests.ts").read_text()
    section = (SRC / "components" / "settings" / "UnitsSection.tsx").read_text()
    keys = re.findall(r"queryKey: \['(blood-test-trends)'", hook)
    check("the trends hook is keyed blood-test-trends", bool(keys))
    check("saving a unit invalidates that key", "invalidateQueries({ queryKey: ['blood-test-trends'] })" in section)
    check("the Settings row for labs exists", "type: 'labs'" in section)


def test_preferences():
    g = run({
        "full": "unitsFromPrefs({'units.body_weight': 'st', 'units.lifting': 'lb', 'units.temperature': 'f', 'units.distance': 'mi', 'units.height': 'ftin', 'units.labs': 'us'})",
        "mixed": "unitsFromPrefs({'units.body_weight': 'kg', 'units.temperature': 'f'})",
        "junk": "unitsFromPrefs({'units.body_weight': 'stone', 'units.lifting': 'st', 'units.height': 7})",
        "none": "[unitsFromPrefs(null), unitsFromPrefs(undefined)]",
        "keys": "UNIT_KEYS",
        "metric": "METRIC_UNITS",
    })
    check("every key read", g["full"] == {"body_weight": "st", "lifting": "lb", "temperature": "f", "distance": "mi", "height": "ftin", "labs": "us"}, g["full"])
    check("mixed units (kg and °F)", g["mixed"] == {"body_weight": "kg", "lifting": "kg", "temperature": "f", "distance": "km", "height": "cm", "labs": "si"}, g["mixed"])
    check("unknown values fall back per type", g["junk"] == g["metric"], g["junk"])
    check("no preferences: metric", g["none"] == [g["metric"], g["metric"]], g["none"])
    check("the contract's keys", g["keys"] == {"body_weight": "units.body_weight", "lifting": "units.lifting",
                                               "temperature": "units.temperature", "distance": "units.distance",
                                               "height": "units.height", "labs": "units.labs"}, g["keys"])


def test_round_half_away_from_zero():
    g = run({
        "r": "[roundHalf(1.005, 2), roundHalf(2.5), roundHalf(-2.5), roundHalf(0.15, 1), roundHalf(-0.25, 1), roundHalf(1e-7, 2), roundHalf(-0.04, 1)]",
        "fixed": "[formatBodyWeight(40.05, 'kg'), formatTempDelta(-0.25, 'c'), formatDistance(999.5, 'km'), formatDistance(999.4, 'km')]",
    })
    check("half away from zero on the decimal value", g["r"] == [1.01, 3, -3, 0.2, -0.3, 0, 0], g["r"])
    check("formatters use it (toFixed would give 40.0 and −0.2)",
          g["fixed"] == ["40.1 kg", "−0.3°C", "1.00 km", "999 m"], g["fixed"])


def test_golden_table():
    """Every case in the backend's shared rounding table, through the real
    compiled formatters. The only difference allowed is the minus glyph:
    the app writes a real minus (THEME.md), the server's text a hyphen."""
    if not GOLDEN.exists():
        check("backend/services/units_golden.json exists", False, str(GOLDEN))
        return
    cases = json.loads(GOLDEN.read_text())["cases"]
    fn = {
        "weight": "formatBodyWeight(c.value, c.unit)",
        "load": "liftNumber(c.value, c.unit) + c.unit",
        "temperature": "formatTemp(c.value, c.unit)",
        "temperature_delta": "formatTempDelta(c.value, c.unit)",
        "distance": "formatDistance(c.value * 1000, c.unit)",
        "height": "formatHeight(c.value, c.unit)",
    }
    kinds = sorted({c["kind"] for c in cases})
    check("every kind in the table has a formatter", set(kinds) <= set(fn), kinds)
    body = "(" + json.dumps(cases) + ").map((c: any) => { switch (c.kind) {" + "".join(
        f"case {json.dumps(k)}: return {v};" for k, v in fn.items()) + " default: return null } })"
    got = run({"all": body})["all"]
    bad = [(c["kind"], c["unit"], c["value"], c["text"], g) for c, g in zip(cases, got)
           if g is None or g.replace("−", "-") != c["text"]]
    check(f"all {len(cases)} golden cases match the backend", not bad, bad[:6])


def test_lift_box_keeps_its_unit():
    """WorkoutLogger: a unit change mid-edit keeps the typing in the unit it
    was typed in; an untouched box redraws in the new unit."""
    g = run({
        "typed": """(() => { let b = liftBox(100, 'kg'); b = { text: '102.5', unit: b.unit }
            b = followLiftBox(b, true, 100, 'lb'); return [b, liftBoxKg(b)] })()""",
        "clean": """(() => { let b = liftBox(100, 'kg'); b = followLiftBox(b, false, 100, 'lb'); return [b, liftBoxKg(b)] })()""",
        "server": """(() => { let b = liftBox(100, 'lb'); b = followLiftBox(b, false, 45.359, 'lb'); return b })()""",
        "blank": "liftBox(null, 'lb')",
    })
    check("typed text keeps its unit across a unit change", g["typed"][0] == {"text": "102.5", "unit": "kg"} and g["typed"][1] == 102.5, g["typed"])
    check("an untouched box redraws in the new unit", g["clean"][0] == {"text": "220.5", "unit": "lb"} and abs(g["clean"][1] - 100.017) < 1e-9, g["clean"])
    check("a server change redraws an untouched box", g["server"] == {"text": "100", "unit": "lb"}, g["server"])
    check("no weight: an empty box", g["blank"] == {"text": "", "unit": "lb"}, g["blank"])
    logger = (SRC / "components/WorkoutLogger.tsx").read_text()
    check("WorkoutLogger saves through liftBoxKg", "liftBoxKg(box)" in logger and "followLiftBox(b, dirty.current.weight" in logger)
    check("the Prev cell is the bare load with ×", "`${liftNumber(previousWeight, lu)} × ${previousReps}`" in logger
          and "`${liftNumber(previousWeight, lu)} × ${formatTimeInput(previousDurationSeconds)}`" in logger)


def test_height_form():
    g = run({
        "unchanged_ftin": "heightSave('5', '11', 'ftin', 180)",
        "unchanged_cm": "heightSave('180', '', 'cm', 180)",
        "changed": "heightSave('6', '0', 'ftin', 180)",
        "inches_12": "heightSave('5', '12', 'ftin', 180)",
        "inches_neg": "heightSave('5', '-1', 'ftin', null)",
        "inches_ok": "[heightSave('5', '0', 'ftin', null), heightSave('6', '', 'ftin', null)]",
        "blank": "[heightSave('', '', 'ftin', 180), heightSave('', '', 'cm', null)]",
        "range": "[heightSave('2', '0', 'ftin', null), heightSave('300', '', 'cm', null)]",
        "parse_12": "parseHeight('5', 'ftin', '12')",
    }, modules=("lib/units.ts", "lib/heightForm.ts"))
    check("180 cm shown in ft-in and saved untouched writes nothing", g["unchanged_ftin"] == {"kind": "unchanged"}, g["unchanged_ftin"])
    check("an unchanged cm height writes nothing", g["unchanged_cm"] == {"kind": "unchanged"}, g["unchanged_cm"])
    check("a changed height saves cm", g["changed"] == {"kind": "save", "cm": 182.9}, g["changed"])
    check("12 inches is refused", g["inches_12"] == {"kind": "error", "message": "Inches are 0 to 11."}, g["inches_12"])
    check("negative inches are refused", g["inches_neg"]["kind"] == "error", g["inches_neg"])
    check("0 in, and a blank inches box, save", [x["kind"] for x in g["inches_ok"]] == ["save", "save"], g["inches_ok"])
    check("both blank says so", all(x == {"kind": "error", "message": "Enter a height."} for x in g["blank"]), g["blank"])
    check("out of range says the range in the unit",
          g["range"] == [{"kind": "error", "message": "Enter a height between 3′4″ and 8′2″."},
                         {"kind": "error", "message": "Enter a height between 100 and 250 cm."}], g["range"])
    check("parseHeight refuses 12 inches", g["parse_12"] is None, g["parse_12"])
    hh = (SRC / "components/health-history/BasicInfoSection.tsx").read_text()
    check("Health History saves through heightSave", "heightSave(height, heightIn, hu, currentHeight)" in hh)
    check("an unchanged height sends no request", "if (next.kind === 'save') await updateProfile.mutateAsync" in hh)
    check("ft and in placeholders", 'placeholder="ft"' in hh and 'placeholder="in"' in hh)


def test_device_copy_cleared_on_sign_out():
    """The last-seen units belong to whoever was signed in: remember them,
    sign out (the real forgetAccountState), and the next person sees none."""
    g = run({
        "before": "(remember({ body_weight: 'st', lifting: 'lb', temperature: 'f', distance: 'mi', height: 'ftin', labs: 'us' }), lastSeen())",
        "stored": "localStorage.getItem(UNITS_DEVICE_COPY) !== null",
        "signout": "forgetAccountState()",
        "after": "lastSeen()",
        "gone": "localStorage.getItem(UNITS_DEVICE_COPY)",
    }, modules=("lib/units.ts", "hooks/useUnits.ts", "lib/signOut.ts"), preamble=FAKE_STORAGE, is_async=True)
    check("the device copy is written and read back", g["before"] == {"body_weight": "st", "lifting": "lb", "temperature": "f",
                                                                       "distance": "mi", "height": "ftin", "labs": "us"} and g["stored"], g)
    check("sign-out runs", g.get("signout") is None, g.get("signout"))
    check("after sign-out the next person inherits no units", g["after"] is None and g["gone"] is None, g)


# ---------------------------------------------------------------- static

# The screens in the HUD-425 inventory. Each takes its unit from useUnits
# (or, on the demo, the persona's).
SCREENS = [
    "components/dashboard/DailyHealthSection.tsx",
    "pages/Withings.tsx",
    "components/charts/BiometricsPanel.tsx",
    "components/glp1/Glp1Card.tsx",
    "components/glp1/Glp1Charts.tsx",
    "pages/FoodGoals.tsx",
    "components/EnergyBalance.tsx",
    "components/common/PriorPhenotype.tsx",
    "pages/Workouts.tsx",
    "pages/ExerciseDetail.tsx",
    "pages/WorkoutDetail.tsx",
    "components/WorkoutDetailSheet.tsx",
    "components/WorkoutLogger.tsx",
    "components/dashboard/WorkoutsCard.tsx",
    "components/dashboard/WorkoutTrendBands.tsx",
    "components/workouts/WorkoutRow.tsx",
    "components/wiki/WikiLink.tsx",
    "components/wiki/DayLocation.tsx",
    "pages/Oura.tsx",
    "components/settings/TidesSection.tsx",
    "components/health-history/BasicInfoSection.tsx",
    "demo/pages/DemoOverview.tsx",
    "demo/pages/DemoTraining.tsx",
]

# A unit typed beside a value, anywhere in frontend/src: `${x} kg`, {x} lb,
# 100kg, ) km, 5 mi, 64°F, unit="kg", meta="lb", a bare degree.
HARD = re.compile(
    r"""(?:[\d})]\s?(?:kg|km|cm|lbs?|mi|st)\b(?!\s*/\s*wk)"""
    r"""|[\d})]\s?°[CF]\b"""
    r"""|unit=["'](?:kg|km|C|F|cm|lb|mi|st)["']"""
    r"""|meta=["'][^"']*\b(?:kg|km|lb|mi)\b"""
    r"""|°["'`]\s*$)""",
    re.M)

# Literals that are allowed, each with its reason. The scan runs on code
# with comments stripped; lib/units.ts is the one place units are written.
EXEMPT_FILES = {"lib/units.ts"}
ALLOWED = {
    # Katch-McArdle is defined in kg: the formula keeps its kg figure and the
    # person's unit follows it (spec).
    "components/EnergyBalance.tsx": ["21.6 × {body.lean_mass_kg} kg lean"],
    # lib/glp1.ts has no imports (test_glp1.py concatenates it); its default
    # formatters are kg, and every screen passes the person's unit.
    "lib/glp1.ts": ["(kg) => `${kg.toFixed(1)} kg`", "`−${abs} kg`", "`+${abs} kg`", "`${abs} kg`"],
    # The cm branch of the height range message.
    "lib/heightForm.ts": ["${HEIGHT_MAX_CM} cm`"],
}


def strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"\{/\*.*?\*/\}", "", src, flags=re.S)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def hard_coded(rel, text):
    code = strip_comments(text)
    for allowed in ALLOWED.get(rel, []):
        code = code.replace(allowed, "")
    return [m.group(0) for m in HARD.finditer(code)]


def test_no_hard_coded_units_anywhere():
    files = sorted(p for p in SRC.rglob("*") if p.suffix in (".ts", ".tsx"))
    check("the scan sees the whole tree", len(files) > 200, len(files))
    for path in files:
        rel = path.relative_to(SRC).as_posix()
        if rel in EXEMPT_FILES:
            continue
        hits = hard_coded(rel, path.read_text())
        if hits:
            check(f"{rel}: no hard-coded unit beside a value", False, hits[:4])
    for rel, snippets in ALLOWED.items():
        text = (SRC / rel).read_text()
        for snip in snippets:
            check(f"allowlisted literal still present in {rel}: {snip}", snip in text)
    # The patterns catch what they're for, and leave g/kg and min alone.
    sample = "`${v} kg` {w}lb 5 mi `${t}°F` unit=\"km\" `${a}°/${b}°`\n"
    check("patterns catch kg, lb, mi, °F, unit=, bare °", len(HARD.findall(sample)) == 6, HARD.findall(sample))
    check("patterns leave g/kg, min and mm alone", not HARD.findall("`${p} g/kg` `${n} min` `${x} mm` 3 miles"),
          HARD.findall("`${p} g/kg` `${n} min` `${x} mm` 3 miles"))


def test_screens():
    for rel in SCREENS:
        text = (SRC / rel).read_text()
        wired = ("useUnits" in text) or ("useDemoUnits" in text)
        check(f"{rel}: takes its unit from the person (or the demo persona)", wired)
    eb = (SRC / "components/EnergyBalance.tsx").read_text()
    check("and Katch-McArdle follows its kg with the chosen unit", "wu !== 'kg' && body.lean_mass_kg != null" in eb)
    day = (SRC / "components/wiki/DayLocation.tsx").read_text()
    check("daily-note temperatures name their scale", "tempLabel(tu)" in day)
    for rel in ("demo/pages/DemoOverview.tsx", "demo/pages/DemoTraining.tsx"):
        check(f"{rel}: no viewer preferences on the demo", "useUnits(" not in (SRC / rel).read_text())
    units = (SRC / "lib/units.ts").read_text()
    for key in ("units.body_weight", "units.lifting", "units.temperature", "units.distance", "units.height"):
        check(f"{key} is a named KEY constant", re.search(r"const [A-Z_]+KEY = '" + re.escape(key) + "'", units) is not None)
    section = (SRC / "components/settings/UnitsSection.tsx").read_text()
    check("Settings writes through UNIT_KEYS", "UNIT_KEYS[row.type]" in section)
    check("Settings stays disabled until the stored values load", "disabled={!loaded}" in section)
    check("pills are 44px tall on a phone", "min-h-[44px] sm:min-h-0" in section)


def test_hook_avoids_a_flash():
    hook = (SRC / "hooks/useUnits.ts").read_text()
    check("useUnits reads the resolved preferences", "unitsFromPrefs(prefs.data)" in hook)
    check("until they load: this device's last answer, else metric", "lastSeen() ?? METRIC_UNITS" in hook)
    check("storage is wrapped", hook.count("try {") >= 2)


def _run():
    if not ESBUILD.exists():
        print("FAIL esbuild missing: run npm ci in frontend")
        return 1
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:  # an import or build error is a failure, not a skip
            print(f"  FAIL {t.__name__}: {e}")
            failures.append(t.__name__)
    print(f"\n{'FAILED' if failures else 'passed'}: {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
