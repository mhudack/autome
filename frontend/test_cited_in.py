#!/usr/bin/env python3
"""HUD-367 step 4: "Cited in" on the variant page, the gene link, and the
gene page's THEME pass, rendered in node.

Renders the real VariantDetail and GeneDetail pages (react-dom/server,
through the esbuild vite ships) with their queries already answered, and
checks:

  - "Cited in · N" follows the genotype slab, one row per citing insight:
    its title and tier badge, never its verdict; each row opens
    /dna?tab=insights&domain=<domain>&highlight=<id>;
  - no card when nothing cites the variant, or when the field is null;
  - the gene symbol in the header links to /dna/gene/<gene>, carrying back
    state to this variant;
  - arriving from an insight's citation, the back link reads "‹ Insights";
  - the gene page: no emoji, a small-caps h1, FindingCard sections, no blue
    links; a 404 is "no variants", any other failure "didn't load"; its
    back link returns to the variant it came from.

`python frontend/test_cited_in.py`.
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


VARIANT = {
    "id": 41, "chrom": "chr1", "pos": 11796321, "rsid": "rs1801133", "ref": "G", "alt": "A",
    "genotype": "G/A", "zygosity": "heterozygous", "depth": 38, "quality": 99, "gene": "MTHFR",
    "allele_freq": None, "genotype_quality": None, "filter": None, "categories": None, "clinvar_gene": None,
    "clinvar_origin": None, "clinvar_id": None, "pharmgkb_annotations": None, "gwas_annotations": None,
    "magnitude": None, "repute": None, "summary": None, "clinical_significance": None,
    "cited_in": [
        {"id": 12, "title": "Folate metabolism (MTHFR C677T)", "domain": "nutrition-fitness", "evidence_tier": "T2"},
        {"id": 31, "title": "Homocysteine", "domain": "heart-metabolic", "evidence_tier": None},
    ],
}
GENE = {"gene": "MTHFR", "variant_count": 2, "max_magnitude": 2.5,
        "clinical_significance_counts": {"Pathogenic": 1, "Uncertain_significance": 2},
        "variants": [{"id": 41, "rsid": "rs1801133", "chrom": "chr1", "pos": 11796321, "ref": "G", "alt": "A",
                      "genotype": "G/A", "zygosity": "heterozygous", "magnitude": 2.5, "repute": "Bad",
                      "summary": "Fixture summary", "clinical_significance": "Pathogenic", "phenotype": None},
                     {"id": 42, "rsid": "rs1801131", "chrom": "chr1", "pos": 11794419, "ref": "T", "alt": "G",
                      "genotype": "T/G", "zygosity": "heterozygous", "magnitude": 1.5, "repute": "Good",
                      "summary": None, "clinical_significance": "Uncertain_significance", "phenotype": None}],
        "pharmgkb": [{"rsid": "rs1801133", "drug": "methotrexate", "phenotype_category": "Toxicity",
                      "significance": None, "phenotype": None, "evidence_level": "1A", "summary": "Fixture"}],
        "gwas": [{"rsid": "rs1801133", "trait": "Homocysteine", "mapped_trait": None, "p_value": 1e-20,
                  "or_beta": 0.1, "risk_allele": "A", "risk_allele_freq": 0.3, "study": "Fixture"}],
        "clingen_gene_validity": [{"disease": "Fixture disease", "mondo_id": None, "moi": "AR",
                                   "classification": "Definitive", "online_report": "https://example.org",
                                   "gcep": None}],
        "clingen_variants": [{"rsid": "rs1801133", "disease": "Fixture disease", "classification": "Pathogenic", "criteria": None, "report_link": None, "vcep": "Fixture VCEP"}], "wiki_backlinks": [{"page_title": "MTHFR", "block_id": 1, "content": "Note"}]}

CITATION_STATE = {"backTo": "/dna?tab=insights&highlight=12", "backLabel": "Insights"}
VARIANT_STATE = {"backTo": "/variant/rs1801133", "backLabel": "rs1801133"}
# What the variant's gene link passes when the variant was opened from an insight.
CHAIN_STATE = dict(VARIANT_STATE, backThen=CITATION_STATE)

CASES = [
    # name, page, url, state, data (or ERROR:<status>)
    ("variant", "variant", "/variant/rs1801133", None, VARIANT),
    ("variant from an insight", "variant", "/variant/rs1801133", CITATION_STATE, VARIANT),
    ("variant, nothing cites it", "variant", "/variant/rs1801133", None, dict(VARIANT, cited_in=[])),
    ("variant, cited_in null", "variant", "/variant/rs1801133", None, dict(VARIANT, cited_in=None)),
    ("gene", "gene", "/dna/gene/MTHFR", VARIANT_STATE, GENE),
    ("gene, opened via an insight", "gene", "/dna/gene/MTHFR", CHAIN_STATE, GENE),
    ("gene 404", "gene", "/dna/gene/MTHFR", None, "ERROR:404"),
    ("gene 500", "gene", "/dna/gene/MTHFR", None, "ERROR:500"),
    # HUD-367 step 5: only ClinVar names the gene.
    ("variant, gene from ClinVar only", "variant", "/variant/rs1801133", None,
     dict(VARIANT, gene=None, clinvar_gene="MTHFR")),
    ("variant, ClinVar names several genes", "variant", "/variant/rs1801133", None,
     dict(VARIANT, gene=None, clinvar_gene="MTHFR;MTHFR-AS1")),
    ("variant, no gene at all", "variant", "/variant/rs1801133", None, dict(VARIANT, gene=None)),
]


def render(cases):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    assert esbuild.exists(), "esbuild missing: run npm ci in frontend"
    payload = [{"page": c[1], "url": c[2], "state": c[3], "data": c[4]} for c in cases]
    entry = (
        'import { renderToStaticMarkup } from "react-dom/server"\n'
        'import { MemoryRouter, Routes, Route } from "react-router-dom"\n'
        'import { QueryClient, QueryClientProvider } from "@tanstack/react-query"\n'
        'import { VariantDetail } from "./src/pages/VariantDetail"\n'
        'import GeneDetail from "./src/pages/GeneDetail"\n'
        f"const cases = {json.dumps(payload)}\n"
        'import { fetchGene } from "./src/pages/GeneDetail"\n'
        "const one = async (c) => {\n"
        "  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, retryOnMount: false, staleTime: Infinity } } })\n"
        "  qc.setQueryData(['genome-connect'], { available: false, has_genome: true })\n"
        "  qc.setQueryData(['genomeSource'], { genome: { source: 'vcf' }, primary: null, sources: [], coverage: null })\n"
        "  const key = c.page === 'variant' ? ['variant', 'rsid', 'rs1801133'] : ['gene', 'MTHFR']\n"
        # A failure goes through the real fetch, against a stubbed network.
        "  if (typeof c.data === 'string') {\n"
        "    const status = Number(c.data.split(':')[1])\n"
        "    globalThis.fetch = async () => ({ ok: false, status, json: async () => ({}) })\n"
        "    await qc.prefetchQuery({ queryKey: key, queryFn: () => fetchGene('MTHFR') })\n"
        "  } else qc.setQueryData(key, c.data)\n"
        "  qc.setQueryData(['variant', 'frequency', 'rs1801133'], { found: false })\n"
        "  return renderToStaticMarkup(\n"
        "    <QueryClientProvider client={qc}><MemoryRouter initialEntries={[{ pathname: c.url, state: c.state }]}>\n"
        "      <Routes>\n"
        "        <Route path=\"/variant/:rsid\" element={<VariantDetail />} />\n"
        "        <Route path=\"/dna/gene/:gene\" element={<GeneDetail />} />\n"
        "      </Routes>\n"
        "    </MemoryRouter></QueryClientProvider>)\n"
        "}\n"
        "const all = async () => { const r = []; for (const c of cases) r.push(await one(c)); return r }\n"
        # Exit when done: a query's garbage-collection timer would hold node open.
        "all().then((html) => process.stdout.write(JSON.stringify(html), () => process.exit(0)))\n"
    )
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "pages.cjs"
        subprocess.run([str(esbuild), "--bundle", "--format=cjs", "--platform=node", "--jsx=automatic",
                        "--loader=tsx", "--log-level=error", '--define:import.meta.env={"MODE":"test"}',
                        f"--outfile={out}"], input=entry, text=True, check=True, cwd=FRONTEND)
        res = subprocess.run(["node", str(out)], check=True, capture_output=True, text=True, timeout=60)
    return dict(zip([c[0] for c in cases], json.loads(res.stdout)))


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&amp;", "&").replace("&#x27;", "'")


def card(html, label):
    """The FindingCard section whose h2 is `label`, or ''."""
    i = html.find(f">{label}</h2>")
    if i < 0:
        return ""
    start = html.rfind("<section", 0, i)
    return html[start:html.find("</section>", i) + len("</section>")]


def test_cited_in(out):
    h = out["variant"]
    c = card(h, "Cited in")
    check("a 'Cited in' card", bool(c))
    check("its count is the number of citing insights", re.search(r"</h2>\s*<div[^>]*>2</div>", c) is not None, c[:400])
    rows = re.findall(r'<a [^>]*data-row="cited-in"[^>]*>.*?</a>', c, re.S)
    check("one row per insight", len(rows) == 2, len(rows))
    t = text(c)
    for ins in VARIANT["cited_in"]:
        check(f"{ins['title']!r} is listed", ins["title"] in t)
    check("tier badges on the rows (a missing tier reads T3)", "T2" in t and "T3" in t, t)
    check("each row opens its insight on /insights?tab=dna in its domain, highlighted",
          'href="/insights?tab=dna&amp;domain=nutrition-fitness&amp;highlight=12"' in c
          and 'href="/insights?tab=dna&amp;domain=heart-metabolic&amp;highlight=31"' in c, c)
    check("no verdict field is read", ".verdict" not in (FRONTEND / "src/components/genome/CitedIn.tsx").read_text())
    check("the type carries no verdict", "verdict" not in
          (FRONTEND / "src/types/index.ts").read_text().split("export interface CitedInsight")[1].split("}")[0])
    slab, cited = h.find(">Your genotype</h2>"), h.find(">Cited in</h2>")
    check("'Cited in' follows the genotype slab", 0 <= slab < cited)
    for name in ("variant, nothing cites it", "variant, cited_in null"):
        check(f"{name}: no 'Cited in' card", "Cited in" not in out[name])


def test_gene_link_and_back(out):
    h = out["variant"]
    check("the gene symbol links to /dna/gene/MTHFR",
          re.search(r'<a [^>]*href="/dna/gene/MTHFR"[^>]*>MTHFR</a>', h) is not None, h[:1500])
    check("arriving from an insight, the back link reads '‹ Insights' to that insight",
          re.search(r'<a [^>]*href="/dna\?tab=insights&amp;highlight=12"[^>]*>‹ Insights</a>',
                    out["variant from an insight"]) is not None)
    check("without state, the back link is '‹ DNA'", re.search(r'href="/dna"[^>]*>‹ DNA</a>', h) is not None)
    src = (FRONTEND / "src/pages/VariantDetail.tsx").read_text()
    check("the gene link carries back state to this variant",
          "state={backState(pathHere(pathname, search), variant.rsid || linkedGene(variant)!, arrivedWith)}" in src)


def test_gene_page(out):
    h = out["gene"]
    t = text(h)
    check("no emoji in the gene page", "🧬" not in h and "🧬" not in (FRONTEND / "src/pages/GeneDetail.tsx").read_text())
    check("the title is a small-caps h1",
          re.search(r'<h1 class="[^"]*uppercase tracking-\[0\.18em\][^"]*">MTHFR</h1>', h) is not None, h[:800])
    for label in ("Variants", "Drug interactions (PharmGKB)", "GWAS associations", "ClinGen gene-disease validity",
                  "From your wiki"):
        check(f"{label!r} is a FindingCard", bool(card(h, label)))
    check("no blue links or tinted capsules", "blue-" not in h and "bg-red-100" not in h and "orange" not in h)
    check("VUS is ink, not amber", "amber" not in h)
    check("back link returns to the variant it came from",
          re.search(r'href="/variant/rs1801133"[^>]*>‹ rs1801133</a>', h) is not None)
    check("PharmGKB level is muted text", "Level 1A" in t)
    check("404: no variants", "No variants found for this gene in your data." in text(out["gene 404"]))
    check("500: didn't load, not 'no variants'", "MTHFR didn't load." in text(out["gene 500"])
          and "No variants found" not in out["gene 500"], text(out["gene 500"]))
    for name in ("gene 404", "gene 500"):
        check(f"{name}: same header", re.search(r"<h1[^>]*>MTHFR</h1>", out[name]) is not None)


def test_step5(out):
    h = out["gene"]
    # Every column is on the phone: the tables sit behind `hidden sm:table`
    # and a stacked list takes their place below sm.
    tables = re.findall(r"<table[^>]*>", h)
    check("three tables, each hidden below sm", len(tables) == 3 and all("hidden sm:table" in t for t in tables), tables)
    lists = re.findall(r'<ul class="sm:hidden[^"]*">', h)
    check("a stacked list under each table (variants, GWAS, ClinGen variants)", len(lists) == 3, lists)
    m = re.search(r'<ul class="sm:hidden[^"]*">(.*?)</ul>', h, re.S)
    v = text(m.group(1))
    check("variants list: rsID, genotype, magnitude, summary and ClinVar significance on every row",
          all(x in v for x in ("rs1801133", "rs1801131", "Mag 2.5", "Mag 1.5", "Fixture summary", "Pathogenic",
                               "Uncertain significance")), v)
    check("variants list: each row has its own significance",
          len(re.findall(r"Pathogenic|Uncertain significance", v)) == 2, v)
    g = text(re.findall(r'<ul class="sm:hidden[^"]*">(.*?)</ul>', h, re.S)[1])
    check("GWAS list: rsID, trait, p, OR/beta, risk allele and study",
          all(x in g for x in ("rs1801133", "Homocysteine", "1.0e-20", "0.10", "Risk allele A (30%)", "Fixture")), g)
    r = out["gene 500"]
    check("500: a Try again button", re.search(r"<button[^>]*>Try again</button>", r) is not None, r[:800])
    check("404: no Try again", "Try again" not in out["gene 404"])
    c = out["variant, gene from ClinVar only"]
    check("only ClinVar names the gene: the symbol still links to its page",
          re.search(r'<a [^>]*href="/dna/gene/MTHFR"[^>]*>MTHFR</a>', c) is not None, c[:1500])
    check("ClinVar naming several genes: no link to a page that doesn't exist",
          "/dna/gene/" not in out["variant, ClinVar names several genes"])
    src = (FRONTEND / "src/pages/GeneDetail.tsx").read_text()
    check("Try again refetches and waits while fetching",
          "refetch, isFetching } = useGene(gene)" in src and "onClick={() => refetch()} disabled={isFetching}" in src)
    check("mobile rows wrap instead of overflowing",
          src.count("flex flex-wrap items-center justify-between") == 3 and "min-w-0" in src)
    lst = re.findall(r'<ul class="sm:hidden[^"]*">(.*?)</ul>', h, re.S)[2]
    lt = text(lst)
    check("ClinGen list: rsID link, disease, classification, VCEP",
          all(x in lt for x in ("rs1801133", "Fixture disease", "Pathogenic", "Fixture VCEP")), lt)
    vl = re.findall(r'<ul class="sm:hidden[^"]*">(.*?)</ul>', h, re.S)[0]
    check("variants list: a genotype on each row and a link to each variant",
          vl.count("aria-label=") >= 2 and 'href="/variant/rs1801131"' in vl and 'href="/variant/rs1801133"' in vl, vl[:600])
    check("no gene at all: no gene link", "/dna/gene/" not in out["variant, no gene at all"])


def test_review_fixes(out):
    h = out["gene"]
    vus = re.search(r"<td[^>]*>\s*<div[^>]*>\s*<div class=\"font-medium\">([^<]*)</div>", h)
    check("ClinVar terms are words in the table: 'Uncertain significance'",
          "Uncertain significance" in text(h) and "Uncertain_significance" not in h, text(h)[:600])
    mags = re.findall(r'<td class="([^"]*)">\s*(?:1\.5|2\.5)\s*</td>', h)
    check("the magnitude cell is ink, not colored by repute",
          len(mags) == 2 and all("text-neutral-900" in c and "red-" not in c and "green-" not in c for c in mags), mags)
    check("an rsID back label keeps its case: '‹ rs1801133'",
          re.search(r'<a [^>]*class="[^"]*normal-case[^"]*"[^>]*>‹ rs1801133</a>', h) is not None)
    links = re.findall(r'<a [^>]*href="/variant/[^"]*"', h)
    check("the gene page links its variants", len(links) >= 4, len(links))
    src = (FRONTEND / "src/pages/GeneDetail.tsx").read_text()
    check("every variant link carries back state to the gene page",
          src.count("state={backHere}") == 7 and "useBackHere(gene ?? '', useLocation().state)" in src)


def test_round_trip(out):
    """Insight → variant → gene → back → back ends at '‹ Insights'."""
    # The gene page opened from a variant that was opened from an insight.
    g = out["gene, opened via an insight"]
    check("gene page: back to the variant", re.search(r'href="/variant/rs1801133"[^>]*>‹ rs1801133</a>', g) is not None)
    # Following that link opens the variant with the state the gene page
    # was handed under backThen; the chain functions decide what it is.
    res = node(
        'import { backState, backThen, readBackLink, readBackState } from "./src/lib/backLink"\n'
        f"const s1 = {json.dumps(CITATION_STATE)}\n"
        # variant page, opened from the insight, builds its gene link
        "const s2 = backState('/variant/rs1801133', 'rs1801133', s1)\n"
        # gene page builds its variant links (useBackHere with its own state)
        "const s3 = backState('/dna/gene/MTHFR', 'MTHFR', s2)\n"
        "const fb = { to: '/dna', label: 'DNA' }\n"
        "const r = {\n"
        "  geneBack: readBackLink(s2, fb), geneBackState: backThen(s2),\n"
        "  variantBack: readBackLink(backThen(s2), fb),\n"
        "  deep: [readBackLink(s3, fb), readBackLink(backThen(s3), fb), readBackLink(backThen(backThen(s3)), fb)],\n"
        "  hostile: readBackState({ backTo: '/ok', backLabel: 'ok', backThen: { backTo: '//evil.com', backLabel: 'x' } }),\n"
        "  capped: (() => { let s = { backTo: '/a', backLabel: 'a' }; for (let i = 0; i < 9; i++) s = backState('/a', 'a', s);\n"
        "    let n = 0, t = readBackState(s); while (t) { n++; t = t.backThen } return n })(),\n"
        "}\n"
        "process.stdout.write(JSON.stringify(r), () => process.exit(0))\n")
    check("gene page back link goes to the variant", res["geneBack"] == {"to": "/variant/rs1801133", "label": "rs1801133"},
          res["geneBack"])
    check("and opens it with the variant's own incoming state", res["geneBackState"] == CITATION_STATE, res["geneBackState"])
    check("so the variant's back link reads '‹ Insights' to that insight",
          res["variantBack"] == {"to": CITATION_STATE["backTo"], "label": "Insights"}, res["variantBack"])
    labels = [d["label"] for d in res["deep"]]
    check("gene → variant → back → back → back: MTHFR, rs1801133, Insights", labels == ["MTHFR", "rs1801133", "Insights"],
          labels)
    check("a hostile hop deeper in the chain is dropped", res["hostile"] == {"backTo": "/ok", "backLabel": "ok"},
          res["hostile"])
    check("a chain is cut at MAX_DEPTH hops", res["capped"] == 4, res["capped"])
    # The rendered variant page, opened with that state, says so.
    check("rendered: the variant opened from an insight reads '‹ Insights'",
          re.search(r'>‹ Insights</a>', out["variant from an insight"]) is not None)
    src = (FRONTEND / "src/pages/VariantDetail.tsx").read_text()
    check("the gene link passes the variant's incoming state",
          "backState(pathHere(pathname, search), variant.rsid || linkedGene(variant)!, arrivedWith)" in src)
    check("both pages' back links carry backThen",
          "state={backThen(state)}" in src and "state={backThen(state)}" in (FRONTEND / "src/pages/GeneDetail.tsx").read_text())


def node(entry):
    esbuild = FRONTEND / "node_modules/.bin/esbuild"
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "entry.cjs"
        subprocess.run([str(esbuild), "--bundle", "--format=cjs", "--platform=node", "--loader=ts",
                        "--log-level=error", f"--outfile={out}"], input=entry, text=True, check=True, cwd=FRONTEND)
        return json.loads(subprocess.run(["node", str(out)], check=True, capture_output=True, text=True,
                                         timeout=60).stdout)


def _run():
    out = render(CASES)
    test_cited_in(out)
    test_gene_link_and_back(out)
    test_gene_page(out)
    test_step5(out)
    test_review_fixes(out)
    test_round_trip(out)


if __name__ == "__main__":
    _run()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
