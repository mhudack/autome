#!/usr/bin/env python3
"""HUD-367 / HUD-445: the order, tab boundaries, APOE Band 1 card, and URL
permalinks of /dna, rendered in node.

Renders the real InsightsSection (Brief), MedicationsInsightsSection
(Medications), and CpicDiplotypes (react-dom/server, through the esbuild vite
ships) with the insights, PharmCAT, APOE, QC and preference queries already
answered, and checks:

  - on the Brief tab (`InsightsSection`), non-medication body systems render
    in the exact order the API sends them (no Medications), with zero legacy
    All findings / DnaOverviewSlab / Technical mode / Regenerate chrome;
  - APOE renders as a regular card in Band 1 ("What stands out for you") ONLY
    when disclosed (or a muted hidden card when preference is 'hide'), and
    renders nothing when unchosen ('ask') or no genome — zero leaks even if
    cached — and NEVER renders on the Medications tab;
  - URL permalinks (`?finding=`, `?highlight=`, `?system=`, `?domain=`,
    `?apoe=1`) automatically open the corresponding slide-over drawer;
  - on the Medications tab (`MedicationsInsightsSection`), one clean unified
    search + Clinician PGx card toggle leads, followed by drug-first medication
    profile cards, clean medication findings, and one collapsed technical
    reference `<details data-module="cpic-technical-reference">`;
  - CpicDiplotypes preserves every row, ref-filled copy, slashBreaks, and
    phone report picker;
  - saving the APOE choice leaves no genome answer in the cache.

`python frontend/test_dna_order.py`.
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


def insight(id_, domain):
    return {"id": id_, "domain": domain, "title": f"Title {id_}", "verdict": f"Verdict {id_}",
            "confidence": "established", "evidence_tier": "T1", "tier_rule": "fixture",
            "summary": f"Lead {id_}", "body": f"Body {id_}", "action": None,
            "sources": [{"rsid": f"rs{id_}", "source": "PharmCAT", "detail": None, "tier": "T1"}],
            "data_refs": [], "technical_detail": None, "what_would_change": None,
            "min_depth": 31, "mean_depth": 38}


LABELS = {"medications": "Medications", "heart-metabolic": "Heart & Metabolic", "brain": "Brain & Nervous System",
          "cancer": "Cancer Risk"}


def insights(*slugs):
    return {"status": "complete", "progress": 100, "progress_message": None, "error_code": None,
            "started_at": None, "cancel_requested": False, "generated_at": "2026-10-14 10:00:00",
            "domains": [{"domain": s, "label": LABELS[s], "insights": [insight(i * 10 + 1, s)]}
                        for i, s in enumerate(slugs)],
            "gwas_tail": {"associations": 0, "traits": 0, "excluded_traits": 0},
            "apoe_hidden": False, "email_pending": False}


def gene(name, diplotype, phenotype, status="called", missing=0, depth_ok=True, bundle=None):
    return {"id": 100 + sum(map(ord, name)), "gene": name, "diplotype": diplotype, "phenotype": phenotype,
            "status": status, "bundle_diplotype": bundle, "n_positions_missing": missing,
            "missing_depth_ok": depth_ok, "missing_min_depth": 24 if depth_ok else None}


PHARMCAT = {
    "genes": [gene("CYP2C19", "*1/*17", "Rapid Metabolizer", missing=3, bundle="*1/*1"),
              gene("SLCO1B1", "*1/*1", "Normal Function"),
              gene("DPYD", "Reference/Reference", "Normal Metabolizer", missing=2, depth_ok=False),
              gene("CYP3A4", "*1/*22", None, status="ambiguous")],
    "recommendations": [], "counts": {"genes": 4, "recommendations": 9},
    "generated_at": "2026-10-14T10:00:00Z", "input_source": "VCF", "not_callable": ["CYP2D6"], "coverage": None,
}

SITES = {"rs429358": {"chrom": "chr19", "pos": 44908684, "genotype": "T/T", "depth": 38, "basis": "38 reads",
                      "status": "hom_ref"},
         "rs7412": {"chrom": "chr19", "pos": 44908822, "genotype": "C/C", "depth": 41, "basis": "41 reads",
                    "status": "hom_ref"}}
APOE_SHOWN = {"status": "called", "diplotype": "FIXTURE-DIPLOTYPE", "note": None, "summary": None,
              "sites": SITES, "genome": {"source": "vcf"}, "state": "called", "disclosure": "show"}
APOE_HIDE = {"status": "hidden_by_preference", "diplotype": None, "note": None, "summary": None, "sites": {},
             "genome": {"source": "vcf"}, "state": "hidden_by_preference", "disclosure": "hide"}
APOE_ASK = dict(APOE_HIDE, disclosure="ask")
APOE_CHIP = {"status": "not_determined", "diplotype": None, "note": None, "summary": None,
             "sites": {"rs429358": {"chrom": "chr19", "pos": 44908684, "genotype": None, "depth": None,
                                    "basis": "not on this chip", "status": "not_assayed"},
                       "rs7412": dict(SITES["rs7412"], depth=None)},
             "genome": {"source": "array"}, "state": "not_determined", "disclosure": "show"}
APOE_NO_GENOME = {"status": "no_genome", "diplotype": None, "note": None, "summary": None, "sites": {},
                  "genome": None, "state": "not_determined", "disclosure": "hide"}
ERROR = "ERROR"

EMPTY_PHARMCAT = {
    "genes": [], "recommendations": [], "counts": {"genes": 0, "recommendations": 0},
    "generated_at": None, "input_source": "VCF", "not_callable": [], "coverage": None,
}

MEDS_WITH_T3 = {
    "status": "complete", "progress": 100, "progress_message": None, "error_code": None,
    "started_at": None, "cancel_requested": False, "generated_at": "2026-10-14 10:00:00",
    "domains": [{
        "domain": "medications",
        "label": "Medications",
        "insights": [
            insight(81, "medications"),
            dict(insight(82, "medications"), evidence_tier="T3", confidence="preliminary"),
        ],
    }],
    "gwas_tail": {"associations": 0, "traits": 0, "excluded_traits": 0},
    "apoe_hidden": False, "email_pending": False,
}

PREF = {"show": {"genome.apoe_disclosure": "show"}, "hide": {"genome.apoe_disclosure": "hide"}, "ask": {}}

CASES = [
    # Brief tab cases (including APOE card + permalink drawers)
    ("brief, shown", "brief", "/dna", insights("medications", "heart-metabolic", "brain", "cancer"), APOE_SHOWN, "show"),
    ("brief, reversed", "brief", "/dna", insights("cancer", "brain", "heart-metabolic", "medications"), APOE_SHOWN, "show"),
    ("brief, apoe drawer", "brief", "/dna?apoe=1", insights("medications", "brain"), APOE_SHOWN, "show"),
    ("brief, finding permalink", "brief", "/dna?highlight=11", insights("medications", "heart-metabolic"), APOE_SHOWN, "show"),
    ("brief, system permalink", "brief", "/dna?system=brain", insights("medications", "brain"), APOE_SHOWN, "show"),
    ("brief, hidden", "brief", "/dna", insights("medications", "brain"), APOE_HIDE, "hide"),
    ("brief, not chosen", "brief", "/dna", insights("medications", "brain"), APOE_ASK, "ask"),
    ("brief, cached now hidden", "brief", "/dna", insights("medications", "brain"), APOE_SHOWN, "hide"),
    ("brief, cached now unchosen", "brief", "/dna", insights("medications", "brain"), APOE_SHOWN, "ask"),
    ("brief, chip unread site", "brief", "/dna", insights("medications", "brain"), APOE_CHIP, "show"),
    ("brief, Medications only", "brief", "/dna", insights("medications"), APOE_SHOWN, "show"),
    ("brief, no insights", "brief", "/dna", insights(), APOE_SHOWN, "show"),
    ("no genome, hidden", "brief", "/dna", insights(), APOE_NO_GENOME, "hide"),
    ("no genome, shown", "brief", "/dna", insights(), APOE_NO_GENOME, "show"),
    ("no genome, not chosen", "brief", "/dna", insights(), APOE_NO_GENOME, "ask"),
    # Medications tab cases
    ("medications tab", "medications", "/dna?tab=medications", insights("medications", "brain"), APOE_SHOWN, "show"),
    ("medications legacy url", "medications", "/dna?tab=insights&domain=medications", insights("medications", "brain"), APOE_SHOWN, "show"),
    ("medications tab, no med insights", "medications", "/dna?tab=medications", insights("heart-metabolic", "cancer"), APOE_SHOWN, "show"),
    ("medications tab, no insights", "medications", "/dna?tab=medications", insights(), APOE_SHOWN, "show"),
    ("medications tab, empty pharmcat", "medications", "/dna?tab=medications", insights("heart-metabolic"), APOE_SHOWN, "show", EMPTY_PHARMCAT),
    ("medications tab, t3 highlighted", "medications", "/dna?tab=medications&highlight=82", MEDS_WITH_T3, APOE_SHOWN, "show"),
    # Fetch failures
    ("apoe failed, not chosen", "brief", "/dna", insights("medications", "brain"), ERROR, "ask"),
    ("apoe failed, shown", "brief", "/dna", insights("medications", "brain"), ERROR, "show"),
    ("apoe failed, hidden", "brief", "/dna", insights("medications", "brain"), ERROR, "hide"),
    ("cpic failed on meds", "medications", "/dna?tab=medications", insights("medications", "brain"), APOE_SHOWN, "show", ERROR),
    ("cpic failed on brief", "brief", "/dna", insights("medications", "brain"), APOE_SHOWN, "show", ERROR),
    ("insights failed on meds", "medications", "/dna?tab=medications", ERROR, APOE_SHOWN, "show", PHARMCAT),
    # Standalone CpicDiplotypes component invariants
    ("cpic component", "cpic", "/dna?tab=medications", insights(), APOE_SHOWN, "show", PHARMCAT),
]


def render(cases):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    payload = [{"tab": c[1], "url": c[2], "insights": c[3], "apoe": c[4], "prefs": PREF[c[5]],
                "pharmcat": c[6] if len(c) > 6 else PHARMCAT} for c in cases]
    entry = (
        'import { renderToStaticMarkup } from "react-dom/server"\n'
        'import { MemoryRouter } from "react-router-dom"\n'
        'import { QueryClient, QueryClientProvider } from "@tanstack/react-query"\n'
        'import { InsightsSection, MedicationsInsightsSection } from "./src/components/dna/Insights"\n'
        'import { CpicDiplotypes } from "./src/components/genome/CpicDiplotypes"\n'
        'import { INSIGHTS_QUERY_KEY } from "./src/lib/dnaInsights"\n'
        f"const cases = {json.dumps(payload)}\n"
        "const html = cases.map((c) => {\n"
        "  globalThis.localStorage = { getItem: () => null, setItem: () => {} }\n"
        "  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, retryOnMount: false, staleTime: Infinity } } })\n"
        "  const put = (key, v) => v === 'ERROR'\n"
        "    ? qc.getQueryCache().build(qc, { queryKey: key }).setState({ status: 'error', error: new Error('fixture'), fetchStatus: 'idle' })\n"
        "    : qc.setQueryData(key, v)\n"
        "  put(INSIGHTS_QUERY_KEY, c.insights)\n"
        "  put(['genome', 'pharmcat'], c.pharmcat)\n"
        "  put(['genome', 'apoe'], c.apoe)\n"
        "  qc.setQueryData(['genome', 'qc'], { status: 'pass', failures: [] })\n"
        "  qc.setQueryData(['preferences'], { ...c.prefs })\n"
        "  const view =\n"
        "    c.tab === 'medications' ? <MedicationsInsightsSection />\n"
        "    : c.tab === 'cpic' ? <CpicDiplotypes hideSearch />\n"
        "    : <InsightsSection />\n"
        "  return renderToStaticMarkup(\n"
        "    <QueryClientProvider client={qc}><MemoryRouter initialEntries={[c.url]}>\n"
        "      {view}\n"
        "    </MemoryRouter></QueryClientProvider>)\n"
        "})\n"
        "process.stdout.write(JSON.stringify(html))\n"
    )
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "order.cjs"
        subprocess.run([str(esbuild), "--bundle", "--format=cjs", "--platform=node", "--jsx=automatic",
                        "--loader=tsx", "--log-level=error", '--define:import.meta.env={"MODE":"test"}',
                        f"--outfile={out}"], input=entry, text=True, check=True, cwd=FRONTEND)
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True)
    return dict(zip([c[0] for c in cases], json.loads(res.stdout)))


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&amp;", "&")


def module(html, name):
    m = re.search(rf'<section\b[^>]*data-module="{name}"', html)
    if not m:
        return None
    depth = 0
    for t in re.finditer(r"<section\b|</section>", html[m.start():]):
        depth += 1 if t.group(0) != "</section>" else -1
        if depth == 0:
            return (m.start(), m.start() + t.end())
    return (m.start(), len(html))


def brief_system_cards(html):
    span = module(html, "body-system-directory")
    if not span:
        return []
    sub = html[span[0]:span[1]]
    labels = [lbl.replace("&amp;", "&") for lbl in re.findall(r"<h3[^>]*>([^<]+)</h3>", sub)]
    return [lbl for lbl in labels if lbl in LABELS.values()]


def test_order_and_permalinks(out):
    check("Brief tab renders non-medication body systems in server order (no Medications)",
          brief_system_cards(out["brief, shown"]) == ["Heart & Metabolic", "Brain & Nervous System", "Cancer Risk"],
          brief_system_cards(out["brief, shown"]))
    check("Brief tab never re-sorts the server's order",
          brief_system_cards(out["brief, reversed"]) == ["Cancer Risk", "Brain & Nervous System", "Heart & Metabolic"],
          brief_system_cards(out["brief, reversed"]))
    check("Brief tab has no legacy DnaOverviewSlab, no All findings / Technical mode / Regenerate, and no CPIC/DrugLookup",
          'data-summary="dna-overview"' not in out["brief, shown"]
          and "Clinical Brief" not in text(out["brief, shown"])
          and "Technical mode" not in text(out["brief, shown"])
          and "Regenerate" not in text(out["brief, shown"])
          and module(out["brief, shown"], "cpic") is None
          and module(out["brief, shown"], "drug-lookup") is None)
    check("Brief ?highlight= permalink automatically opens the finding slide-over drawer",
          '<dialog ' in out["brief, finding permalink"] and "Body 11" in text(out["brief, finding permalink"]))
    check("Brief ?system= permalink automatically opens the body-system drawer",
          '<dialog ' in out["brief, system permalink"] and "Brain & Nervous System" in text(out["brief, system permalink"]))
    check("Brief ?apoe=1 permalink opens the APOE drawer with defining sites and read depths",
          '<dialog ' in out["brief, apoe drawer"]
          and "FIXTURE-DIPLOTYPE" in text(out["brief, apoe drawer"])
          and "rs429358" in text(out["brief, apoe drawer"])
          and "38×" in text(out["brief, apoe drawer"])
          and "41×" in text(out["brief, apoe drawer"]))


def test_medications_layout(out):
    for name in ("medications tab", "medications legacy url"):
        h = out[name]
        t = text(h)
        check(f"{name}: shows drug-first heading, medication profiles, findings, and collapsed CPIC reference",
              "Medications you process differently" in t
              and 'data-module="medication-profiles"' in h
              and 'data-module="medication-findings"' in h
              and '<details data-module="cpic-technical-reference"' in h
              and "Clinician PGx card" in t, t[:300])
        check(f"{name}: no dead Technical mode bar and no duplicate expanded Medication genetics card",
              "data-medications-controls" not in h
              and "Technical mode" not in t
              and module(h, "cpic") is None)
        check(f"{name}: no APOE card and no Brain findings",
              module(h, "apoe") is None and "Brain & Nervous System" not in t)
        check(f"{name}: collapsed CPIC reference includes all genes, bundle disagreement, unconfirmed ref-fill, and not-callable",
              all(g["gene"] in t for g in PHARMCAT["genes"])
              and "≠ bundle *1/*1" in t
              and "2 filled as reference, not confirmed by read depth" in t
              and "CYP2D6" in t, t[:500])

    for name in ("medications tab, no med insights", "medications tab, no insights"):
        h = out[name]
        check(f"{name}: medication profiles and collapsed CPIC reference still show",
              'data-module="medication-profiles"' in h
              and '<details data-module="cpic-technical-reference"' in h)


def test_fetch_failures(out):
    h = out["apoe failed, not chosen"]
    check("APOE failed, not chosen: nothing, never 'didn't load'",
          module(h, "apoe") is None and "APOE didn" not in h)
    h = out["apoe failed, shown"]
    m = module(h, "apoe")
    check("APOE failed, shown: 'APOE didn't load.'", m is not None and "APOE didn't load." in
          text(h[m[0]:m[1]]).replace("&#x27;", "'"), text(h[m[0]:m[1]]) if m else None)
    h = out["apoe failed, hidden"]
    m = module(h, "apoe")
    check("APOE failed, hidden: the hidden line", m is not None and
          "Hidden by your APOE preference." in text(h[m[0]:m[1]]) and "didn" not in text(h[m[0]:m[1]]))
    h = out["cpic failed on meds"]
    ht = text(h).replace("&#x27;", "'")
    check("CPIC failed on Medications tab: 'CPIC diplotypes didn't load.'",
          "CPIC diplotypes didn't load." in ht, ht[:300])
    check("CPIC failed on Brief tab: APOE still shows", module(out["cpic failed on brief"], "apoe") is not None)
    h = out["insights failed on meds"]
    ht = text(h).replace("&#x27;", "'")
    check("insights failed on Medications tab: profiles, error state, and CPIC reference all show",
          'data-module="medication-profiles"' in h
          and 'data-module="cpic-technical-reference"' in h
          and "Insights didn't load." in ht and "Try again" in ht, ht[:400])


def test_medications_edge_states(out):
    h = out["medications tab, empty pharmcat"]
    check("Medications tab with no med insights and empty PharmCAT shows empty state (never blank)",
          "No medication findings or CPIC calls on record." in text(h), text(h)[:300])

    h = out["medications tab, t3 highlighted"]
    t = text(h)
    check("Medications tab lists medication findings and opens highlighted T3 insight drawer",
          "Title 81" in t and "Title 82" in t and '<dialog ' in h and "Body 82" in t, t[:400])

    h = out["brief, Medications only"]
    check("brief, Medications only: points to the Medications tab and still shows APOE card",
          "Medication findings are on the Medications tab." in text(h)
          and 'href="/dna?tab=medications"' in h
          and module(h, "apoe") is not None, text(h)[:300])


def test_dna_tab_resolver():
    res = node(
        'import { resolveDnaTab } from "./src/pages/DNA"\n'
        'const qs = [\n'
        '  "", "?tab=browse", "?tab=clinical", "?tab=gwas",\n'
        '  "?tab=medications", "?tab=insights&domain=medications&highlight=12",\n'
        '  "?domain=medications", "?tab=overview&domain=medications", "?tab=scores&domain=medications",\n'
        '  "?tab=ancestry", "?tab=scores"\n'
        ']\n'
        'process.stdout.write(JSON.stringify(qs.map((q) => resolveDnaTab(new URLSearchParams(q)))), () => process.exit(0))\n'
    )
    want = [
        "scores", "browse", "browse", "browse",
        "medications", "medications",
        "medications", "medications", "scores",
        "ancestry", "scores",
    ]
    check("resolveDnaTab routes Polygenic Scores (default), browser (?tab=browse + source tabs), medications (including legacy domain=medications), and ancestry",
          res == want, res)


def cpic_html(out):
    return out["cpic component"]


def test_cpic_rows(out):
    c = cpic_html(out)
    rows = re.findall(r'data-row="cpic"', c)
    check("CpicDiplotypes: every gene is a row, nothing filtered out", len(rows) == len(PHARMCAT["genes"]), len(rows))
    t = text(c)
    for g in PHARMCAT["genes"]:
        check(f"CpicDiplotypes: {g['gene']} is listed", g["gene"] in t)
    for needle in ("Rapid Metabolizer", "Normal Function", "Normal Metabolizer"):
        check(f"CpicDiplotypes: phenotype {needle!r} on its row", needle in t)
    check("CpicDiplotypes: call status on its row", "ambiguous" in t and "called" in t)
    check("CpicDiplotypes: a bundle that disagrees is marked on its row", "≠ bundle *1/*1" in t, t)
    check("CpicDiplotypes: not-callable genes are named", "Not callable from this input" in t and "CYP2D6" in t)
    check("CpicDiplotypes: diplotype breaks only after a slash", "Reference/<wbr/>Reference" in c, c[:400])
    check("CpicDiplotypes: a phone row is three columns: gene, diplotype, phenotype",
          "grid-cols-[4.5rem_minmax(0,6.5rem)_minmax(0,1fr)]" in c)


def test_ref_filled_in_words(out):
    c = cpic_html(out)
    marks = dict((text(m.group(2)).strip(), m.group(1)) for m in
                 re.finditer(r'<span data-mark="ref-filled" class="([^"]*)"[^>]*>(.*?)</span>', c))
    check("confirmed by depth: '3 ref-filled', muted",
          "3 ref-filled" in marks and "text-neutral-400" in marks["3 ref-filled"], marks)
    unconf = "2 filled as reference, not confirmed by read depth"
    check("unconfirmed: said in words on the row", unconf in marks, marks)
    if unconf in marks:
        check("unconfirmed: in ink, darker than the 'called' mark",
              "text-neutral-900" in marks[unconf] and "font-medium" in marks[unconf], marks[unconf])
    check("no tooltip-only '?' mark", "ref-filled ?" not in text(c))


def test_report_links(out):
    c = cpic_html(out)
    links = re.findall(r"<button[^>]*>Report a problem with this</button>", c)
    check("from sm, every row keeps its report link", len(links) == len(PHARMCAT["genes"]), len(links))
    check("below sm, the per-row links are hidden", links and all("hidden sm:block" in l for l in links), links[:1])
    foot = re.search(r'<div class="sm:hidden[^"]*" data-report="cpic">(.*?)</div>', c, re.S)
    check("below sm, one picker at the card's foot", foot is not None and c.count('data-report="cpic"') == 1)
    if foot:
        opts = re.findall(r'<option value="(\d*)"[^>]*>([^<]*)</option>', foot.group(1))
        check("the picker says what it does", ("", "Report a problem with a call") in opts, opts)
        want = [(str(g["id"]), g["gene"]) for g in PHARMCAT["genes"]]
        check("one option per gene, valued by its pharmcat_diplotypes id", opts[1:] == want, opts)
    src = (FRONTEND / "src/components/genome/CpicDiplotypes.tsx").read_text()
    check("the picker files pharmcat_diplotypes with the row's id and label",
          "{ table: 'pharmcat_diplotypes', id: g.id as number, label: callLabel(g) }" in src)


APOE_LEAKS = ("FIXTURE-DIPLOTYPE", "rs429358", "rs7412", "T/T", "C/C", "44,908")


def test_apoe(out):
    h = out["brief, shown"]
    apoe = module(h, "apoe")
    check("Brief, shown: renders APOE as a regular card in Band 1", apoe is not None)
    if apoe:
        a = text(h[apoe[0]:apoe[1]])
        check("chosen: the result shows on the APOE card", "FIXTURE-DIPLOTYPE" in a and "rs429358" in a, a)
        check("chosen: no hidden line", "Hidden by your APOE preference" not in a)
        check("chosen: each site's read depth", "38×" in a and "41×" in a, a)
    h = out["brief, chip unread site"]
    m = module(h, "apoe")
    a = text(h[m[0]:m[1]]) if m else ""
    check("chip: the unread site is named and APOE not determined", "rs429358 not assayed; APOE not determined" in a, a)
    check("chip: the unread site reads 'Not tested by your chip'", "Not tested by your chip" in a, a)
    check("chip: no depth on a chip", "×" not in a and "depth unknown" not in a, a)
    check("medications tab: no APOE card", module(out["medications tab"], "apoe") is None)
    check("medications legacy url: no APOE card", module(out["medications legacy url"], "apoe") is None)
    for name in ("no genome, hidden", "no genome, shown", "no genome, not chosen"):
        h = out[name]
        check(f"{name}: no APOE card, no hidden line",
              module(h, "apoe") is None and "Hidden by your APOE preference" not in h)

    check("no insights on Brief tab: APOE card still shows", module(out["brief, no insights"], "apoe") is not None)

    hid = out["brief, hidden"]
    m = module(hid, "apoe")
    check("hidden: disabled APOE card with the hidden line", m is not None and
          "Hidden by your APOE preference." in text(hid[m[0]:m[1]]))
    check("hidden: no result anywhere", not any(x in hid for x in APOE_LEAKS))

    ask = out["brief, not chosen"]
    check("not chosen: no APOE card (ApoeChoice banner handles it)", module(ask, "apoe") is None)
    check("not chosen: no result, no hidden line",
          not any(x in ask for x in APOE_LEAKS) and "Hidden by your APOE preference" not in ask)

    h = out["brief, cached now hidden"]
    m = module(h, "apoe")
    check("cached result, now hidden: the hidden line", m is not None and
          "Hidden by your APOE preference." in text(h[m[0]:m[1]]))
    check("cached result, now hidden: no diplotype, site or genotype",
          not any(x in h for x in APOE_LEAKS), [x for x in APOE_LEAKS if x in h])
    h = out["brief, cached now unchosen"]
    check("cached result, now unchosen: no APOE card", module(h, "apoe") is None)
    check("cached result, now unchosen: no diplotype, site or genotype",
          not any(x in h for x in APOE_LEAKS), [x for x in APOE_LEAKS if x in h])


def node(entry):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "entry.cjs"
        subprocess.run([str(esbuild), "--bundle", "--format=cjs", "--platform=node", "--loader=ts",
                        "--log-level=error", '--define:import.meta.env={"MODE":"test"}', f"--outfile={out}"],
                       input=entry, text=True, check=True, cwd=FRONTEND)
        return json.loads(subprocess.run(["node", str(out)], check=True, capture_output=True, text=True,
                                         timeout=60).stdout)


CACHE_SETUP = (
    'import { QueryClient, MutationObserver } from "@tanstack/react-query"\n'
    'import { forgetGenomeAnswers, apoeChoiceMutation } from "./src/hooks/useApoePreference"\n'
    "const keys = [['universalSearch', 'APOE', undefined, 10], ['health-actions'], ['stats', 'summary'],\n"
    "  ['genome', 'apoe'], ['variant', 'rsid', 'rs429358'], ['wiki-resolve', 'gene', 'APOE'], ['habits']]\n"
    "const fill = () => {\n"
    "  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })\n"
    "  for (const k of keys) qc.setQueryData(k, { diplotype: 'FIXTURE' })\n"
    "  qc.setQueryData(['preferences'], { 'genome.apoe_disclosure': 'show', other: 1 })\n"
    "  return qc\n"
    "}\n"
    "const holding = (qc) => qc.getQueryCache().getAll().filter((q) => q.state.data !== undefined).map((q) => q.queryKey)\n"
    "const choice = (qc) => qc.getQueryData(['preferences'])?.['genome.apoe_disclosure']\n"
)


def test_choice_clears_the_cache():
    res = node(CACHE_SETUP + (
        "const run = async (value) => { const qc = fill(); await forgetGenomeAnswers(qc, value);\n"
        "  return { left: holding(qc), prefs: qc.getQueryData(['preferences']) } }\n"
        "Promise.all([run('show'), run('ask'), run('hide')]).then((r) => process.stdout.write(JSON.stringify(r), () => process.exit(0)))\n"))
    for value, r in zip(("show", "ask", "hide"), res):
        check(f"{value}: only ['preferences'] still holds data", r["left"] == [["preferences"]], r["left"])
        check(f"{value}: the preference cache takes the new value",
              r["prefs"] == {"genome.apoe_disclosure": value, "other": 1}, r["prefs"])
    src = (FRONTEND / "src/hooks/useApoePreference.ts").read_text()
    check("no key list to fall out of date", "GENOME_ANSWER_PREFIXES" not in src and
          "q.queryKey[0] !== 'preferences'" in src)


def test_hide_before_the_save():
    res = node(CACHE_SETUP + (
        "const run = async (value, ok) => {\n"
        "  const qc = fill(); let atSend = null\n"
        "  globalThis.fetch = async () => { atSend = { choice: choice(qc), left: holding(qc) };\n"
        "    return { ok, json: async () => ({}) } }\n"
        "  const m = new MutationObserver(qc, apoeChoiceMutation(qc))\n"
        "  await m.mutate(value).catch(() => {})\n"
        "  return { atSend, after: choice(qc), left: holding(qc) }\n"
        "}\n"
        "const cases = [['hide', true], ['hide', false], ['show', true], ['show', false]]\n"
        "const all = async () => { const r = []; for (const [v, ok] of cases) r.push(await run(v, ok)); return r }\n"
        "all().then((r) => process.stdout.write(JSON.stringify(r), () => process.exit(0)))\n"))
    hide_ok, hide_fail, show_ok, show_fail = res
    for name, r in (("hide, saved", hide_ok), ("hide, save failed", hide_fail)):
        check(f"{name}: the cache says hide when the request goes out",
              r["atSend"] and r["atSend"]["choice"] == "hide", r["atSend"])
        check(f"{name}: nothing but preferences holds data when the request goes out",
              r["atSend"] and r["atSend"]["left"] == [["preferences"]], r["atSend"])
    check("hide, saved: stays hidden", hide_ok["after"] == "hide", hide_ok)
    check("hide, save failed: the preference rolls back", hide_fail["after"] == "show", hide_fail)
    check("show: nothing changes before the save", show_ok["atSend"]["choice"] == "show"
          and len(show_ok["atSend"]["left"]) > 1, show_ok["atSend"])
    check("show, saved: the preference is set and every answer reset",
          show_ok["after"] == "show" and show_ok["left"] == [["preferences"]], show_ok)
    check("show, save failed: nothing is reset", len(show_fail["left"]) > 1, show_fail)


def test_picker_lookup():
    genes = [{"id": 11, "gene": "CYP2C19"}, {"id": None, "gene": "CYP2D6"}, {"id": 0, "gene": "X"},
             {"id": 12, "gene": "SLCO1B1"}]
    res = node(
        'import { callReference, reportableCalls } from "./src/components/genome/CpicDiplotypes"\n'
        f"const genes = {json.dumps(genes)}\n"
        "const r = { ref: ['11', '12', '', '0', '99', 'null'].map((v) => callReference(genes, v)),\n"
        "  listed: reportableCalls(genes).map((g) => g.gene) }\n"
        "process.stdout.write(JSON.stringify(r), () => process.exit(0))\n")
    want = [{"table": "pharmcat_diplotypes", "id": 11, "label": "CYP2C19 gene result"},
            {"table": "pharmcat_diplotypes", "id": 12, "label": "SLCO1B1 gene result"}, None, None, None, None]
    check("a picked id files that row; the placeholder or an unlisted id files nothing", res["ref"] == want, res["ref"])
    check("only genes with a row id are offered", res["listed"] == ["CYP2C19", "SLCO1B1"], res["listed"])
    src = (FRONTEND / "src/components/genome/CpicDiplotypes.tsx").read_text()
    check("the picker's onChange uses callReference", "const reference = callReference(genes, e.target.value)" in src)


def test_sources():
    src = FRONTEND / "src"
    dna = (src / "pages/DNA.tsx").read_text()
    check("Body DNA has strictly Polygenic Scores, Medications, Ancestry, and Browser tabs in order (insights moved to /insights)",
          "id: 'browse', label: 'Browser'" in dna
          and "id: 'insights'" not in dna
          and "id: 'findings'" not in dna
          and "id: 'scores', label: 'Polygenic Scores'" in dna
          and "id: 'medications', label: 'Medications'" in dna
          and "id: 'ancestry', label: 'Ancestry'" in dna
          and dna.index("id: 'scores', label: 'Polygenic Scores'")
          < dna.index("id: 'medications', label: 'Medications'")
          < dna.index("id: 'ancestry', label: 'Ancestry'")
          < dna.index("id: 'browse', label: 'Browser'")
          and "/polygenic-risk" not in dna)
    check("?tab=medications and legacy ?domain=medications select the Medications tab",
          "param === 'medications'" in dna and "domainParam === 'medications'" in dna)
    check("the old Polygenic Risk page is gone", not (src / "pages/PolygenicRisk.tsx").exists())
    routes = (src / "AppRoutes.tsx").read_text()
    check("/polygenic-risk redirects to the scores tab",
          'path="/polygenic-risk" element={<Navigate to="/dna?tab=scores" replace />}' in routes)
    check("?tab=scores selects the scores tab", "param === 'scores' ? 'scores'" in dna)
    check("nav has no Polygenic Risk entry", "/polygenic-risk" not in (src / "components/layout/Layout.tsx").read_text())
    check("prior-phenotype link goes to the scores tab",
          'to="/dna?tab=scores"' in (src / "components/common/PriorPhenotype.tsx").read_text())
    li = (FRONTEND.parent / "backend/services/life_insights.py").read_text()
    check("life-insight polygenic ref points at the scores tab",
          '"polygenic": ("Polygenic risk", "/dna?tab=scores")' in li)
    out_link = (src / "components/genome/FindingCard.tsx").read_text()
    check("an in-app OutLink stays in the tab", "<Link to={to}" in out_link)
    pgx = (src / "pages/Pharmacogenomics.tsx").read_text()
    check("Browse → Drugs keeps the bundle and PharmGKB", "<BundleSection />" in pgx and "<BrowserPage" in pgx)
    check("Browse → Drugs no longer draws CPIC", "CpicPanel" not in pgx and "/api/genome/pharmcat" not in pgx)
    clinical = (src / "pages/ClinicalFindings.tsx").read_text()
    check("Browse → Clinical no longer draws APOE", "/api/genome/apoe" not in clinical and "ApoeCard" not in clinical)


def _run():
    test_sources()
    test_dna_tab_resolver()
    test_choice_clears_the_cache()
    test_hide_before_the_save()
    test_picker_lookup()
    out = render(CASES)
    test_order_and_permalinks(out)
    test_medications_layout(out)
    test_cpic_rows(out)
    test_fetch_failures(out)
    test_medications_edge_states(out)
    test_ref_filled_in_words(out)
    test_report_links(out)
    test_apoe(out)


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
