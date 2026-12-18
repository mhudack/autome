#!/usr/bin/env python3
"""HUD-26: reading other apps' nutrition out of Apple Health.

Runs the pure planning logic (src/lib/nutritionImportPlan.ts) under node via
the esbuild vite ships, and checks by source that the pull never touches the
export path and never wipes on an error or an ambiguous empty read.

`python frontend/test_nutrition_import.py`.
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def run_js(body: str):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "plan.mjs"
        subprocess.run([str(esbuild), str(FRONTEND / "src/lib/nutritionImportPlan.ts"), "--bundle",
                        "--format=esm", "--platform=node", "--log-level=error", f"--outfile={mod}"],
                       check=True, cwd=FRONTEND)
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\n{body}")
        out = subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def test_window():
    r = run_js("""console.log(JSON.stringify([
      m.planWindow('2026-10-19', null),
      m.planWindow('2026-10-19', '2026-10-19'),
      m.planWindow('2026-10-19', '2026-10-01'),
      m.planWindow('2026-10-19', '2020-01-01'),
      m.planWindow('2026-10-19', 'garbage'),
    ]))""")
    check("first run backfills 365 days", r[0] == {"from": "2025-10-20", "to": "2026-10-19"}, r[0])
    check("a routine sync re-reads 7 days", r[1] == {"from": "2026-10-13", "to": "2026-10-19"}, r[1])
    check("a long gap reaches back to the watermark", r[2]["from"] == "2026-10-01", r[2])
    check("never past a year", r[3]["from"] == "2025-10-20", r[3])
    check("a bad watermark backfills", r[4]["from"] == "2025-10-20", r[4])


def test_chunks_fit_the_server_limit():
    r = run_js("""const c = m.chunkWindow('2025-10-20', '2026-10-19');
      console.log(JSON.stringify({n: c.length, first: c[0], last: c[c.length-1], one: m.chunkWindow('2026-10-13','2026-10-19')}))""")
    check("a year goes up in pieces", r["n"] == 4, r)
    check("pieces meet the ends", r["first"]["from"] == "2025-10-20" and r["last"]["to"] == "2026-10-19", r)
    check("a week is one piece", r["one"] == [{"from": "2026-10-13", "to": "2026-10-19"}], r)


def test_cleared_sources():
    r = run_js("""const A={bundle:'a.app',name:'A'}, B={bundle:'b.app',name:'B'};
      console.log(JSON.stringify([
        m.clearedSources([A,B],[B]), m.clearedSources([],[A]), m.clearedSources([A],[]),
        m.clearedForPiece([], [A,B], [{source_bundle:'a.app'}]),
        m.clearedForPiece(['c.app'], [A], [{source_bundle:'a.app'}]),
        m.shouldPost(0, []), m.shouldPost(0, [A]), m.shouldPost(3, []),
      ]))""")
    check("an app that vanished is cleared", r[0] == ["a.app"], r[0])
    check("a new app clears nothing", r[1] == [], r[1])
    check("everything gone clears everything", r[2] == ["a.app"], r[2])
    check("a known app with no rows in a piece is cleared there", r[3] == ["b.app"], r[3])
    check("gone apps ride along", r[4] == ["c.app"], r[4])
    check("empty with no past apps is not sent", r[5] is False)
    check("empty with past apps is sent (the clear)", r[6] is True)
    check("rows are sent", r[7] is True)


def test_exclusion_rule():
    r = run_js("""const f=['com.mfp.fid'];
      console.log(JSON.stringify([
        m.isExcludedSource('com.example.autome','com.example.autome',[]),
        m.isExcludedSource('com.example.autome.widget','com.example.autome',[]),
        m.isExcludedSource('COM.EXAMPLE.AUTOME','com.example.autome',[]),
        m.isExcludedSource('com.mfp.fid','com.example.autome',f),
        m.isExcludedSource('com.myfitnesspal','com.example.autome',f),
        m.isExcludedSource('com.myfitnesspal','',[]),
        m.isExcludedSource('com.example.automeother','com.example.autome',[]),
      ]))""")
    check("our bundle and its children are excluded", r[:3] == [True, True, True], r)
    check("a source carrying FullDNAFoodId is excluded", r[3] is True)
    check("other apps are kept", r[4] is False and r[5] is False)
    check("prefix rule is the Swift rule (hasPrefix)", r[6] is True)


def pull_body():
    src = (FRONTEND / "src/lib/healthNutrition.ts").read_text()
    return src[src.index("async function doPull"):src.index("/** Fired after a pull")]


def test_pull_guards():
    b = pull_body()
    check("off unless switched on", "isNutritionImportEnabled()" in b)
    check("empty-and-unknown is not posted", "shouldPost(rows.length, previous)" in b)
    check("an error never reaches the server", b.index("res.error") < b.index("fetch("))
    check("a failed POST does not move the watermark",
          b.index("return await fail(`import HTTP") < b.index("Preferences.set({ key: IMPORT_WATERMARK, value: today })", b.index("fetch(")))
    check("the sources are stored after the POSTs", b.index("IMPORT_SOURCES, value") > b.index("fetch("))


def test_export_path_never_reads_imports():
    src = (FRONTEND / "src/lib/healthNutrition.ts").read_text()
    export = src[src.index("export async function exportNutrition"):src.index("/** Delete from Health")]
    check("export does not touch the import endpoint or keys",
          "healthkit-nutrition" not in export and "IMPORT_" not in export)
    check("export reads /api/food/export/nutrition", "/api/food/export/nutrition" in export)


def test_native_reads_only_the_narrow_set():
    swift = (FRONTEND / "ios/App/App/HealthKitPlugin.swift").read_text()
    m = re.search(r"func requestNutritionReadAuthorization.*?\n    \}\n", swift, re.S)
    body = m.group(0) if m else ""
    check("import asks for read, shares nothing", "toShare: []" in body and "read: read" in body)
    q = swift[swift.index("@objc func queryNutrition"):]
    check("applies the exclusion rule the TS test pins",
          "isExcludedNutritionSource(bundle, own: own, foodIdSources: excluded)" in q and "notOurs(" in q)
    rule = swift[swift.index("func isExcludedNutritionSource"):][:260]
    check("Swift rule matches the TS rule", "foodIdSources.contains(bundle)" in rule and "hasPrefix(own)" in rule)
    check("separates by source, sums", ".cumulativeSum, .separateBySource" in q)
    check("registered with the bridge",
          'CAPPluginMethod(name: "queryNutrition"' in swift
          and 'CAPPluginMethod(name: "requestNutritionReadAuthorization"' in swift)


def _run():
    for t in (test_window, test_chunks_fit_the_server_limit, test_cleared_sources, test_exclusion_rule, test_pull_guards,
              test_export_path_never_reads_imports, test_native_reads_only_the_narrow_set):
        print(t.__name__)
        t()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
