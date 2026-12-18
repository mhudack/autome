#!/usr/bin/env python3
"""Recommendations, the frontend (HUD-392).

Pure rules live in `src/lib/recommendations.ts`; this compiles them with
esbuild and runs the real functions under node, then static-checks the page.

`python frontend/test_recommendations.py`.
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


def read(rel):
    return (SRC / rel).read_text()


def strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|[^:])//[^\n]*", r"\1", src)


def run(cases):
    lib = read("lib/recommendations.ts")
    with tempfile.TemporaryDirectory() as tmp:
        mod = os.path.join(tmp, "mod.ts")
        with open(mod, "w") as fh:
            fh.write(lib + "\nconst out: any = {}\n")
            fh.write("const mk = (id: number, media_type: any, status: any, extra: any = {}) => ({id, media_type, status, title: 't' + id, ...extra}) as any\n")
            for name, expr in cases.items():
                fh.write(f"try {{ out[{json.dumps(name)}] = {expr} }} catch (e: any) {{ out[{json.dumps(name)}] = 'THREW ' + e.message }}\n")
            fh.write("console.log(JSON.stringify(out))\n")
        built = os.path.join(tmp, "mod.js")
        r = subprocess.run([str(ESBUILD), mod, "--bundle", "--platform=node", "--format=cjs",
                            f"--outfile={built}", "--log-level=error"], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"esbuild failed: {r.stderr[-600:]}")
        res = subprocess.run(["node", built], capture_output=True, text=True)
        if res.returncode != 0:
            raise AssertionError(f"node failed: {res.stderr[-600:]}")
        return json.loads(res.stdout)


def test_pure_functions():
    print("\ntest_pure_functions")
    items = ("[mk(1,'book','dropped'), mk(2,'book','done'), mk(3,'book','queued'), "
             "mk(4,'book','in_progress'), mk(5,'movie','queued'), mk(6,'book','queued')]")
    got = run({
        "order": f"groupByStatus({items}, 'book').map(g => g.status)",
        "queued_ids": f"groupByStatus({items}, 'book')[1].items.map((i: any) => i.id)",
        "movie": f"groupByStatus({items}, 'movie').map(g => g.status)",
        "tv": f"groupByStatus({items}, 'tv')",
        "null": "groupByStatus(null, 'book')",
        "rate_done": "canRate('done')", "rate_dropped": "canRate('dropped')",
        "rate_queued": "canRate('queued')", "rate_prog": "canRate('in_progress')",
        "collapsed": "[collapsedByDefault('dropped'), collapsedByDefault('done')]",
        "line": "[creatorLine({creator:'A',year:2019}), creatorLine({creator:null,year:2019}), creatorLine({creator:null,year:null}), creatorLine({creator:'A',year:null})]",
        "patch_queued": "patchBody('queued','loved','  hi ')",
        "patch_done": "patchBody('done','liked','   ')",
    })
    check("groups in status order, empty omitted",
          got["order"] == ["in_progress", "queued", "done", "dropped"])
    check("API order kept within a group", got["queued_ids"] == [3, 6])
    check("filters by media type", got["movie"] == ["queued"] and got["tv"] == [] and got["null"] == [])
    check("rating only for done/dropped",
          got["rate_done"] and got["rate_dropped"] and not got["rate_queued"] and not got["rate_prog"])
    check("only dropped collapsed", got["collapsed"] == [True, False])
    check("creator line", got["line"] == ["A · 2019", "2019", "", "A"])
    check("patch drops rating for queued, trims notes",
          got["patch_queued"] == {"status": "queued", "rating": None, "notes": "hi"})
    check("patch keeps rating for done, blank notes null",
          got["patch_done"] == {"status": "done", "rating": "liked", "notes": None})


def test_screens():
    print("\ntest_screens")
    page = strip_comments(read("pages/Recommendations.tsx"))
    hook = strip_comments(read("hooks/useRecommendations.ts"))
    routes = read("AppRoutes.tsx")
    # HUD-416: the route stays, the nav item is gone.
    check("route registered, not in the nav", 'path="/recommendations"' in routes
          and "'/recommendations'" not in strip_comments(read("components/layout/Layout.tsx")))
    check("hook hits the three endpoints", "include_dropped=true" in hook
          and "api.patch" in hook and "api.delete" in hook)
    check("delete is confirmed", "setConfirming(true)" in page and "del.mutate" in page
          and page.count("onClick={remove}") == 1 and "{confirming ? (" in page)
    check("rating section gated by canRate", "canRate(status) &&" in page)
    check("empty states", all(t in page for t in ("'No books.'", "'No movies.'", "'No TV.'")))
    check("native modal dialog closes on Escape", "<ModalDialog" in page)
    check("tabs wired to a tabpanel", 'role="tabpanel"' in page and "aria-controls" in page
          and "aria-labelledby" in page)
    check("page doesn't use analytics", "lib/analytics" not in page)


def main():
    if not ESBUILD.exists():
        print("  NOT RUN  needs frontend/node_modules (npm ci)")
        return 1
    test_pure_functions()
    test_screens()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
