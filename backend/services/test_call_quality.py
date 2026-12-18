#!/usr/bin/env python3
"""Low-depth and implausible calls never drive a finding or an insight (HUD-322).

A user-59 insight rested on a homozygous call at DP 7 / GQ 18 in an HLA
region, which the bundle itself rated low confidence. Nothing gated it:
any row counted as a variant, as a covered site and as an insight's
support. These tests hold the geneticist's policy (call_quality.py):

  * the grades: DP < 10 / GQ < 20 / 'low' / imputed are excluded; DP 10-14,
    'medium' and a skewed allele balance are demoted one tier; rare
    homozygous and MHC/KIR/paralog calls are capped; a rare P/LP call is
    unconfirmed;
  * the issue's regression: a P/LP call at DP 7 / GQ 18 is no finding, is
    not a covered site, and an insight citing it loses that support and
    says so on its tier rule;
  * site_calls: the call is a no_call, a shallow 0/0 is not a negative, and
    nothing is reference in a low-mappability region;
  * the ClinVar reportable SQL carries the gate.

    .venv/bin/python backend/services/test_call_quality.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import call_quality as Q  # noqa: E402
from backend.services import site_calls as S  # noqa: E402

PLP = {"pathogenic": True, "popmax_af": 0.00001}


def test_grades():
    assert Q.assess({"depth": 7, "genotype_quality": 18, "zygosity": "homozygous_alt"})["grade"] == Q.EXCLUDED
    assert Q.assess({"depth": 30, "genotype_quality": 19})["grade"] == Q.EXCLUDED
    assert Q.assess({"depth": 9, "genotype_quality": 99})["grade"] == Q.EXCLUDED
    assert Q.assess({"depth": 40, "genotype_quality": 99, "call_confidence": "low"})["grade"] == Q.EXCLUDED, \
        "the bundle's own rating is honored"
    assert Q.assess({"depth": 40, "genotype_quality": 99, "call_origin": "imputed"})["grade"] == Q.EXCLUDED
    assert Q.assess({"depth": 12, "genotype_quality": 60, "zygosity": "heterozygous"})["grade"] == Q.DEMOTED
    assert Q.assess({"depth": 40, "genotype_quality": 60, "call_confidence": "medium"})["grade"] == Q.DEMOTED
    assert Q.assess({"depth": 40, "genotype_quality": 60, "zygosity": "heterozygous",
                     "allele_balance": 0.18})["grade"] == Q.DEMOTED
    assert Q.assess({"depth": 40, "genotype_quality": 60, "zygosity": "homozygous_alt",
                     "allele_balance": 0.8, "popmax_af": 0.3})["grade"] == Q.DEMOTED
    assert Q.assess({"depth": 40, "genotype_quality": 60, "zygosity": "homozygous_alt",
                     "popmax_af": 0.002})["grade"] == Q.CAPPED, "rare homozygous"
    assert Q.assess({"depth": 40, "genotype_quality": 60, "zygosity": "heterozygous",
                     "chrom": "chr6", "pos": 31_000_000})["grade"] == Q.CAPPED, "the MHC"
    assert Q.assess({"depth": 40, "genotype_quality": 60, "zygosity": "heterozygous",
                     "gene": "PMS2"})["grade"] == Q.CAPPED
    ok = Q.assess({"depth": 40, "genotype_quality": 60, "zygosity": "heterozygous", "allele_balance": 0.5,
                   "call_confidence": "high", "popmax_af": 0.3})
    assert ok["grade"] == Q.OK and ok["label"] is None and ok["covered"]


def test_missing_fields_do_not_count_against_a_call():
    assert Q.assess({"zygosity": "heterozygous"})["grade"] == Q.OK, "a VCF without DP/GQ"
    assert Q.assess({"assay": "array", "depth": None})["grade"] == Q.OK, "chips have their own gate"


def test_unconfirmed_and_frequency_wording():
    q = Q.assess({"depth": 40, "genotype_quality": 60, "zygosity": "heterozygous", **PLP})
    assert q["unconfirmed"] and q["label"] == Q.UNCONFIRMED_LABEL
    q = Q.assess({"depth": 40, "genotype_quality": 60, "zygosity": "heterozygous", "pathogenic": True})
    assert q["unconfirmed"] and Q.NO_AF_NOTE in q["label"] and "rare" not in q["label"]
    assert not Q.assess({"depth": 40, "genotype_quality": 60, "pathogenic": True, "popmax_af": 0.05})["unconfirmed"]


def test_coverage_floor_and_tier_moves():
    assert not Q.assess({"depth": 15, "genotype_quality": 60})["covered"], "called, not covered"
    assert Q.assess({"depth": 20, "genotype_quality": 20})["covered"]
    assert not Q.assess({"depth": 40, "genotype_quality": 60, "gene": "SMN1"})["covered"]
    d = Q.assess({"depth": 12, "genotype_quality": 60})
    tier, rule = Q.apply_to_tier("T1", "clinvar: P/LP", d)
    assert tier == "T2" and "demoted one tier" in rule and "depth 12" in rule
    assert Q.apply_to_tier("T3", None, d)[0] == "T3"
    stacked = Q.assess({"depth": 12, "genotype_quality": 60, "call_confidence": "medium",
                        "zygosity": "heterozygous", "allele_balance": 0.1})
    assert Q.apply_to_tier("T1", "r", stacked)[0] == "T2", "flags never stack below one tier"


def test_low_mappability_table():
    assert Q.low_mappability("chr6", 28_510_120) == "MHC" and Q.low_mappability("6", 33_480_577) == "MHC"
    assert Q.low_mappability("chr6", 33_480_578) is None
    assert Q.low_mappability("chr22", 42_125_000) == "CYP2D6"
    assert Q.low_mappability(gene="HLA-DRB1") == "HLA-DRB1"
    assert Q.low_mappability(gene="KIR2DS2") == "KIR2DS2", "an alt-contig KIR gene, by symbol"
    assert Q.low_mappability("chr17", 43_000_000, "BRCA1") is None
    # HUD-346: paralog genes added, MHC paralogs by name, LPA only at the KIV-2 repeat.
    for g in ("VWF", "ABCC6", "CFH", "CFHR3", "CYP11B1", "CYP11B2", "PRSS1", "OTOA", "HYDIN",
              "OPN1LW", "OPN1MW", "FCGR3A", "CBS", "U2AF1", "KCNE1", "CYP21A2", "C4A", "C4B"):
        assert Q.low_mappability(gene=g) == g, g
    assert Q.low_mappability("chr6", 160_589_086, "LPA") is None, "rs10455872 reads well"
    assert Q.low_mappability(gene="LPA") is None
    assert Q.low_mappability("chr6", 160_620_000, "LPA") == "LPA", "inside the KIV-2 block"
    assert Q.low_mappability("chr6", 160_620_000) == "LPA", "position alone is enough"
    assert Q.low_mappability("chr6", 160_610_999) is None and Q.low_mappability("chr6", 160_611_000) == "LPA"
    assert Q.low_mappability("chr6", 160_647_000) == "LPA" and Q.low_mappability("chr6", 160_647_001) is None
    # HUD-399: CHEK2/PKD1/NEB capped only at their duplicated exons; SDHA stays whole-gene.
    for g in ("CHEK2", "PKD1", "NEB"):
        assert Q.low_mappability(gene=g) is None, g
    assert Q.low_mappability(gene="SDHA") == "SDHA"
    assert Q.low_mappability("chr22", 28_695_868, "CHEK2") == "CHEK2", "CHEK2 c.1100delC"
    assert Q.low_mappability("chr22", 28_696_901) is None, "CHEK2 exon 10 (Ensembl) reads well"
    assert Q.low_mappability("chr22", 28_689_000) == "CHEK2" and Q.low_mappability("chr22", 28_696_393) is None
    assert Q.low_mappability("chr16", 2_097_400) == "PKD1" and Q.low_mappability("chr16", 2_135_898) == "PKD1" and Q.low_mappability("chr16", 2_135_899) is None and Q.low_mappability("chr16", 2_097_298) is None and Q.low_mappability("chr16", 2_097_299) == "PKD1"
    assert Q.low_mappability("chr16", 2_120_000) == "PKD1"
    assert Q.low_mappability("chr2", 151_579_318) == "NEB" and Q.low_mappability("chr2", 151_579_317) is None
    assert Q.low_mappability("chr2", 151_608_696) == "NEB" and Q.low_mappability("chr2", 151_608_697) is None
    assert Q.low_mappability("chr22", 28_687_738) == "CHEK2" and Q.low_mappability("chr22", 28_687_737) is None
    assert Q.low_mappability("chr2", 151_700_000) is None, "NEB outside the triplicate"
    assert Q.low_mappability(gene="TNXB") == "TNXB" and Q.low_mappability(gene="CRYAA") == "CRYAA"
    assert Q.low_mappability("chr6", 32_000_000) == "MHC", "the MHC span wins over its paralog rows"
    assert Q.low_mappability("chr21", 6_500_000) == "CBS-U2AF1-CRYAA decoy"
    kinds = {l.split("\t")[4] for l in Q.REGIONS_FILE.read_text().splitlines()[1:]
             if l and not l.startswith(("#", "chrom\t"))}
    assert kinds <= {"segdup", "mhc", "kir", "kiv2", "mhcgene", "dupexons"}, kinds


# ---------------------------------------------- the issue's regression --

class _Conn:
    """Enough of a connection for wgs_stages.assess_gene and site_calls."""

    def __init__(self, sites, variants, loci=None):
        self.sites, self.variants, self.loci = sites, variants, loci or {}

    def execute(self, sql, params=()):
        if "FROM clinvar_annotations" in sql:
            return _Cur(self.sites)
        if "genome_sources" in sql:
            return _Cur([{"kind": "genome_bundle", "vendor": None, "coverage": None}])
        if "gnomad_frequencies" in sql:
            return _Cur([])
        if "PERCENTILE_CONT" in sql:
            return _Cur([{"n": 0, "med": None}])
        if "call_status IS NOT NULL LIMIT 1" in sql:
            return _Cur([{"x": 1}] if self.loci else [])
        if "FROM user_locus_depth" in sql:
            loci = list(zip(params[1::2], params[2::2]))
            return _Cur([dict(chrom=c, pos=p, **self.loci[(c, p)]) for c, p in loci if (c, p) in self.loci])
        if "FROM variants" in sql and "AND ref = ? AND alt = ?" in sql:
            _, c, p, ref, alt = params
            return _Cur([r for r in self.variants if (r["chrom"], r["pos"], r["ref"], r["alt"]) == (c, p, ref, alt)])
        if "FROM variants" in sql:
            loci = set(zip(params[1::2], params[2::2]))
            return _Cur([r for r in self.variants if (r["chrom"], r["pos"]) in loci])
        raise AssertionError(f"unexpected SQL: {sql[:80]}")


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def __iter__(self):
        return iter(self.rows)


def _site(pos, gene="BRCA2"):
    return {"chrom": "chr13", "pos": pos, "ref": "A", "alt": "G", "rsid": f"rs{pos}",
            "clinical_significance": "Pathogenic", "review_stars": 3, "gene_symbol": gene,
            "af_exac": None, "af_tgp": None, "af_esp": None}


def _call(pos, depth, gq, zyg="homozygous_alt", gt="1/1", **kw):
    return {"chrom": "chr13", "pos": pos, "rsid": f"rs{pos}", "ref": "A", "alt": "G", "genotype": gt,
            "zygosity": zyg, "depth": depth, "genotype_quality": gq, "call_confidence": None,
            "call_origin": None, "allele_balance": None, **kw}


def test_plp_call_at_dp7_gq18_is_no_finding_and_not_covered():
    from backend.services.wgs_stages import assess_gene
    conn = _Conn([_site(100)], [_call(100, 7, 18)])
    a = assess_gene(conn, 59, "BRCA2", "acmg_sf")
    assert a["findings"] == [] and a["n_variant"] == 0, a
    assert a["n_sites_covered"] == 0 and a["status"] == "not_fully_assessed", a
    call = S.site_calls(conn, 59, [("chr13", 100)])[("chr13", 100)]
    assert call["status"] == "no_call" and call["low_confidence"]
    assert call["basis"].startswith(Q.LOW_CONFIDENCE_LABEL) and "depth 7" in call["basis"]
    assert S.phrase_absence(call).startswith("not determined (low-confidence call")


def test_demoted_finding_and_unconfirmed_label():
    from backend.services.wgs_stages import assess_gene
    conn = _Conn([_site(100)], [_call(100, 12, 60, "heterozygous", "0/1")])
    a = assess_gene(conn, 59, "BRCA2", "acmg_sf")
    f = a["findings"][0]
    assert f["evidence_tier"] == "T2" and "demoted one tier" in f["tier_rule"], f
    assert f["confirmation"] == Q.UNCONFIRMED_LABEL and Q.UNCONFIRMED_LABEL in a["statement"]
    assert a["n_sites_covered"] == 0, "DP 12 is called, not covered"
    good = assess_gene(_Conn([_site(100)], [_call(100, 35, 60, "heterozygous", "0/1")]), 59, "BRCA2", "acmg_sf")
    assert good["findings"][0]["evidence_tier"] == "T1" and good["n_sites_covered"] == 1


def test_no_negative_in_a_low_mappability_gene():
    from backend.services.wgs_stages import assess_gene
    loci = {("chr13", 100): {"depth": 40, "call_status": "hom_ref", "gq": 60, "filter": "PASS",
                             "source": "bundle:gvcf_block"}}
    ok = assess_gene(_Conn([_site(100)], [], loci), 1, "BRCA2", "acmg_sf")
    assert ok["status"] == "no_reportable_finding", ok
    pms2 = assess_gene(_Conn([_site(100, "PMS2")], [], loci), 1, "PMS2", "acmg_sf")
    assert pms2["status"] == "not_fully_assessed" and "low-mappability" in pms2["statement"], pms2


def test_no_negative_when_a_capped_exon_site_is_checked():
    """HUD-399: CHEK2 is capped only in its duplicated exons, but a gene-level negative still needs
    every site readable: 1 site in the span among 40 outside would otherwise pass the 95% bar."""
    from backend.services.wgs_stages import assess_gene

    def site(pos):
        return dict(_site(pos, "CHEK2"), chrom="chr22")

    ref = {"depth": 40, "call_status": "hom_ref", "gq": 60, "filter": "PASS", "source": "bundle:gvcf_block"}
    outside = [30_000_000 + i for i in range(40)]
    loci = {("chr22", p): ref for p in outside + [28_695_868]}
    inside = assess_gene(_Conn([site(p) for p in outside] + [site(28_695_868)], [], loci), 1, "CHEK2", "carrier")
    assert inside["status"] == "not_fully_assessed" and "low-mappability" in inside["statement"], inside
    clear = assess_gene(_Conn([site(p) for p in outside], [], loci), 1, "CHEK2", "carrier")
    assert clear["status"] == "non_carrier", clear


def test_site_calls_caps_a_capped_exon_ref():
    """A hom_ref inside a dupexons span is no_call; just outside it is a negative."""
    ref = {"depth": 40, "call_status": "hom_ref", "gq": 60, "filter": "PASS", "source": "bundle:gvcf_block"}
    loci = {("chr22", 28_695_868): ref, ("chr22", 28_700_000): ref}
    out = S.site_calls(_Conn([], [], loci), 1, [("chr22", 28_695_868), ("chr22", 28_700_000)])
    assert out[("chr22", 28_695_868)]["status"] == "no_call"
    assert out[("chr22", 28_700_000)]["status"] == "hom_ref"


def test_site_calls_shallow_ref_and_mhc():
    conn = _Conn([], [_call(100, 12, 60, "homozygous_ref", "0/0")])
    c = S.site_calls(conn, 1, [("chr13", 100)])[("chr13", 100)]
    assert c["status"] == "no_call" and not S.negative_allowed(c), "a 0/0 at depth 12 is not a negative"
    loci = {("chr6", 31_000_000): {"depth": 40, "call_status": "hom_ref", "gq": 60, "filter": "PASS",
                                   "source": "bundle:gvcf_block"}}
    m = S.site_calls(_Conn([], [], loci), 1, [("chr6", 31_000_000)])[("chr6", 31_000_000)]
    assert m["status"] == "no_call" and m["low_mappability"] == "MHC"
    assert "low-mappability" in S.phrase_absence(m)


# ------------------------------------------------------------- insights --

def _item(i, **kw):
    base = {"id": i, "source": "ClinVar", "rsid": f"rs{i}", "gene": "BRCA2", "significance": "Pathogenic",
            "review_stars": 3, "review_status": "reviewed by expert panel", "depth": 40}
    base.update(kw)
    return base


def _raw(ids):
    return {"domain": "cancer", "title": "A finding", "verdict": "carrier — one copy", "confidence": "established",
            "body": "text", "source_ids": ids}


def test_insight_loses_low_confidence_support_with_a_label():
    from backend.services import dna_insights as D
    low = _item(1, depth=7, call_quality={"grade": "excluded", "label": "low-confidence call, unconfirmed"})
    snp = _item(2, source="SNPedia", magnitude=3.0, depth=40)
    out = D._clean_insight(_raw([1, 2]), {1: low, 2: snp}, apoe_hidden=False)
    assert out is not None
    assert out["evidence_tier"] == "T3", "the T1 ClinVar call no longer supports it"
    assert "1 low-confidence call(s) not used as support" in out["tier_rule"]
    assert all("rs1" != s.get("rsid") for s in json.loads(out["sources"]))
    assert D._clean_insight(_raw([1]), {1: low}, apoe_hidden=False) is None, "no other support: no insight"


def test_demoted_call_is_never_sole_support_and_caps_confidence():
    from backend.services import dna_insights as D
    from backend.services.evidence_tiers import tier_for_item
    dem = _item(1, depth=12)
    dem["call_quality"] = {"grade": "demoted", "label": "low confidence (depth 12)"}
    dem["evidence_tier"], dem["tier_rule"] = Q.apply_to_tier(*tier_for_item(dem), {"grade": "demoted",
                                                                                  "label": "low confidence (depth 12)"})
    assert D._clean_insight(_raw([1]), {1: dem}, apoe_hidden=False) is None
    other = _item(2, source="PharmGKB", evidence_level="1A", drug="x", depth=40)
    out = D._clean_insight(_raw([1, 2]), {1: dem, 2: other}, apoe_hidden=False)
    src = {s["rsid"]: s for s in json.loads(out["sources"])}
    assert src["rs1"]["max_confidence"] == "preliminary" and src["rs1"]["evidence_tier"] == "T2"


def test_signal_drops_excluded_and_demotes():
    """Matched by chrom/pos/ref/alt, not rsID: rs1's other allele is a deep
    call and must not vouch for its DP 7 one (geneticist review)."""
    from backend.services import dna_insights as D
    seen = []

    class Conn:
        def execute(self, sql, params=()):
            if "gnomad_frequencies" in sql:
                return _Cur([])
            seen.append(sql)
            assert "FROM variants v" in sql and "zygosity IN" in sql and "v.ref = ?" in sql
            assert "rsid IN" not in sql
            return _Cur([
                {"rsid": "rs1", "chrom": "chr13", "pos": 1, "ref": "A", "alt": "G", "zygosity": "homozygous_alt",
                 "depth": 7, "genotype_quality": 18, "call_confidence": "low", "call_origin": "observed",
                 "allele_balance": 1.0, "assay": "wgs", "clinvar_af": None},
                {"rsid": "rs1", "chrom": "chr13", "pos": 1, "ref": "A", "alt": "T", "zygosity": "heterozygous",
                 "depth": 45, "genotype_quality": 99, "call_confidence": "high", "call_origin": "observed",
                 "allele_balance": 0.5, "assay": "wgs", "clinvar_af": 0.2},
                {"rsid": "rs2", "chrom": "chr13", "pos": 2, "ref": "A", "alt": "G", "zygosity": "heterozygous",
                 "depth": 12, "genotype_quality": 60, "call_confidence": "medium", "call_origin": "observed",
                 "allele_balance": 0.5, "assay": "wgs", "clinvar_af": None}])
    items = [_item(1, evidence_tier="T1", tier_rule="r1", _call=("chr13", 1, "A", "G")),
             _item(2, evidence_tier="T1", tier_rule="r2", _call=("chr13", 2, "A", "G")),
             {"source": "GWAS", "rsid": None, "trait": "height", "evidence_tier": "T3", "tier_rule": "g"}]
    out = D._apply_call_quality(Conn(), 59, items)
    assert [i.get("rsid") for i in out] == ["rs2", None]
    assert out[0]["evidence_tier"] == "T2" and out[0]["call_quality"]["grade"] == "demoted"
    assert out[0]["confirmation"] == Q.UNCONFIRMED_LABEL
    assert all("_call" not in i for i in out), "the private key never reaches the model"


def test_clinvar_af_fallback_reaches_the_insight_gate():
    """A common homozygous call with no gnomAD cache row but a ClinVar AF is
    not capped as rare (geneticist 3)."""
    from backend.services import dna_insights as D

    class Conn:
        def execute(self, sql, params=()):
            if "gnomad_frequencies" in sql:
                return _Cur([])
            return _Cur([{"rsid": "rs5", "chrom": "chr1", "pos": 5, "ref": "C", "alt": "T",
                          "zygosity": "homozygous_alt", "depth": 40, "genotype_quality": 99,
                          "call_confidence": "high", "call_origin": "observed", "allele_balance": 1.0,
                          "assay": "wgs", "clinvar_af": 0.31}])
    item = _item(5, source="PharmGKB", evidence_level="1A", gene="CYP2C19", evidence_tier="T1",
                 tier_rule="pharmgkb: level 1A", _call=("chr1", 5, "C", "T"))
    out = D._apply_call_quality(Conn(), 1, [item])
    assert out[0]["call_quality"]["grade"] == "ok" and out[0]["evidence_tier"] == "T1", out[0]


def test_gather_signal_drops_a_dp7_clinvar_call():
    """QA 4: through _gather_signal itself, a DP 7 ClinVar P/LP call never
    reaches the model."""
    from backend.services import dna_insights as D

    class Conn:
        deep = False

        def execute(self, sql, params=()):
            if "FROM user_clinvar_variants" in sql:
                return _Cur([{"rsid": "rs9", "chrom": "chr13", "pos": 9, "ref": "A", "alt": "G", "genotype": "1/1",
                              "zygosity": "homozygous_alt", "gene_symbol": "BRCA2",
                              "clinical_significance": "Pathogenic", "phenotype_list": "x",
                              "review_status": "reviewed by expert panel", "review_stars": 3,
                              "last_evaluated": None, "conflict_summary": None, "assay": "wgs", "depth": 7}])
            if "clinvar_af" in sql:
                return _Cur([{"rsid": "rs9", "chrom": "chr13", "pos": 9, "ref": "A", "alt": "G",
                              "zygosity": "homozygous_alt", "depth": 40 if self.deep else 7,
                              "genotype_quality": 99 if self.deep else 18,
                              "call_confidence": "high" if self.deep else "low", "call_origin": "observed",
                              "allele_balance": 1.0, "assay": "wgs", "clinvar_af": None}])
            return _Cur([])
    try:
        items = D._gather_signal(Conn(), 59)
        deep = Conn()
        deep.deep = True
        control = D._gather_signal(deep, 59)
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"_gather_signal failed on the fake: {e!r}")
    assert not any(i.get("rsid") == "rs9" for i in items), items
    assert any(i.get("rsid") == "rs9" for i in control), "control: the same call at DP 40 is kept"


def test_finding_excluded_directly():
    """QA 5: wgs_stages._finding returns None for an excluded call."""
    from backend.services.wgs_stages import _finding
    conn = _Conn([], [])
    assert _finding(conn, _site(100), _call(100, 7, 18)) is None
    assert _finding(conn, _site(100), _call(100, 40, 60, call_origin="imputed")) is None
    assert _finding(conn, _site(100), _call(100, 40, 60, "heterozygous", "0/1")) is not None


def test_imputed_or_low_reference_row_is_no_call_and_not_covered():
    """Geneticist 1: a 0/0 that is imputed or rated low is no negative."""
    from backend.services.wgs_stages import assess_gene
    for kw in ({"call_origin": "imputed"}, {"call_confidence": "low"}):
        row = _call(100, 40, 60, "homozygous_ref", "0/0", **kw)
        c = S.classify(row, None)
        assert c["status"] == "no_call" and c["low_confidence"], (kw, c)
        a = assess_gene(_Conn([_site(100)], [row]), 1, "BRCA2", "acmg_sf")
        assert a["n_sites_covered"] == 0 and a["status"] == "not_fully_assessed", (kw, a)


def test_all_neighborhood_sites_are_not_coverage():
    """QA 1: every site only inferred from nearby calls: not fully
    assessed, and the basis says so."""
    from backend.services.wgs_stages import assess_gene

    class Hood(_Conn):
        def execute(self, sql, params=()):
            if "PERCENTILE_CONT" in sql:
                return _Cur([{"n": 12, "med": 41.0}])
            return super().execute(sql, params)
    a = assess_gene(Hood([_site(100), _site(200)], []), 1, "BRCA2", "acmg_sf")
    assert a["status"] == "not_fully_assessed" and a["n_sites_covered"] == 0, a
    assert "inferred from nearby calls" in a["basis"], a["basis"]
    assert "2 more site(s)" in a["basis"] and "not counted as covered" in a["basis"], a["basis"]


def test_rare_homozygous_needs_evidence_of_rarity():
    base = {"depth": 40, "genotype_quality": 60, "zygosity": "homozygous_alt"}
    assert Q.assess({**base, "rsid": "rs123"})["grade"] == Q.OK, "a common SNP with no AF cached"
    assert Q.assess({**base, "rsid": None})["grade"] == Q.CAPPED, "no rsID, no AF"
    assert Q.assess({**base, "rsid": "rs123", "popmax_af": 0.004})["grade"] == Q.CAPPED
    assert Q.assess({**base, "pathogenic": True, "rsid": "rs123"})["unconfirmed"], \
        "the P/LP label still reads a missing AF as rare"


def test_pathogenic_tool_labels_a_wgs_row():
    """QA 3: get_pathogenic_variants on a sequenced genome: excluded rows out;
    the rest carry call_quality, clinical_confirmation and a moved tier."""
    import mcp_server.dna_server as DS
    import backend.services.genome_sources as GS
    rows = [
        {"rsid": "rs1", "chrom": "chr13", "pos": 1, "ref": "A", "alt": "G", "genotype": "0/1",
         "zygosity": "heterozygous", "depth": 7, "assay": "wgs", "genotype_quality": 18, "call_confidence": "low",
         "call_origin": "observed", "allele_balance": 0.5, "clinical_significance": "Pathogenic",
         "review_status": "x", "review_stars": 3, "last_evaluated": None, "phenotype_list": "x",
         "gene_symbol": "BRCA2", "evidence_tier": "T1", "tier_rule": "clinvar: P/LP", "af_exac": None,
         "af_tgp": None, "af_esp": None},
        {"rsid": "rs2", "chrom": "chr13", "pos": 2, "ref": "A", "alt": "G", "genotype": "0/1",
         "zygosity": "heterozygous", "depth": 12, "assay": "wgs", "genotype_quality": 60,
         "call_confidence": "high", "call_origin": "observed", "allele_balance": 0.5,
         "clinical_significance": "Pathogenic", "review_status": "x", "review_stars": 3,
         "last_evaluated": None, "phenotype_list": "x", "gene_symbol": "BRCA2", "evidence_tier": "T1",
         "tier_rule": "clinvar: P/LP", "af_exac": None, "af_tgp": None, "af_esp": None}]

    class Conn:
        def execute(self, sql, params=()):
            if "gnomad_frequencies" in sql or "apoe_disclosure" in sql:
                return _Cur([])
            assert "v.genotype_quality" in sql
            return _Cur(rows)

        def close(self):
            pass
    saved = (DS.get_db, DS.current_user_id, DS._hide_apoe, GS.primary_source)
    try:
        DS.get_db, DS.current_user_id = (lambda: Conn()), (lambda: 59)
        DS._hide_apoe = lambda conn, r: r
        GS.primary_source = lambda conn, uid: {"kind": "genome_bundle"}
        out = json.loads(DS.get_pathogenic_variants())
    finally:
        DS.get_db, DS.current_user_id, DS._hide_apoe, GS.primary_source = saved
    assert [r["rsid"] for r in out] == ["rs2"], out
    r = out[0]
    assert r["call_quality"] == "demoted" and r["evidence_tier"] == "T2" and "demoted one tier" in r["tier_rule"]
    assert r["clinical_confirmation"] == Q.UNCONFIRMED_LABEL and "depth 12" in r["call_quality_label"]


def test_variant_page_provenance_label():
    """QA 7: routers/variants.py _provenance carries the call-quality label."""
    import sqlite3
    from backend.routers import variants as V
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE t (chrom TEXT, pos INTEGER, rsid TEXT, zygosity TEXT, depth INTEGER, "
               "genotype_quality INTEGER, call_confidence TEXT, call_origin TEXT, allele_balance REAL, assay TEXT)")
    db.execute("INSERT INTO t VALUES ('chr13', 1, 'rs1', 'homozygous_alt', 7, 18, 'low', 'observed', 1.0, 'wgs')")
    db.execute("INSERT INTO t VALUES ('chr13', 2, 'rs2', 'heterozygous', 40, 60, 'high', 'observed', 0.5, 'wgs')")
    db.execute("INSERT INTO t VALUES ('chr13', 3, 'rs3', 'heterozygous', NULL, NULL, NULL, NULL, NULL, 'array')")
    r1, r2, r3 = db.execute("SELECT * FROM t ORDER BY pos").fetchall()
    p1 = V._provenance(r1)
    assert p1["call_quality"] == Q.EXCLUDED and p1["call_quality_label"].startswith(Q.LOW_CONFIDENCE_LABEL)
    p2 = V._provenance(r2)
    assert p2["call_quality"] == Q.OK and p2["call_quality_label"] is None
    assert "call_quality" not in V._provenance(r3), "a chip row has its own gate"


def test_reportable_sql_gates_quality():
    """The ClinVar reportable SQL calls m225's gate function, and the
    function's predicate is the policy's (the PG test runs it for real)."""
    from backend.services.clinvar_rules import REPORTABLE_SQL, low_quality_sql, reportable_sql
    for sql in (REPORTABLE_SQL, reportable_sql(), reportable_sql("u")):
        assert "NOT variant_call_low_quality(" in sql and "'array_unconfirmed'" in sql
    assert "variant_call_low_quality(u.variant_id)" in reportable_sql("u")
    mig = (ROOT / "backend/migrations/m225_bundle_callability.py").read_text()
    for term in ("v.depth < 10", "v.genotype_quality < 20", "v.call_confidence = 'low'",
                 "v.call_origin = 'imputed'", "IS DISTINCT FROM 'array'", "LANGUAGE plpgsql"):
        assert term in mig, term
        assert term.replace("v.", "x.") in low_quality_sql("x") or "plpgsql" in term, term


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn(); print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            failed += 1; print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
