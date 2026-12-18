#!/usr/bin/env python3
"""HUD-367 step 2: the collapsed insight row, rendered in node.

Each insight is a <details>; its <summary> is what a reader sees without
opening it. This renders real InsightRow output (react-dom/server, through
the esbuild vite ships) for a spread of insights and checks:

  - every mark that qualifies the verdict (tier, confidence, "Early
    research", the depth caveat, a confirmation note, a call-quality label)
    is in the summary. The test is generic: any qualifier found in the
    expanded part must also be in the summary, so a qualifier moved only
    inside the disclosure fails here.
  - the title, verdict and lead are in the summary, the lead whole (leads
    carry hedges); the body, facts, technical detail and citations are in
    the expanded part, in their order.
  - the depth figure is said once: on the row with its caveat, otherwise in
    the citations.

`python frontend/test_insight_row.py`.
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
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {str(detail)[:300]}'}")
    if not cond:
        failures.append(name)


def ins(id_, **over):
    base = {"id": id_, "title": f"Title {id_}", "verdict": f"Verdict {id_}", "confidence": "established",
            "evidence_tier": "T1", "tier_rule": "fixture", "summary": f"Lead {id_}", "body": f"Body {id_}",
            "action": None, "sources": [{"rsid": f"rs{id_}", "source": "ClinVar", "detail": None, "tier": "T1"}],
            "data_refs": [], "technical_detail": None, "what_would_change": None,
            "min_depth": 31, "mean_depth": 38}
    base.update(over)
    return base


CASES = [
    # (name, insight, muted)
    ("T1 established, good depth", ins(1), False),
    ("T2 likely, depth 14", ins(2, evidence_tier="T2", confidence="likely", min_depth=14), False),
    ("T2 likely, depth 7", ins(3, evidence_tier="T2", confidence="likely", min_depth=7), False),
    ("T3 preliminary, early research, depth 12", ins(4, evidence_tier="T3", confidence="preliminary", min_depth=12), True),
    ("no tier reads as T3", ins(5, evidence_tier=None, confidence="preliminary"), True),
    ("no depth at all", ins(6, min_depth=None, mean_depth=None), False),
    ("depth 15 is no caveat", ins(7, min_depth=15), False),
    ("depth 10 is low depth", ins(8, confidence="likely", min_depth=10), False),
    ("everything in the body", ins(9, action="Act 9", what_would_change="Change 9", technical_detail="Tech 9",
                                   data_refs=[{"label": "LDL Aug 14", "path": "/blood"}]), False),
    # The geneticist's case: a rare pathogenic call, T1 established, whose
    # only qualifier is the confirmation note on its source.
    ("T1 established, unconfirmed rare pathogenic call",
     ins(10, sources=[{"rsid": "rs10", "source": "ClinVar", "detail": None, "tier": "T1",
                       "confirmation": "unconfirmed; needs clinical confirmation"}]), False),
    ("array genotype, not clinically confirmed",
     ins(11, sources=[{"rsid": "rs11", "source": "ClinVar", "detail": None, "tier": "T1",
                       "confirmation": "Array genotype · not clinically confirmed"}]), False),
    ("capped call, low-mappability region",
     ins(12, evidence_tier="T2", confidence="likely",
         sources=[{"rsid": "rs12", "source": "ClinVar", "detail": None, "tier": "T2",
                   "call_quality": {"grade": "capped", "label": "low confidence (in HLA, a low-mappability region)"}}]), False),
    ("label already carries the unconfirmed note: said once",
     ins(13, sources=[{"rsid": "rs13", "source": "ClinVar", "detail": None, "tier": "T1",
                       "confirmation": "unconfirmed; needs clinical confirmation",
                       "call_quality": {"grade": "capped", "label": "low confidence (rare homozygous call); unconfirmed; needs clinical confirmation"}}]), False),
    ("ok call with no label adds nothing",
     ins(14, sources=[{"rsid": "rs14", "source": "ClinVar", "detail": None, "tier": "T1",
                       "call_quality": {"grade": "ok", "label": None}}]), False),
    # A qualifier that appears only in the lead.
    ("hedge only in the lead",
     ins(15, verdict="variant present — one copy",
         summary="A clinical test is needed to confirm the finding is real.", min_depth=40), False),
    ("no lead", ins(16, summary=None), False),
    # Geneticist, re-review of 07165b9: two cited calls. One's label is
    # inside the other's, so the fuller line is kept and the note said once.
    ("two calls, one label inside the other's: each call keeps its own",
     ins(17, sources=[{"rsid": "rs17", "source": "ClinVar", "detail": None, "tier": "T1",
                       "call_quality": {"grade": "capped", "label": "unconfirmed; needs clinical confirmation"}},
                      {"rsid": "rs170", "source": "ClinVar", "detail": None, "tier": "T1",
                       "call_quality": {"grade": "capped", "label": "low confidence (rare homozygous call); unconfirmed; needs clinical confirmation"}}]), False),
    ("two calls, two different labels: both on the row",
     ins(18, evidence_tier="T2", confidence="likely",
         sources=[{"rsid": "rs18", "source": "ClinVar", "detail": None, "tier": "T2",
                   "call_quality": {"grade": "capped", "label": "low confidence (in HLA, a low-mappability region)"}},
                  {"rsid": "rs180", "source": "PharmGKB", "detail": None, "tier": "T2",
                   "confirmation": "Array genotype · not clinically confirmed"}]), False),
    # HUD-373: two calls sharing a note are not merged.
    ("two calls sharing a note: one line per call",
     ins(19, sources=[{"rsid": "rs19", "source": "ClinVar", "detail": None, "tier": "T1",
                       "confirmation": "unconfirmed; needs clinical confirmation"},
                      {"rsid": "rs190", "source": "ClinVar", "detail": None, "tier": "T1",
                       "confirmation": "unconfirmed; needs clinical confirmation"}]), False),
    ("two calls, one with no rsID: named by source and position",
     ins(20, sources=[{"rsid": None, "source": "WGS", "detail": None, "tier": "T1",
                       "confirmation": "unconfirmed; needs clinical confirmation"},
                      {"rsid": "rs200", "source": "ClinVar", "detail": None, "tier": "T1"}]), False),
]


def render(cases):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    entry = (
        'import { renderToStaticMarkup } from "react-dom/server"\n'
        'import { MemoryRouter } from "react-router-dom"\n'
        'import { InsightRow } from "./src/components/dna/InsightRow"\n'
        'import { depthWarning } from "./src/lib/dnaInsights"\n'
        f"const cases = {json.dumps([[c[1], c[2]] for c in cases])}\n"
        "const html = cases.map(([insight, muted]) => renderToStaticMarkup(\n"
        "  <MemoryRouter><InsightRow insight={insight} muted={muted} /></MemoryRouter>))\n"
        "const depth = [7, 9, 10, 14, 15, 31].map((d) => depthWarning(d))\n"
        "process.stdout.write(JSON.stringify({ html, depth }))\n"
    )
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "row.cjs"
        # stdin, so imports resolve from frontend/ (its node_modules and src).
        subprocess.run([str(esbuild), "--bundle", "--format=cjs", "--platform=node", "--jsx=automatic",
                        "--loader=tsx", "--log-level=error", '--define:import.meta.env={"MODE":"test"}',
                        f"--outfile={out}"], input=entry, text=True, check=True, cwd=FRONTEND)
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
    return json.loads(res.stdout)


def split(html):
    """(summary, expanded) of one rendered row."""
    m = re.search(r"<details\b[^>]*>(<summary\b.*?</summary>)(.*)</details>", html, re.S)
    return (m.group(1), m.group(2)) if m else ("", "")


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html)).replace("&amp;", "&")


def depth_caveat(d):
    """The thresholds of lib/dnaInsights.depthWarning (HUD-322), restated
    so this test is an independent check of them."""
    if d is None:
        return None
    if d < 10:
        return "low-confidence call, unconfirmed"
    if d < 15:
        return "low depth, preliminary"
    return None


TIER_LABELS = {"T1": "Strong evidence", "T2": "Moderate evidence", "T3": "Weak evidence"}

QUALIFIER_WORDS = ["Strong evidence", "Moderate evidence", "Weak evidence",
                   "T1", "T2", "T3", "established", "likely", "preliminary", "Early research",
                   "low depth, preliminary", "low-confidence call, unconfirmed",
                   "unconfirmed; needs clinical confirmation", "not clinically confirmed", "low confidence ("]


def source_qualifiers(insight):
    """The source lines expected on the row, restated here so this test
    checks the rule, not a copy: per call, its label then its confirmation,
    a line inside a longer one from the same call dropped; never merged
    across calls; prefixed with the call's rsID when several are cited."""
    srcs = insight["sources"]
    out = []
    for n, s in enumerate(srcs, 1):
        lines = [((s.get("call_quality") or {}).get("label") or "").strip(), (s.get("confirmation") or "").strip()]
        lines = [l for i, l in enumerate(lines) if l and l not in lines[:i]]
        lines = [l for l in lines if not any(l != o and l in o for o in lines)]
        name = (s.get("rsid") or "").strip() or f"{s.get('source')} call {n}"
        out += [f"{name}: {l}" if len(srcs) > 1 else l for l in lines]
    return out


def test_rows(out):
    for (name, insight, muted), html in zip(CASES, out["html"]):
        summary_html, detail_html = split(html)
        check(f"{name}: renders a <details> with a <summary>", bool(summary_html), html[:200])
        check(f"{name}: an h3 for heading navigation, outside the summary",
              html.startswith(f'<div><h3 class="sr-only">{insight["title"]}</h3><details'), html[:120])
        s, x = text(summary_html), text(detail_html)
        tier = insight["evidence_tier"] or "T3"
        tier_label = TIER_LABELS[tier]

        # The qualifiers, each on the collapsed row (plain-language label, not T1/T2/T3).
        expected = [tier_label, insight["confidence"]]
        if muted:
            expected.append("Early research")
        caveat = depth_caveat(insight["min_depth"])
        if caveat:
            expected += [caveat, f"shallowest call {insight['min_depth']}×"]
        expected += source_qualifiers(insight)
        for q in expected:
            check(f"{name}: {q!r} is on the collapsed row", q in s, s)
        check(f"{name}: raw tier code {tier!r} is not shown on the row", tier not in s, s)
        for q in source_qualifiers(insight):
            check(f"{name}: {q!r} said once", s.count(q) == 1 and q not in x, (s, x))
        if any((src.get("call_quality") or {}).get("label") is None and not src.get("confirmation")
               for src in insight["sources"]) and not source_qualifiers(insight):
            check(f"{name}: no empty qualifier line", 'data-qualifier="call"' not in summary_html, summary_html)

        if insight["id"] == 17:
            check(f"{name}: each call keeps its own note", "rs17: unconfirmed; needs clinical confirmation" in s
                  and "rs170: low confidence (rare homozygous call); unconfirmed; needs clinical confirmation" in s, s)
        if insight["id"] == 19:
            check(f"{name}: a shared note shows once per call", s.count("unconfirmed; needs clinical confirmation") == 2, s)
        if len(insight["sources"]) == 1:
            check(f"{name}: one call, no prefix", f"{insight['sources'][0]['rsid']}:" not in s, s)

        # The lead is on the row, whole: it can hold the only hedge.
        lead = insight.get("summary")
        if lead:
            check(f"{name}: the lead is on the collapsed row, whole", lead in s and lead not in x, (s, x))
            check(f"{name}: the lead is not clamped", "line-clamp" not in summary_html and "truncate" not in summary_html)

        # Generic: a qualifier in the expanded part must be on the row too.
        # Citations carry source tiers "(ClinVar, strong evidence)"; those are
        # filing for one source, so they are stripped before this check.
        x_marks = re.sub(r"\((?:[^()]*), (?:strong|moderate|weak) evidence\)", "", x, flags=re.I)
        only_inside = [q for q in QUALIFIER_WORDS if q in x_marks and q not in s]
        check(f"{name}: no qualifier only inside the disclosure: {only_inside}", not only_inside, x_marks)
        check(f"{name}: no depth caveat inside the disclosure",
              "low depth" not in x and "low-confidence call" not in x, x)

        # What the row shows, and what it keeps for opening.
        check(f"{name}: title on the row", insight["title"] in s)
        check(f"{name}: verdict on the row", insight["verdict"] in s)
        for k in ("body", "action", "what_would_change", "technical_detail"):
            v = insight.get(k)
            if v:
                check(f"{name}: {k} only when opened", v in x and v not in s, (s, x))
        check(f"{name}: citation only when opened", f"rs{insight['id']}" in x and (f"rs{insight['id']}" not in s or len(insight["sources"]) > 1))
        check(f"{name}: Report a problem only when opened",
              "Report a problem with this" in x and "Report a problem" not in s)

        # The depth figure is said once.
        d = insight["min_depth"]
        if d is not None:
            where = s if caveat else x
            other = x if caveat else s
            check(f"{name}: shallowest call {d}× said once, {'on the row' if caveat else 'in the citations'}",
                  f"shallowest call {d}×" in where and f"shallowest call {d}×" not in other, (s, x))
        else:
            check(f"{name}: no depth figure without a depth", "shallowest call" not in s + x)

    # The existing order inside, unchanged: lead, body, facts, technical
    # detail, citations, report.
    rich = text(split(out["html"][[c[0] for c in CASES].index("everything in the body")])[1])
    order = ["Body 9", "Act 9", "LDL Aug 14", "Change 9", "Tech 9", "rs9", "Report a problem"]
    pos = [rich.find(t) for t in order]
    check(f"the expanded part keeps its order: {pos}", all(p >= 0 for p in pos) and pos == sorted(pos), rich)


def test_depth_warning(out):
    s0, _ = split(out["html"][0])
    check("the row reads title, marks, verdict, qualifiers, lead",
          [text(s0).find(t) for t in ("Title 1", "Strong evidence", "Verdict 1", "Lead 1")] == sorted(
              text(s0).find(t) for t in ("Title 1", "Strong evidence", "Verdict 1", "Lead 1")), text(s0))
    check("depthWarning thresholds (7, 9, 10, 14, 15, 31)", out["depth"] == [
        "low-confidence call, unconfirmed", "low-confidence call, unconfirmed",
        "low depth, preliminary", "low depth, preliminary", None, None], out["depth"])


def _run():
    out = render(CASES)
    test_rows(out)
    test_depth_warning(out)


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
