#!/usr/bin/env python3
"""Every consumer of `variants` treats `0/0` and `./.` rows as what they are
(spec §2.2): a reference call is a genotype on record, never a variant, and
a no-call says nothing. An array writes a `0/0` row (alt `.`) at every
assayed reference site and a `./.` row at every no-call, so a consumer that
counts rows, lists rows or reads an allele from a row without asking what
the call is would turn a chip into hundreds of thousands of "variants".

Two kinds of check, neither needing Postgres:

  * pure functions on calls with `0/0`, `0/0` with an unknown ALT, and
    `./.` — supplement-engine dosage and triggers, the carrier panel's
    zygosity, the insight validator's genome-wide-negative ban;
  * the SQL each list, count, search and signal query sends, captured by a
    fake connection: every statement that reads `variants` (outside a
    per-row detail lookup) must carry the carried-allele predicate, and the
    ClinVar findings that feed insights and summaries must leave out
    unconfirmed chip calls.

The same consumers were run against a throwaway Postgres holding a genome
with 0/0 and ./. rows while this was written; this file keeps the rule.

    .venv/bin/python backend/services/test_reference_calls.py
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")

from backend.services.genome_sources import carries_alt_sql  # noqa: E402

CARRIED_V = carries_alt_sql("v")
CARRIED_BARE = "zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')"


# ------------------------------------------------------------- harness --

class _Row(dict):
    def __getitem__(self, k):
        if isinstance(k, int):
            return list(self.values())[k] if self else 0
        return self.get(k, 0)

    def keys(self):  # noqa: D401 — dict-like rows, as the wrapper's
        return super().keys()


class _Cursor:
    def __init__(self, rows=None):
        self._rows = rows or []

    def fetchone(self):
        return self._rows[0] if self._rows else _Row(count=0, n=0)

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)

    @property
    def rowcount(self):
        return 0


class FakeConn:
    """Records every statement; answers counts with zero and lists with nothing."""

    def __init__(self):
        self.sql: list[str] = []

    def execute(self, sql, params=None):
        self.sql.append(" ".join(sql.split()))
        return _Cursor()

    def commit(self):
        pass

    def rollback(self):
        pass


def reads_variants(stmt: str) -> bool:
    return bool(re.search(r"\b(FROM|JOIN)\s+variants\b", stmt))


def carried(stmt: str) -> bool:
    return CARRIED_V in stmt or CARRIED_BARE in stmt


class _User:
    user_id = 7
    email = "person@example.com"


# ------------------------------------------------- supplement engine --

def test_supplement_dosage_on_reference_and_no_calls():
    from backend.services import supplement_engine as E
    # A chip's reference call: alt unknown.
    assert E.risk_allele_copies("0/0", "C", ".", "C") == (2, "forward"), "the reference risk allele, twice"
    assert E.risk_allele_copies("0/0", "C", ".", "T")[0] == 0, "neither ref nor its complement: none carried"
    assert E.risk_allele_copies("0/0", "C", ".", "G")[0] is None, "G complements C: a strand guess"
    assert E.risk_allele_copies("0/0", "C", ".", "G", forward=True)[0] == 0, "declared forward: none carried"
    assert E.risk_allele_copies("0", "A", ".", "G")[0] == 0, "haploid reference call"
    # A WGS reference call with its ALT on record.
    assert E.risk_allele_copies("0/0", "C", "T", "T")[0] == 0
    # No-calls say nothing.
    assert E.risk_allele_copies("./.", "C", ".", "C")[0] is None
    assert E.risk_allele_copies("./.", "C", "T", "T")[0] is None


def test_supplement_trigger_never_fires_on_a_reference_or_no_call():
    from backend.services import supplement_engine as E
    mapping = {"risk_allele": "T", "gene": "MTHFR", "min_copies": 1}
    assert E.genetic_trigger("rs1801133", mapping, ("0/0", "G", "."), True) is None
    assert E.genetic_trigger("rs1801133", mapping, ("./.", "G", "A"), True) is None
    assert E.genetic_trigger("rs1801133", mapping, ("0/1", "G", "T"), True)["copies"] == 1


def test_hfe_exclusion_not_triggered_by_reference_calls():
    from backend.services import supplement_engine as E
    info = E.GENETIC_CONDITION_EXCLUSIONS["hemochromatosis"] if "hemochromatosis" in E.GENETIC_CONDITION_EXCLUSIONS \
        else next(v for v in E.GENETIC_CONDITION_EXCLUSIONS.values()
                  if any(m["rsid"] == "rs1800562" for m in v.get("genetic_markers", [])))
    calls = {"rs1800562": ("0/0", "G", "."), "rs1799945": ("./.", "C", "G")}
    assert E.evaluate_condition("hfe", info, calls, True) is None


# ------------------------------------------------------- carrier panel --

def test_carrier_panel_reads_hemizygous_as_affected_and_needs_a_carried_row():
    src = (ROOT / "backend/services/wgs_stages.py").read_text()
    assert '"affected_genotype" if zyg & {"homozygous_alt", "hemizygous"}' in src
    assert "AND zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous') LIMIT 1" in src, \
        "the allele-exact row behind a finding must carry the allele"


# ------------------------------------------------------------ insights --

def test_validator_bans_genome_wide_negatives():
    from backend.services.insight_validator import banned_problems
    for text in ("You have no pathogenic variants in BRCA1.",
                 "Your chip found no known disease-causing mutations.",
                 "There are no likely pathogenic findings."):
        assert banned_problems(text, "body"), text
    assert not banned_problems("You carry one pathogenic variant in BRCA1.", "body")


def test_insight_signal_reads_carried_alleles_and_confirmed_clinvar():
    import backend.services.dna_insights as DI
    conn = FakeConn()
    try:
        DI._gather_signal(conn, 7)
    except Exception:  # noqa: BLE001 — later sources need real rows; the SQL is what is checked
        pass
    stmts = conn.sql
    snp = [s for s in stmts if "snpedia_annotations" in s and reads_variants(s)]
    assert snp and all(carried(s) for s in snp), "SNPedia signal from carried calls only"
    cv = [s for s in stmts if "FROM user_clinvar_variants" in s]
    assert cv and all("confirmation IS DISTINCT FROM 'array_unconfirmed'" in s for s in cv), \
        "unconfirmed chip calls never reach insights"
    pgx = [s for s in stmts if "pharmgkb_annotations" in s and reads_variants(s)]
    assert pgx and all(carried(s) for s in pgx)
    cg = [s for s in stmts if "clingen_variants" in s]
    assert cg and all(carried(s) and "af_exac" in s for s in cg), "ClinGen: carried, and the chip frequency gate"
    prompt = DI.__dict__.get("SYSTEM_PROMPT") or (ROOT / "backend/services/dna_insights.py").read_text()
    assert "genome-wide negative" in prompt


# ---------------------------------------------------- lists and counts --

def test_stats_count_carried_calls_and_reportable_findings():
    from backend.routers import stats as ST
    sql = " ".join(ST._core_counts_sql().split())
    subqueries = re.split(r"\(SELECT ", sql)[1:]
    for sq in subqueries:
        if re.search(r"\bvariants\b", sq.split(") AS")[0]):
            assert carried(sq), f"a count over variants without the carried predicate: {sq[:120]}"
    for name in ("pathogenic_count", "likely_pathogenic_count"):
        piece = sql[:sql.index(f"AS {name}")].rsplit("(SELECT", 1)[1]
        assert "confirmation IS DISTINCT FROM 'array_unconfirmed'" in piece, name


def test_variant_browser_lists_carried_calls_only():
    from backend.routers import variants as V
    calls = [
        lambda c: V.list_variants(page=1, page_size=50, chrom=None, zygosity=None, has_annotation=None,
                                  min_magnitude=None, repute=None, sort_by="chrom_pos", sort_order="asc",
                                  user=_User, conn=c),
        lambda c: V.list_variants(page=1, page_size=50, chrom="chr1", zygosity=None, has_annotation=True,
                                  min_magnitude=2.0, repute="bad", sort_by="magnitude", sort_order="desc",
                                  user=_User, conn=c),
        lambda c: V.get_important_variants(page=1, page_size=50, min_magnitude=2.0, repute=None, user=_User, conn=c),
        lambda c: V.get_clinical_variants(page=1, page_size=50, significance="Pathogenic", total_hint=None,
                                          user=_User, conn=c),
        lambda c: V.get_trait_variants(page=1, page_size=50, user=_User, conn=c),
        lambda c: V.get_pharmacogenomic_variants(page=1, page_size=50, drug=None, gene=None, user=_User, conn=c),
        lambda c: V.get_gwas_variants(page=1, page_size=50, trait=None, gene=None, min_p_value=None,
                                      user=_User, conn=c),
        lambda c: V.get_notable_findings(limit=20, user=_User, conn=c),
    ]
    for fn in calls:
        conn = FakeConn()
        fn(conn)
        for s in conn.sql:
            if not reads_variants(s) or "statement_timeout" in s:
                continue
            if "user_allele_matches m JOIN gwas_associations" in s:
                continue        # GWAS notable: m.copies >= 1 is the carried test there
            if "INNER JOIN snpedia_annotations s ON v.rsid = s.rsid INNER JOIN user_allele_matches m" in s:
                continue        # SNPedia notable: a genotype page bound to the call
            assert carried(s), f"a list over variants without the carried predicate: {s[:160]}"
    conn = FakeConn()
    V.get_notable_findings(limit=20, user=_User, conn=conn)
    cv = [s for s in conn.sql if "FROM user_clinvar_variants" in s]
    assert cv and "confirmation IS DISTINCT FROM 'array_unconfirmed'" in cv[0], "notable leaves out unconfirmed chip calls"


def test_reference_calls_are_browsable_by_name():
    from backend.routers import variants as V
    conn = FakeConn()
    V.list_variants(page=1, page_size=50, chrom=None, zygosity="homozygous_ref", has_annotation=None,
                    min_magnitude=None, repute=None, sort_by="chrom_pos", sort_order="asc", user=_User, conn=conn)
    assert any("v.zygosity = %s" in s or "v.zygosity = ?" in s for s in conn.sql)
    assert not any(carried(s) for s in conn.sql), "an explicit zygosity filter replaces the default"


def test_trait_keywords_are_bound_parameters():
    from backend.routers import variants as V
    conn = FakeConn()
    V.get_trait_variants(page=1, page_size=50, user=_User, conn=conn)
    assert not any("'%%skin%%'" in s or "LIKE '%" in s for s in conn.sql), "keywords inlined into SQL"


def test_search_and_autocomplete_find_carried_calls():
    from backend.routers import search as SE
    SE._pg_trgm_available = False
    conn = FakeConn()
    SE._search_dna_variants(conn, 7, "rs429358", 10)
    for s in conn.sql:
        if reads_variants(s):
            assert carried(s), s[:160]
    conn = FakeConn()
    SE.autocomplete_rsid("rs42", limit=10, user=_User, conn=conn)
    assert conn.sql and all(carried(s) for s in conn.sql if reads_variants(s))


def test_gene_cache_counts_carried_calls():
    import backend.services.gene_cache as GC
    conn = FakeConn()

    class _Ctx:
        def __enter__(self):
            return conn

        def __exit__(self, *a):
            return False

    saved = GC.get_db_context
    GC.get_db_context = lambda: _Ctx()
    try:
        GC.refresh_user_gene_cache(7)
    finally:
        GC.get_db_context = saved
    populates = [
        s for s in conn.sql
        if "INSERT INTO user_gene_variants" in s or "INSERT INTO user_gene_variant_counts" in s
    ]
    assert len(populates) == 1, f"expected single-pass CTE populating both tables, got {len(populates)}"
    stmt = populates[0]
    assert "INSERT INTO user_gene_variants" in stmt and "INSERT INTO user_gene_variant_counts" in stmt
    assert stmt.count(CARRIED_V) == 2, "both the SNPedia and the ClinVar branch"


def test_qc_counts_variants_over_carried_calls():
    from backend.services import genome_qc as Q
    src = (ROOT / "backend/services/genome_qc.py").read_text()
    body = src[src.index("def run_qc("):src.index("def latest_qc(")]
    assert "COUNT(*) FILTER (WHERE {_CARRIED}) AS n," in body, "n_variants counts carried calls"
    assert "upper(alt) IN ('A','C','G','T')" in body, "an unknown ALT is not a transversion"
    assert "/ n_rows" in body, "the call rate is over every row"
    assert Q._CARRIED == CARRIED_BARE


def test_density_view_counts_carried_calls():
    src = (ROOT / "backend/migrations/m157_variant_density_carried.py").read_text()
    assert "WHERE zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')" in src


def test_pipeline_scans_skip_reference_calls():
    for rel in ("pipeline/snpedia_client.py", "pipeline/snpedia_genotypes.py",
                "pipeline/alphamissense_client.py", "backend/services/gnomad.py"):
        assert CARRIED_BARE in (ROOT / rel).read_text(), rel


# -------------------------------------------------------------- runner --

def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
