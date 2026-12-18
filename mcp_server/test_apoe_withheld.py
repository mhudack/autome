#!/usr/bin/env python3
"""APOE on an ε4-negative AncestryDNA genome is withheld on every path
(HUD-29 review, G3 follow-up).

rs429358 T/T with rs7412 C/C *is* ε3/ε3, and an ε4-negative APOE result
from an Ancestry file is not reported until the chip's APOE probes are
verified. So no path may give out either site's genotype: the importer
stores both as ./. (fixture ancestry_apoe_negative), and every reader —
site calls, query_variant, search_variants, high-magnitude, trait
associations, get_apoe_status, the variant detail API, the APOE summary —
answers "withheld" or no genotype. Walked twice: with the importer's ./.
rows and `coverage.apoe_withheld`, and with genotype rows from before the
rule (no flag), which the readers must withhold by themselves. An ε4 call
is shown.

    .venv/bin/python mcp_server/test_apoe_withheld.py
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import test_array_genome_tools as A  # noqa: E402
import test_mcp_tenancy as T  # noqa: E402

LEAKS = ("T/T", "C/C", '"TT"', '"CC"', "0/0", "homozygous_ref", "ε3", "e3/e3", '"reference"', "hom_ref")


def _seed(legacy: bool, e4: bool = False):
    conn = A._seed_array()
    cov = '{"sites_assayed": 4}' if legacy or e4 else '{"sites_assayed": 4, "apoe_withheld": true}'
    conn.execute("UPDATE genome_sources SET vendor = 'ancestry', chip = 'ancestry_v2', coverage = ? "
                 "WHERE user_id = 1", (cov,))
    if e4:
        r1, r2 = ("T", "C", "0/1", "heterozygous"), ("C", ".", "0/0", "homozygous_ref")
    elif legacy:
        r1, r2 = ("T", ".", "0/0", "homozygous_ref"), ("C", ".", "0/0", "homozygous_ref")
    else:
        r1, r2 = ("T", ".", "./.", "missing"), ("C", ".", "./.", "missing")
    conn.executemany(
        "INSERT INTO variants (id, user_id, user_email, rsid, chrom, pos, ref, alt, genotype, zygosity, depth, assay) "
        "VALUES (?, 1, 'alice@example.com', ?, 'chr19', ?, ?, ?, ?, ?, NULL, 'array')",
        [(40, "rs429358", 44908684, *r1), (41, "rs7412", 44908822, *r2)])
    conn.executescript("""
        INSERT INTO clinvar_annotations (id, rsid, chrom, pos, ref, alt, clinical_significance, review_status,
                                         review_stars, gene_symbol)
        VALUES (60, 'rs429358', 'chr19', 44908684, 'T', 'C', 'risk factor', 'no assertion', 0, 'APOE'),
               (61, 'rs7412', 'chr19', 44908822, 'C', 'T', 'risk factor', 'no assertion', 0, 'APOE');
        INSERT INTO snpedia_annotations VALUES ('rs429358', 3.5, 'bad', 'APOE e4 site'),
                                               ('rs7412', 3.0, 'good', 'APOE e2 site');
        INSERT INTO gwas_associations (id, rsid, trait, mapped_trait, mapped_gene, p_value, risk_allele)
        VALUES (70, 'rs429358', 'Alzheimer disease', 'Alzheimer disease', 'APOE', 1e-300, 'rs429358-C');
        INSERT INTO user_allele_matches (id, user_id, source, variant_id, source_id, rsid, strand, copies,
                                         source_allele, user_genotype)
        VALUES (80, 1, 'gwas', 40, 70, 'rs429358', 'forward', 0, 'C', 'TT');
    """)
    conn.commit()
    T._clear_caller()
    return conn


PATHS = (
    ("lookup_variants", {"mode": "site", "rsid": "rs429358"}),
    ("lookup_variants", {"mode": "site", "rsid": "rs7412"}),
    ("lookup_variants", {"mode": "site", "chrom": "chr19", "pos": 44908684}),
    ("lookup_variants", {"mode": "site", "chrom": "chr19", "pos": 44908822}),
    ("lookup_variants", {"mode": "rsid", "rsid": "rs429358"}),
    ("lookup_variants", {"mode": "rsid", "rsid": "rs7412"}),
    ("lookup_variants", {"mode": "search", "query": "rs"}),
    ("lookup_variants", {"mode": "high_magnitude", "min_magnitude": 2.0}),
    ("lookup_variants", {"mode": "traits", "query": "Alzheimer", "carried_only": False}),
    ("get_genetic_risk", {"kind": "apoe"}),
)


def _apoe_text(name, text) -> str:
    """The part of a tool's output about the APOE sites."""
    try:
        out = json.loads(text)
    except ValueError:
        return text
    if isinstance(out, list):
        return json.dumps([r for r in out if isinstance(r, dict) and r.get("rsid") in ("rs429358", "rs7412")])
    return text


def _walk(legacy: bool):
    _seed(legacy)
    for name, args in PATHS:
        text = A._tool(name, args)
        part = _apoe_text(name, text)
        for leak in LEAKS:
            assert leak not in part, f"{name}{args} (legacy={legacy}) gives out {leak!r}: {part[:500]}"
        out = json.loads(text)
        if name == "lookup_variants" and args.get("mode") == "site":
            assert out["status"] == "withheld" and out["genotype"] is None, (name, out)
            assert "not reported" in out["reading"], out
        if name == "lookup_variants" and args.get("mode") == "rsid":
            assert out["call"] == "withheld" and out["site_status"] == "withheld", out
        if name == "get_genetic_risk" and args.get("kind") == "apoe":
            assert out["genotypes_withheld"] is True and out["diplotype"] is None, out
            assert all(s["genotype"] is None for s in out["sites"].values()), out


def test_withheld_on_every_path_with_import_rows():
    _walk(legacy=False)


def test_withheld_on_every_path_with_rows_from_before_the_rule():
    _walk(legacy=True)


def test_variant_detail_api_withholds():
    """GET /api/variants/rsid/{rsid} and /api/variants/{id}: the detail
    builder, over a simplified select (SQLite has no matviews)."""
    from backend.routers import variants as V
    nulls = ("s.gene", "categories", "allele_freq", "genotype_quality", "filter", "qual", "magnitude_source",
             "site_magnitude", "clinical_significance", "clinvar_phenotype", "gene_symbol", "review_status",
             "review_stars", "last_evaluated", "clinvar_gene", "clinvar_origin", "clinvar_id")
    select = ("SELECT v.*, s.magnitude, s.repute, s.summary, "
              + ", ".join(f"NULL AS {c.split('.')[-1]}" for c in nulls)
              + " FROM variants v LEFT JOIN snpedia_annotations s ON s.rsid = v.rsid")
    old = V._DETAIL_SELECT, V._pharmgkb_for, V._gwas_for
    V._DETAIL_SELECT = select
    V._pharmgkb_for = lambda *a: ([], [])
    V._gwas_for = lambda *a: []
    try:
        for legacy in (False, True):
            conn = _seed(legacy)
            for rsid in ("rs429358", "rs7412"):
                d = V._variant_detail(T._KeepOpen(conn), 1, " WHERE v.user_id = ? AND v.rsid = ? ORDER BY v.id LIMIT 1",
                                      [1, rsid], rsid)
                assert d.withheld is True and d.genotype == "./." and d.zygosity == "missing", (legacy, d)
                assert d.magnitude is None and d.summary is None and d.gwas_annotations is None, d
        conn = _seed(legacy=False, e4=True)
        d = V._variant_detail(T._KeepOpen(conn), 1, " WHERE v.user_id = ? AND v.rsid = ? ORDER BY v.id LIMIT 1",
                              [1, "rs429358"], "rs429358")
        assert d.genotype == "0/1" and not d.withheld, d
    finally:
        V._DETAIL_SELECT, V._pharmgkb_for, V._gwas_for = old


def test_apoe_summary_and_insights_input_withhold():
    from backend.services import apoe as AP
    for legacy in (False, True):
        conn = _seed(legacy)
        r = AP.call_apoe(T._KeepOpen(conn), 1)
        assert r["genotypes_withheld"] is True and r["diplotype"] is None, r
        text = AP.summary_text(r)
        for leak in ("T/T", "C/C", "ε3/ε3"):
            assert leak not in text, text


def test_an_e4_call_is_shown():
    _seed(legacy=False, e4=True)
    out = json.loads(A._tool("lookup_variants", {"mode": "site", "rsid": "rs429358"}))
    assert out["status"] == "variant" and out["genotype"] == "0/1", out
    out = json.loads(A._tool("lookup_variants", {"mode": "rsid", "rsid": "rs429358"}))
    assert out["call"] == "variant", out
    out = json.loads(A._tool("get_genetic_risk", {"kind": "apoe"}))
    assert out["diplotype"] == "ε3/ε4" and not out.get("genotypes_withheld"), out


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
