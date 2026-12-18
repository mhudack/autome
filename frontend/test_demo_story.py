#!/usr/bin/env python3
"""The landing genome card stays in sync with the demo PGx fixture (HUD-123).

frontend/demoStory.ts derives the landing GenomeVisual's PGx calls from
backend/data/demo/pgx.json at Vite build time. This runs that real function
under node (esbuild) and checks:

  * the genome card's rows are the demo's SLCO1B1 and CYP2C9, its count is
    the fixture's, APOE and CYP2C19 are gone, and a fixture whose phenotype
    no longer fits the card's hand-written advice fails the build;
  * what buildDemoStory returns has exactly the fields the browser side declares;
  * Visuals.tsx keeps no stale alcohol-story or hardcoded PGx numbers;
  * the Docker frontend stage copies the fixtures before building.

`python frontend/test_demo_story.py`.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND = os.path.join(ROOT, "frontend")
DEMO = os.path.join(ROOT, "backend", "data", "demo")
ESBUILD = os.path.join(FRONTEND, "node_modules", ".bin", "esbuild")
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def load(name):
    with open(os.path.join(DEMO, name)) as fh:
        return json.load(fh)


def build_story(demo_dir=DEMO, expect_ok=True):
    with tempfile.TemporaryDirectory() as tmp:
        entry = os.path.join(tmp, "entry.ts")
        with open(entry, "w") as fh:
            fh.write(f"import {{ buildDemoStory }} from {json.dumps(os.path.join(FRONTEND, 'demoStory.ts'))}\n")
            fh.write("import { pathToFileURL } from 'node:url'\n")
            fh.write("console.log(JSON.stringify(buildDemoStory(pathToFileURL(process.argv[2] + '/'))))\n")
        out = os.path.join(tmp, "entry.js")
        r = subprocess.run([ESBUILD, entry, "--bundle", "--platform=node", "--format=cjs", f"--outfile={out}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-400:]}")
        run = subprocess.run(["node", out, demo_dir], capture_output=True, text=True)
        if not expect_ok:
            return run
        if run.returncode != 0:
            raise AssertionError(f"node failed: {run.stderr[-400:]}")
        return json.loads(run.stdout)


def test_genome(s):
    genes = {g["gene"]: g for g in load("pgx.json")["genes"]}
    for key, name in (("slco1b1", "SLCO1B1"), ("cyp2c9", "CYP2C9")):
        want = {"diplotype": genes[name]["diplotype"], "phenotype": genes[name]["phenotype"]}
        check(f"{name} is the demo's call", s["genome"][key] == want, s["genome"][key])
    check("gene count is the fixture's", s["genome"]["genes"] == len(genes), s["genome"]["genes"])
    with open(os.path.join(FRONTEND, "src", "pages", "landing", "Visuals.tsx")) as fh:
        src = fh.read()
    for gone in ("APOE", "CYP2C19", "*1/*17", "3 of 41", "Alzheimer"):
        check(f"Visuals.tsx has no {gone!r}", gone not in src)
    check("card count is computed", "S.genome.genes" in src)


def _mutated(tmp, name, change):
    d = os.path.join(tmp, "demo")
    shutil.copytree(DEMO, d)
    with open(os.path.join(d, name)) as fh:
        data = json.load(fh)
    change(data)
    with open(os.path.join(d, name), "w") as fh:
        json.dump(data, fh)
    return d


def test_build_fails_when_the_fixture_stops_fitting():
    def phenotype(gene, value):
        def change(data):
            next(g for g in data["genes"] if g["gene"] == gene)["phenotype"] = value
        return change

    cases = [
        ("SLCO1B1 normal function", "pgx.json", phenotype("SLCO1B1", "Normal function"), "SLCO1B1"),
        ("CYP2C9 normal metabolizer", "pgx.json", phenotype("CYP2C9", "Normal metabolizer"), "CYP2C9"),
    ]
    for label, name, change, says in cases:
        with tempfile.TemporaryDirectory() as tmp:
            r = build_story(_mutated(tmp, name, change), expect_ok=False)
            check(f"build fails: {label}", r.returncode != 0 and says in r.stderr, r.stderr[-200:])
    with tempfile.TemporaryDirectory() as tmp:
        r = build_story(_mutated(tmp, "pgx.json", phenotype("SLCO1B1", "Poor function")), expect_ok=False)
        check("build passes: SLCO1B1 poor function", r.returncode == 0, r.stderr[-200:])


def test_shape_matches_browser_side(s):
    with open(os.path.join(FRONTEND, "src", "pages", "landing", "demoStory.ts")) as fh:
        src = fh.read()
    body = src[src.index("export interface DemoStory {"):]
    body = body[: body.index("\n}\n")]
    declared = set(re.findall(r"^  (\w+):", body, re.M))
    check("built fields == declared fields", declared == set(s), f"declared {sorted(declared)} built {sorted(s)}")


def test_visuals_have_no_stale_demo_numbers():
    with open(os.path.join(FRONTEND, "src", "pages", "landing", "Visuals.tsx")) as fh:
        src = fh.read()
    for stale in ("rs4149056", "const DRINKS", "const HRV", "2.1</strong>", "40 ms", "Mar 3"):
        check(f"Visuals.tsx has no {stale!r}", stale not in src)
    check("Visuals.tsx reads DEMO_STORY", "DEMO_STORY" in src)


def test_docker_frontend_stage_has_fixtures():
    with open(os.path.join(ROOT, "Dockerfile")) as fh:
        df = fh.read()
    stage = df[: df.index("\nFROM ", df.index("AS frontend-builder"))]
    copy = stage.find("COPY backend/data/demo/ /app/backend/data/demo/")
    check("frontend stage copies the demo fixtures before building",
          copy != -1 and copy < stage.index("RUN npm run build"))


def _run():
    s = build_story()
    test_genome(s)
    test_build_fails_when_the_fixture_stops_fitting()
    test_shape_matches_browser_side(s)
    test_visuals_have_no_stale_demo_numbers()
    test_docker_frontend_stage_has_fixtures()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
