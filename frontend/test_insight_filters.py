#!/usr/bin/env python3
"""HUD-367: lib/dnaInsights.visibleInsights and parseHighlight, run in node.

What the insights list shows under ?domain=, "Strong evidence only" and
?highlight=, including the cases QA named: a highlighted T3 insight with
strong-only on, a highlight in a filtered-out domain, a stale id, and a
non-numeric id.

`python frontend/test_insight_filters.py`.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent
failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {str(detail)[:300]}'}")
    if not cond:
        failures.append(name)


def i(id_, tier):
    return {"id": id_, "title": f"t{id_}", "verdict": "v", "confidence": "likely", "body": "b",
            "action": None, "sources": [], "evidence_tier": tier}


DATA = {"domains": [
    {"domain": "meds", "label": "Medications", "insights": [i(1, "T1"), i(2, "T2"), i(3, "T3")]},
    {"domain": "heart", "label": "Heart", "insights": [i(4, "T1"), i(5, "T3"), i(6, None)]},
    {"domain": "traits", "label": "Traits", "insights": [i(7, "T3")]},
]}


def run_js(body):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    with tempfile.TemporaryDirectory() as d:
        mod = Path(d) / "di.mjs"
        subprocess.run([str(esbuild), str(FRONTEND / "src/lib/dnaInsights.ts"), "--bundle", "--format=esm",
                        "--platform=node", "--log-level=error", f"--outfile={mod}"], check=True, cwd=FRONTEND)
        runner = Path(d) / "run.mjs"
        runner.write_text(f"import * as m from {json.dumps(str(mod))};\nconst DATA = {json.dumps(DATA)};\n{body}")
        return json.loads(subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout)


CASES = {
    "all": {"activeDomain": None, "strongOnly": False, "highlightId": None},
    "strong": {"activeDomain": None, "strongOnly": True, "highlightId": None},
    "strong+T3 highlight": {"activeDomain": None, "strongOnly": True, "highlightId": 5},
    "strong+T1 highlight": {"activeDomain": None, "strongOnly": True, "highlightId": 4},
    "domain meds": {"activeDomain": "meds", "strongOnly": False, "highlightId": None},
    "domain meds+highlight in heart": {"activeDomain": "meds", "strongOnly": False, "highlightId": 4},
    "domain meds+strong+T3 highlight in traits": {"activeDomain": "meds", "strongOnly": True, "highlightId": 7},
    "stale id": {"activeDomain": None, "strongOnly": True, "highlightId": 999},
    "stale id in a domain": {"activeDomain": "meds", "strongOnly": False, "highlightId": 999},
    "unknown domain": {"activeDomain": "nope", "strongOnly": False, "highlightId": None},
    "no data": None,
}


def shape(v):
    return {"domains": {d["domain"]: {"strong": [x["id"] for x in d["strong"]], "early": [x["id"] for x in d["early"]]}
                        for d in v["domains"]},
            "order": [d["domain"] for d in v["domains"]],
            "countT3": v["countT3"], "hiddenEarly": v["hiddenEarly"],
            "highlighted": v["highlighted"]["id"] if v["highlighted"] else None}


def _run():
    body = "const cases = " + json.dumps(CASES) + ";\n" + (
        "const out = {};\n"
        "for (const [k, o] of Object.entries(cases)) out[k] = o === null\n"
        "  ? m.visibleInsights(null, { activeDomain: null, strongOnly: true, highlightId: 1 })\n"
        "  : m.visibleInsights(DATA, o);\n"
        "const hl = ['5', ' 7 ', 'abc', '', '0', '-3', '1.5', '7e2', '1; drop', '99999999999999999999', '9007199254740993', null]\n"
        "  .map((p) => m.parseHighlight(p));\n"
        "const REC_CARD = {\n"
        "  topic: 'iron', label: 'Iron',\n"
        "  findings: [\n"
        "    { insight_id: 1, title: 'Absorb too much iron', direction: 'high', confidence: 'established', evidence_tier: 'T1', summary: 'HFE high', role: 'stronger' },\n"
        "    { insight_id: 5, title: 'Iron runs low', direction: 'low', confidence: 'preliminary', evidence_tier: 'T3', summary: 'Low ferritin', role: 'weaker' },\n"
        "  ],\n"
        "  labs: [{ marker: 'Ferritin', value: 12, unit: 'ug/L', reference_low: 30, reference_high: 300, date: '2026-10-01', status: 'low' }],\n"
        "  lab_agrees_with: 5, explanation: 'Lab agrees with low.', next_step: 'Repeat iron panel.'\n"
        "};\n"
        "const REC = { ...DATA, reconciliations: [REC_CARD] };\n"
        "const rec = {\n"
        "  plain: m.visibleInsights(REC, { activeDomain: null, strongOnly: false, highlightId: null }),\n"
        "  linked: m.visibleInsights(REC, { activeDomain: null, strongOnly: false, highlightId: 1 }),\n"
        "  meds: m.visibleInsights(REC, { activeDomain: 'meds', strongOnly: false, highlightId: null }),\n"
        "  strong: m.visibleInsights(REC, { activeDomain: null, strongOnly: true, highlightId: null }),\n"
        "  none: m.visibleInsights({ ...DATA, reconciliations: [] }, { activeDomain: null, strongOnly: false, highlightId: null }),\n"
        "};\n"
        "const recCards = {\n"
        "  all: m.visibleReconciliations(REC, {}),\n"
        "  domainHit: m.visibleReconciliations(REC, { activeDomain: 'heart' }),\n"
        "  domainMiss: m.visibleReconciliations(REC, { activeDomain: 'traits' }),\n"
        "  queryHit: m.visibleReconciliations(REC, { query: 'ferritin' }),\n"
        "  queryMiss: m.visibleReconciliations(REC, { query: 'caffeine' }),\n"
        "  labHit: m.visibleReconciliations(REC, { labLinkedOnly: true }),\n"
        "  noLabMiss: m.visibleReconciliations({ ...DATA, reconciliations: [{ ...REC_CARD, labs: [] }] }, { labLinkedOnly: true }),\n"
        "  priorityIds: m.groupInsightsByPriority(rec.plain.domains, { trackedByTitle: new Map(), reviewedKeys: new Set(), highlightId: null })\n"
        "    .flatMap((g) => [...g.strong, ...g.early].map((x) => x.insight.id)),\n"
        "};\n"
        "console.log(JSON.stringify({ out, hl, rec, recCards }));\n")
    r = run_js(body)
    out = {k: shape(v) for k, v in r["out"].items()}

    rec = {k: shape(v) for k, v in r["rec"].items()}
    check("reconciled rows are not also rows", rec["plain"]["domains"]["meds"]["strong"] == [2]
          and rec["plain"]["domains"]["heart"]["early"] == [6], rec["plain"])
    check("a link to a reconciled insight still shows it", 1 in rec["linked"]["domains"]["meds"]["strong"], rec["linked"])
    check("a domain filter keeps the card's findings out of the list, not the page", rec["meds"]["domains"]["meds"]["strong"] == [2], rec["meds"])
    check("strong-only counts only visible early rows", rec["strong"]["hiddenEarly"] == 3, rec["strong"])
    check("no reconciliations: unchanged", rec["none"] == out["all"], rec["none"])
    rc = r["recCards"]
    check("visibleReconciliations keeps card on All and matching domain, hides on unrelated domain",
          len(rc["all"]) == 1 and len(rc["domainHit"]) == 1 and len(rc["domainMiss"]) == 0, rc)
    check("visibleReconciliations matches query on marker/text and hides on unrelated query",
          len(rc["queryHit"]) == 1 and len(rc["queryMiss"]) == 0, rc)
    check("visibleReconciliations respects labLinkedOnly",
          len(rc["labHit"]) == 1 and len(rc["noLabMiss"]) == 0, rc)
    check("By priority view does not duplicate reconciled insight ids",
          1 not in rc["priorityIds"] and 5 not in rc["priorityIds"], rc["priorityIds"])

    a = out["all"]
    check("all: every domain, server order", a["order"] == ["meds", "heart", "traits"], a)
    check("all: T3 and untiered are early research", a["domains"]["heart"] == {"strong": [4], "early": [5, 6]}, a)
    check("all: countT3 counts every T3 (untiered too)", a["countT3"] == 4, a)
    check("all: nothing hidden", a["hiddenEarly"] == 0, a)

    s = out["strong"]
    check("strong: no early research shown", all(not d["early"] for d in s["domains"].values()), s)
    check("strong: a domain left empty is dropped", "traits" not in s["domains"], s)
    check("strong: hides all four", s["hiddenEarly"] == 4, s)

    h = out["strong+T3 highlight"]
    check("strong + T3 highlight: that insight shows", h["domains"]["heart"]["early"] == [5], h)
    check("strong + T3 highlight: only that one", h["domains"]["meds"]["early"] == [], h)
    check("strong + T3 highlight: the rest counted hidden", h["hiddenEarly"] == 3, h)
    check("strong + T3 highlight: resolved", h["highlighted"] == 5, h)

    t1 = out["strong+T1 highlight"]
    check("strong + T1 highlight: no early research revealed", t1["hiddenEarly"] == 4 and t1["domains"]["heart"]["early"] == [], t1)

    dm = out["domain meds"]
    check("domain: only that domain", dm["order"] == ["meds"], dm)

    dh = out["domain meds+highlight in heart"]
    check("domain + highlight elsewhere: the highlight's domain still shows", dh["order"] == ["meds", "heart"], dh)

    dsh = out["domain meds+strong+T3 highlight in traits"]
    check("domain + strong + T3 highlight in another domain: it shows, alone",
          dsh["order"] == ["meds", "traits"] and dsh["domains"]["traits"] == {"strong": [], "early": [7]}, dsh)
    check("…hidden counts what those domains hide (meds' one)", dsh["hiddenEarly"] == 1, dsh)

    st = out["stale id"]
    check("stale id: changes nothing", st["highlighted"] is None and st["hiddenEarly"] == 4
          and st["domains"] == s["domains"], st)
    check("stale id in a domain: the domain filter holds", out["stale id in a domain"]["order"] == ["meds"])
    check("unknown domain: empty", out["unknown domain"]["order"] == [], out["unknown domain"])
    nd = out["no data"]
    check("no data: empty, zero counts", nd["order"] == [] and nd["countT3"] == 0 and nd["hiddenEarly"] == 0, nd)

    # 9007199254740993 passes the 16-digit regex; only isSafeInteger stops it (QA).
    check("parseHighlight: positive safe integers only, trimmed",
          r["hl"] == [5, 7, None, None, None, None, None, None, None, None, None, None], r["hl"])


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
