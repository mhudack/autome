#!/usr/bin/env python3
"""HUD-328: the dashboard's Body DNA card and the demoted data browser.

lib/dnaInsights.bodyDnaSummary run in node (what the card leads with), plus
source guards: the card sits on the dashboard behind a genome, the APOE
choice comes first, and "Browse the Data" is no longer a top-level tab.

`python frontend/test_body_dna_card.py`.
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
SRC = FRONTEND / "src"
failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {str(detail)[:300]}'}")
    if not cond:
        failures.append(name)


def i(id_, tier, conf="established", title=None):
    return {"id": id_, "title": title or f"t{id_}", "verdict": "v", "confidence": conf, "body": "b",
            "action": None, "sources": [], "evidence_tier": tier}


def dom(slug, *ins):
    return {"domain": slug, "label": slug.title(), "insights": list(ins)}


def summarize(domains):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "di.mjs"
        subprocess.run([str(esbuild), str(SRC / "lib/dnaInsights.ts"), "--bundle", "--format=esm",
                        "--platform=node", "--log-level=error", f"--outfile={mod}"], check=True, cwd=FRONTEND)
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\n"
                          f"const D = {json.dumps(domains)};\n"
                          "console.log(JSON.stringify(m.bodyDnaSummary(D === null ? null : { domains: D })));\n")
        return json.loads(subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout)


def _run():
    s = summarize([
        dom("cancer", i(1, "T1")),
        dom("brain", i(2, "T1", "established")),
        dom("nutrition-fitness", i(3, "T2", "likely"), i(4, "T1", "likely"), i(8, "T3")),
        dom("traits", i(5, "T2", "established")),
        dom("sleep"),
    ])
    check("counts every finding, empty domains dropped",
          s["total"] == 6 and [c["domain"] for c in s["counts"]] == ["cancer", "brain", "nutrition-fitness", "traits"], s)
    check("leads with the strongest non-risk finding", [h["id"] for h in s["highlights"]] == [5, 4], s)  # T2-established beats T1-likely
    check("only trait domains lead (never cancer or brain)", all(h["domain"] in ("traits", "nutrition-fitness", "sleep") for h in s["highlights"]), s)

    s = summarize([dom("cancer", i(1, "T1")), dom("traits", i(2, "T3"), i(3, "T2", "preliminary"), i(4, None))])
    check("early research and preliminary calls are not highlighted", s["highlights"] == [] and s["total"] == 4, s)

    s = summarize([dom("sleep", i(1, "T2", "likely"), i(2, "T2", "likely"), i(3, "T2", "likely"))])
    check("at most two, in server order on a tie", [h["id"] for h in s["highlights"]] == [1, 2], s)

    s = summarize(None)
    check("no data: nothing", s == {"total": 0, "counts": [], "highlights": []}, s)

    card = (SRC / "components/dna/BodyDnaCard.tsx").read_text()
    dash = (SRC / "pages/Dashboard.tsx").read_text()
    dna = (SRC / "pages/DNA.tsx").read_text()
    check("dashboard renders the card", "<BodyDnaCard />" in dash)
    check("card waits for a processed genome", "has_genome === true" in card and "enabled: hasGenome" in card)
    check("card asks the APOE choice first and shows no findings until it's made",
          "asking" in card and "value === 'ask'" in card and "{!asking && summary.total > 0 && (" in card and "apoe.value !== 'ask'" in card)
    check("card shows a singular count", "'1 finding'" in card)
    check("card links one tap to /dna", 'to="/dna"' in card)
    tabs = re.search(r"const mainTabs[^=]*= \[(.*?)\n\]", dna, re.S)
    tab_ids = re.findall(r"id:\s*'([^']+)'", tabs.group(1)) if tabs else []
    check("Polygenic Scores is first (default) and Browser is last on DNA",
          tab_ids == ["scores", "medications", "ancestry", "browse"], tab_ids)
    check("legacy Advanced link is removed now that Browser is a top-level tab", "data-advanced-link" not in dna)
    check("?tab=browse and source tabs open the browser", "SOURCE_IDS.has(param as SourceTab) ? 'browse'" in dna)


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
