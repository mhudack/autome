#!/usr/bin/env python3
"""Twin genomes (HUD-109 §9.7, phase A paths).

Two genomes identical everywhere except at the listed positions: one
carries the ε4/ε4 haplotype's alleles there (rs429358, the ε4 proxies, a
rare PPV variant, a far AMR proxy, the APOC1 insertion written the
Ensembl way, a deletion over a listed site, a gene-body variant with no
ID), with the annotations, allele bindings, gene rows and stored counts
that come with them; the other is ε3/ε3, which on a whole genome means no
rows there at all. A second pair does the same for ε2/ε2.

For a person hiding APOE ("ask" and "hide"), every phase-A path must
answer the same for both, apart from ids and timestamps: the variant,
search, ClinVar, GWAS, PharmGKB and allele-match tools, site lookups by
rsID and position, the SQL tool over every gated table, gene counts,
genome-wide counts, insights and actions, the variant detail page, and the
filter that builds the insight-generation context. Scores are hidden by id
in phase A (the gated scores differ between the twins here, and must not
show); the score twin test is phase B's.

With "show" the same calls must differ, or the test proves nothing.

    .venv/bin/python mcp_server/test_apoe_twin_genomes.py
"""

from __future__ import annotations

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")
os.environ.setdefault("FULLDNA_SQL_ALLOW_SQLITE", "1")
os.environ.pop("FLY_APP_NAME", None)

import test_apoe_preference as P  # noqa: E402
import test_mcp_tenancy as T  # noqa: E402
import dna_server as D  # noqa: E402

from backend.services import disclosure as DISC  # noqa: E402

KEY = DISC.APOE_PREF_KEY

# Shared, visible rows both twins carry (ids 100+), including region rows
# that predict nothing: they must stay visible and identical.
SHARED = [
    (100, "rs9001", "chr19", 44800000, "A", "G"),      # in the old 44.8-45.0 window, off the list
    (101, "rs9002", "chr19", 44895012, "C", "T"),      # TOMM40 body, off the list (checked below)
    (102, "rs9003", "chr19", 45000000, "G", "A"),
    (103, "rs9004", "chr7", 117559590, "T", "C"),
]
# ε4/ε4 haplotype alleles at listed positions (ids 200+).
E4_ROWS = [
    (200, "rs429358", "chr19", 44908684, "T", "C"),
    (201, "rs769449", "chr19", 44906745, "G", "A"),
    (202, "rs4420638", "chr19", 44919689, "A", "G"),
    (203, "rs2075650", "chr19", 44892362, "A", "G"),
    (204, ".", "chr19", 44848259, "C", "G"),           # PPV-only
    (205, ".", "chr19", 44914382, "C", "CTTCG"),       # rs11568822, Ensembl's position
    (206, ".", "chr19", 44905000, "G", "A"),           # gene body, unlisted variant
    (207, "rs6857", "chr19", 44888997, "C", "T"),
    (208, ".", "chr19", 44908680, "AAAAAAAAAA", "A"),  # a deletion over rs429358
]
E2_ROWS = [
    (300, "rs7412", "chr19", 44908822, "C", "T"),
    (301, ".", "chr19", 44909976, "G", "T"),           # rs1065853, no ID
    (302, "rs445925", "chr19", 44912383, "G", "A"),
    (303, "rs62117160", "chr19", 44728895, "G", "A"),  # AMR ε2 proxy, outside 44.8-45.0
    (304, ".", "chr19", 44740135, "A", "AAT"),
]
GENE_OF = {44906745: "APOE", 44908684: "APOE", 44908822: "APOE", 44909976: "APOE", 44905000: "APOE",
           44892362: "TOMM40", 44888997: "TOMM40", 44895012: "TOMM40", 44919689: "APOC1", 44914382: "APOC1",
           44912383: "APOC1", 44848259: "NECTIN2", 44728895: "BCL3", 44740135: "BCL3", 44908680: "APOE"}


def _genome(listed: list):
    """One twin. `listed` are its rows at listed positions (empty: ε3/ε3)."""
    conn = P._seed()
    conn.executescript("""
        DELETE FROM variants WHERE user_id = 1;
        DELETE FROM user_allele_matches WHERE user_id = 1;
        DELETE FROM user_gene_variant_counts WHERE user_id = 1;
        DELETE FROM user_locus_depth WHERE user_id = 1;
        CREATE TABLE IF NOT EXISTS user_callable_blocks (user_id INTEGER, chrom TEXT, start_pos INTEGER, end_pos INTEGER,
            min_depth INTEGER, gq INTEGER, call_status TEXT, filter TEXT, source TEXT);
        DELETE FROM user_callable_blocks WHERE user_id = 1;
        DELETE FROM user_apoe;
        DELETE FROM clinvar_annotations WHERE id >= 60;
        CREATE TABLE user_gene_variants (user_id INTEGER, symbol TEXT, variant_id INTEGER, rsid TEXT);
        -- What get_database_stats and get_drug_interactions also read.
        CREATE TABLE IF NOT EXISTS blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER);
        CREATE TABLE IF NOT EXISTS blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER,
                                                       biomarker_name TEXT, flag TEXT);
        CREATE TABLE IF NOT EXISTS manual_workouts (id INTEGER PRIMARY KEY, user_id INTEGER, status TEXT);
        CREATE TABLE IF NOT EXISTS manual_sets (id INTEGER PRIMARY KEY, user_id INTEGER, exercise_name TEXT, workout_id INTEGER);
        CREATE TABLE IF NOT EXISTS oura_workouts (id TEXT PRIMARY KEY, user_id INTEGER);
        CREATE TABLE IF NOT EXISTS pharmgkb_alleles (id INTEGER PRIMARY KEY, clinical_annotation_id TEXT,
                                                     genotype TEXT, annotation_text TEXT, allele_function TEXT);
        CREATE TABLE IF NOT EXISTS family_medical_history (id INTEGER PRIMARY KEY, user_id INTEGER, relation TEXT, condition TEXT, age_of_onset INTEGER, notes TEXT);
        CREATE TABLE IF NOT EXISTS personal_medical_history (id INTEGER PRIMARY KEY, user_id INTEGER, condition TEXT, diagnosed_year INTEGER, status TEXT, treatment TEXT, notes TEXT);
        CREATE TABLE IF NOT EXISTS health_questionnaire (id INTEGER PRIMARY KEY, user_id INTEGER, question_key TEXT, answer TEXT, details TEXT);
        CREATE TABLE IF NOT EXISTS health_notes (id INTEGER PRIMARY KEY, user_id INTEGER, note_type TEXT, title TEXT, content TEXT, date TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS user_profile (user_id INTEGER PRIMARY KEY, date_of_birth TEXT, height_cm REAL, education TEXT);
    """)
    rows = SHARED + listed
    for vid, rsid, chrom, pos, ref, alt in rows:
        conn.execute("INSERT INTO variants (id, user_id, user_email, rsid, chrom, pos, ref, alt, genotype, zygosity, "
                     "depth) VALUES (?, 1, 'alice@example.com', ?, ?, ?, ?, ?, '0/1', 'heterozygous', 31)",
                     (vid, rsid, chrom, pos, ref, alt))
        gene = GENE_OF.get(pos, "TOMM40" if 44890569 <= pos <= 44903689 else "GENE7")
        conn.execute("INSERT INTO user_gene_variants VALUES (1, ?, ?, ?)", (gene, vid, rsid))
        conn.execute("INSERT INTO user_locus_depth (user_id, chrom, pos, depth, source, imported_at) "
                     "VALUES (1, ?, ?, 30, 'fixture', NULL)", (chrom, pos))
        if rsid.startswith("rs"):
            conn.execute("INSERT OR IGNORE INTO snpedia_annotations VALUES (?, ?, 'bad', ?)",
                         (rsid, 3.0 if pos in GENE_OF else 1.5, f"page for {rsid}"))
            conn.execute("""INSERT INTO user_allele_matches (user_id, source, variant_id, source_id, rsid, strand,
                            copies, source_allele, user_genotype, source_genotype, magnitude, repute, summary)
                            VALUES (1, 'snpedia', ?, 0, ?, 'forward', NULL, NULL, 'AG', '(A;G)', 2.5, 'bad', ?)""",
                         (vid, rsid, f"page for {rsid}"))
    # Callable reference blocks: one neutral block on chr1, plus realistic
    # DRAGEN gVCF blocks around APOE proxy rs4420638 (chr19:44919689) — split
    # into [pos-1] / [pos+1] when the twin carries the variant, continuous when
    # hom_ref. Under APOE-hidden, both twins must look identical (HUD-507).
    conn.execute("INSERT INTO user_callable_blocks VALUES (1, 'chr1', 1000000, 1002000, 38, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block')")
    carried_pos = {p for _, _, c, p, _, _ in listed if c in ("chr19", "19")}
    if 44919689 in carried_pos:
        conn.execute("INSERT INTO user_callable_blocks VALUES (1, 'chr19', 44919000, 44919688, 36, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block')")
        conn.execute("INSERT INTO user_callable_blocks VALUES (1, 'chr19', 44919690, 44920000, 36, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block')")
    else:
        conn.execute("INSERT INTO user_callable_blocks VALUES (1, 'chr19', 44919000, 44920000, 36, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block')")
    # Stored per-gene counts, as gene_cache writes them: they count every row.
    counts: dict[str, int] = {}
    for vid, rsid, chrom, pos, ref, alt in rows:
        g = GENE_OF.get(pos, "TOMM40" if 44890569 <= pos <= 44903689 else "GENE7")
        counts[g] = counts.get(g, 0) + 1
    for g, n in counts.items():
        conn.execute("INSERT INTO user_gene_variant_counts VALUES (1, ?, ?, 3.0)", (g, n))
    # Reference rows, the same for both twins (ClinVar and GWAS at listed
    # positions; a GWAS cholesterol trait at an ε2 proxy).
    conn.executescript("""
        INSERT INTO clinvar_annotations VALUES
            (60, 'rs429358', 'chr19', 44908684, 'T', 'C', 'risk factor', 'no assertion criteria provided',
             0, '2020-01-01', 'Late-onset disorder', 'APOE', 17864, NULL, NULL),
            (63, 'rs445925', 'chr19', 44912383, 'G', 'A', 'Pathogenic', 'reviewed by expert panel',
             3, '2020-01-01', 'Hyperlipidemia', 'APOC1', 9999, NULL, NULL),
            (64, 'rs9004', 'chr7', 117559590, 'T', 'C', 'Pathogenic', 'reviewed by expert panel',
             3, '2020-01-01', 'Cystic fibrosis', 'CFTR', 7105, NULL, NULL);
        INSERT INTO gwas_associations VALUES
            (71, 'rs445925', 'LDL cholesterol', 'low density lipoprotein cholesterol measurement', 'APOC1',
             1e-200, 0.2, '9', 'rs445925-A', 'beta', 'decrease', NULL, 0.2, 'SD', 'Graham SE', '2021-12-01',
             NULL, '1,000,000', NULL, NULL),
            (72, 'rs9002', 'LDL cholesterol', 'low density lipoprotein cholesterol measurement', 'TOMM40',
             1e-9, 0.01, '9', 'rs9002-T', 'beta', 'increase', NULL, 0.01, 'SD', 'Graham SE', '2021-12-01',
             NULL, '1,000,000', NULL, NULL);
        INSERT INTO pharmgkb_annotations (id, rsid, gene, drug, phenotype_category, evidence_level, phenotype)
        VALUES (81, 'rs7412', 'APOE', 'atorvastatin', 'Efficacy', '3', 'LDL response'),
               (82, 'rs9004', 'CFTR', 'ivacaftor', 'Efficacy', '1A', 'response');
    """)
    # Scores: the gated ones differ between the twins (as they would), the
    # rest are identical. Hidden by id in phase A.
    e4 = bool(listed)
    conn.execute("DELETE FROM prs_scores")
    conn.executemany("INSERT INTO prs_scores VALUES (1, ?, ?, 'clinical', 'clinical', ?, ?, ?, 1, NULL, 'EUR', ?, "
                     "NULL, '2026-10-10', ?, 1, 0)",
                     [("PGS000334", "Late-onset Alzheimer's disease", 2.0 if e4 else 0.1, 2.5 if e4 else -0.2,
                       99 if e4 else 41, 0.9, "in_app"),
                      ("PGS000019", "Coronary artery disease", 0.5 if e4 else 0.1, 0.9 if e4 else 0.3,
                       82 if e4 else 61, 0.9, "in_app"),
                      ("PGS002269", "Age-related macular degeneration", 0.2 if e4 else 0.4, 0.1 if e4 else 0.5,
                       54 if e4 else 69, 0.9, "in_app"),
                      # A vendored score with a weight at rs7412 itself (review S1).
                      ("PGS000302", "Diastolic blood pressure", 0.31 if e4 else 0.27, 0.4 if e4 else 0.1,
                       66 if e4 else 54, 0.98 if e4 else 0.97, "in_app"),
                      # A pgsc_calc score nobody has checked for APOE.
                      ("PGS000027", "Body mass index", 1.1 if e4 else 1.0, 0.6 if e4 else 0.5,
                       73 if e4 else 69, 0.95, "pgsc_calc"),
                      ("PGS000125", "Type 2 diabetes", 0.3, 0.4, 66, 0.9, "in_app")])
    # Phase B1: the APOE-excluded versions, as the stage stores them for
    # everyone. They don't read the hidden positions, so they are the same
    # for both twins (test_score_twins below checks that from genotypes).
    conn.executemany("INSERT INTO prs_scores VALUES (1, ?, ?, 'clinical', 'clinical', ?, ?, ?, 1, NULL, 'EUR', 0.9, "
                     "NULL, '2026-10-10', 'in_app', 1, 1)",
                     [("PGS000019", "Coronary artery disease", 0.2, 0.25, 60),
                      ("PGS002269", "Age-related macular degeneration", 0.3, 0.3, 62),
                      ("PGS000302", "Diastolic blood pressure", 0.29, 0.2, 58)])
    conn.execute("DELETE FROM absolute_risk")
    cols = ("condition, model, horizon_years, status, risk_low, risk_mid, risk_high, baseline_low, baseline_mid, "
            "baseline_high, risk_without_prs, risk_with_prs, prs_pgs_id, prs_percentile, prs_hr_per_sd, prs_source, "
            "family_multiplier, family_leads, inputs, missing_inputs, referral_flags")
    w = 0.09 if e4 else 0.07          # what the PRS made of the same baseline
    conn.executemany(f"INSERT INTO absolute_risk (user_id, {cols}) VALUES (1, {', '.join('?' * 21)})", [
        ("cardiovascular disease", "PREVENT-2023", 10, "estimated", 0.064, 0.08, 0.096, None, None, None,
         0.08, w, "PGS000019", 82 if e4 else 61, 1.3, "HR per SD from Inouye 2018", 1.4, 1 if e4 else 0,
         '{"age": {"value": 52}}', "[]", "[]"),
        ("coronary artery disease", "incidence-x-PRS", 10, "estimated", w * 0.8, w, w * 1.2, 0.04, 0.05, 0.06,
         0.05, w, "PGS000019", 82 if e4 else 61, 1.3, "HR per SD from Inouye 2018", None, 0,
         '{"age": {"value": 52}}', "[]", "[]"),
        ("type 2 diabetes", "incidence-x-PRS", 10, "estimated", 0.08, 0.1, 0.12, 0.07, 0.09, 0.11,
         0.09, 0.1, "PGS000125", 66, 1.5, "x", None, 0, '{"age": {"value": 52}}', "[]", "[]")])
    # And the risk computed from PGS000019_xAPOE: the same for both twins.
    conn.executemany(f"INSERT INTO absolute_risk (user_id, {cols}, apoe_excluded) VALUES (1, {', '.join('?' * 21)}, 1)", [
        ("cardiovascular disease", "PREVENT-2023", 10, "estimated", 0.064, 0.08, 0.096, None, None, None,
         0.08, 0.083, "PGS000019", 60, 1.29, "HR per SD scaled — an approximation", 1.4, 0,
         '{"age": {"value": 52}}', "[]", "[]"),
        ("coronary artery disease", "incidence-x-PRS", 10, "estimated", 0.0424, 0.053, 0.0636, 0.04, 0.05, 0.06,
         0.05, 0.053, "PGS000019", 60, 1.29, "HR per SD scaled — an approximation", None, 0,
         '{"age": {"value": 52}}', "[]", "[]")])
    # A prior resting on a withheld score; its observed measures are the same.
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS prior_phenotype_status (user_id INTEGER, entry_key TEXT, prior_label TEXT,
            prior_type TEXT, prior_value TEXT, prior_percentile REAL, prior_tier TEXT, prior_available INTEGER,
            observed TEXT, latest_observed TEXT, trend TEXT, status TEXT, rule TEXT, framing TEXT,
            map_version TEXT, evaluated_at TEXT, apoe_excluded INTEGER NOT NULL DEFAULT 0);
        DELETE FROM prior_phenotype_status;
    """)
    conn.execute("INSERT INTO prior_phenotype_status VALUES (1, 'dbp_prs', 'Diastolic blood pressure PRS', 'prs', ?, "
                 "?, 'T2', 1, '[{\"v\": 78}]', '{\"v\": 78}', 'flat', ?, 'r', ?, 'v1', '2026-10-10', 0)",
                 (json.dumps({"prs": {"pgs_id": "PGS000302", "percentile": 66 if e4 else 54}}), 66 if e4 else 54,
                  "concordant" if e4 else "insufficient-data", f"prior at the {66 if e4 else 54}th percentile"))
    conn.execute("INSERT INTO prior_phenotype_status VALUES (1, 'dbp_prs', 'Diastolic blood pressure PRS', 'prs', ?, "
                 "58, 'T2', 1, '[{\"v\": 78}]', '{\"v\": 78}', 'flat', 'insufficient-data', 'r', 'f', 'v1', "
                 "'2026-10-10', 1)", (json.dumps({"prs": {"pgs_id": "PGS000302_xAPOE", "percentile": 58}}),))
    # Stored counts, as the importer and QC wrote them: every row counted.
    n_rows = conn.execute("SELECT COUNT(*) FROM variants WHERE user_id = 1").fetchone()[0]
    visible = len(SHARED)
    # The primary source from before HUD-109 (unmarked: every row counted),
    # an earlier import's (unmarked, its rows gone), and one written by the
    # loader since (marked, the visible rows only — the same for both).
    conn.execute("UPDATE genome_sources SET counts = ?, call_counts = ?, concordance = ? WHERE user_id = 1",
                 (json.dumps({"stored": n_rows}), None, None))
    conn.execute("INSERT INTO genome_sources (id, user_id, kind, build_in, build_out, file_sha256, job_id, counts, "
                 "coverage, concordance, is_primary, imported_at, call_counts) VALUES "
                 "(2, 1, 'array', 'GRCh37', 'GRCh38', 'old', 'j0', ?, '{}', ?, 0, '2026-01-01', ?)",
                 (json.dumps({"stored": n_rows + 5}), json.dumps({"rate": 0.99, "sites": n_rows}),
                  json.dumps({"rows": n_rows + 5})))
    conn.execute("INSERT INTO genome_sources (id, user_id, kind, build_in, build_out, file_sha256, job_id, counts, "
                 "coverage, concordance, is_primary, imported_at, call_counts) VALUES "
                 "(3, 1, 'wgs_vcf', 'GRCh38', 'GRCh38', 'new', 'j1', ?, '{}', NULL, 0, '2026-02-01', ?)",
                 (json.dumps({"stored": visible, "apoe_excluded": True}),
                  json.dumps({"rows": visible, "variant_calls": visible, "apoe_excluded": True})))
    # Job lines as the importer writes them since HUD-109 (the visible count).
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS upload_jobs (id TEXT PRIMARY KEY, user_id INTEGER, job_type TEXT, status TEXT,
            filename TEXT, progress_current INTEGER, progress_total INTEGER, error_message TEXT, created_at TEXT,
            started_at TEXT, completed_at TEXT, error_code TEXT, status_line TEXT, file_sha256 TEXT);
        DELETE FROM upload_jobs;
    """)
    conn.execute("INSERT INTO upload_jobs (id, user_id, job_type, status, filename, progress_current, "
                 "progress_total, error_message, created_at) VALUES ('job-1', 1, 'vcf', 'completed', 'g.vcf.gz', "
                 "?, ?, ?, '2026-10-10')", (visible, visible, f"Complete: {visible:,} variants in 1.0min."))
    conn.executescript("""
        DROP TABLE IF EXISTS variant_density_1mb;
        CREATE TABLE variant_density_1mb AS
            SELECT user_id, chrom, (pos / 1000000) * 1000000 AS bin_start, COUNT(*) AS count FROM variants
            WHERE zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
            GROUP BY user_id, chrom, (pos / 1000000) * 1000000;
        CREATE TABLE IF NOT EXISTS genome_qc_reports (id INTEGER PRIMARY KEY, user_id INTEGER, n_variants INTEGER,
            n_snv INTEGER, titv REAL, het_hom REAL, depth_mean REAL, sex_inferred TEXT, status TEXT,
            failures TEXT, warnings TEXT, apoe_excluded INTEGER, created_at TEXT);
        DELETE FROM genome_qc_reports;
    """)
    # A report from before HUD-109: it counted the hidden rows.
    conn.execute("INSERT INTO genome_qc_reports VALUES (1, 1, ?, ?, ?, ?, 31.0, 'male', 'pass', '[]', ?, 0, "
                 "'2026-10-10')", (n_rows, n_rows - 1, 2.0 + n_rows / 1000, 1.5 + n_rows / 1000,
                                  json.dumps([f"{n_rows} variants"])))
    # Insights and actions: the same text for both (generated before any
    # of this, unknown provenance), plus one written while hidden.
    conn.execute("DELETE FROM dna_insights")
    conn.execute("INSERT INTO dna_insights (id, user_id, rank, domain, title, verdict, confidence, body, action, "
                 "evidence_tier, tier_rule, sources, data_refs, generated_at, summary, apoe_disclosure_at_generation) "
                 "VALUES (1, 1, 1, 'nutrition', 'Caffeine Metabolism', 'Fast', 'moderate', 'CYP1A2', NULL, 'T1', "
                 "'seed', '[]', '[]', '2026-10-10', NULL, NULL), "
                 "(2, 1, 2, 'brain', 'Move more', 'Regular exercise lowers dementia risk', 'likely', 'Walk.', "
                 "NULL, 'T2', 'seed', '[]', '[]', '2026-10-10', NULL, 'hide')")
    conn.commit()
    T._clear_caller()
    return conn


_IDS = re.compile(r'"(id|variant_id|source_id|generated_at|created_at|computed_at|scored_at|refreshed_at)":\s*[^,}\]]+')


def _norm(text: str) -> str:
    return _IDS.sub(r'"\1": _', text)


CALLS = [
    ("lookup_variants", {"mode": "search", "query": "rs"}),
    ("lookup_variants", {"mode": "search", "query": "TOMM40"}),
    ("lookup_variants", {"mode": "search", "query": "rs769449"}),
    ("lookup_variants", {"mode": "search", "query": "page"}),
    ("lookup_variants", {"mode": "high_magnitude", "min_magnitude": 0}),
    ("get_genetic_risk", {"kind": "pathogenic", "min_review_stars": 0}),
    ("get_genetic_risk", {"kind": "pathogenic", "limit": 1, "min_review_stars": 0}),
    ("lookup_variants", {"mode": "traits", "query": "cholesterol", "carried_only": False}),
    ("lookup_variants", {"mode": "traits", "query": "cholesterol", "carried_only": True}),
    ("get_pgx", {"view": "interactions"}),
    ("get_health_briefing", {"include_stats": True}),
    ("get_dna_insights", {}), ("get_dna_insights", {"query": "dementia"}),
    ("get_health_profile", {"sections": ["actions"], "action_status": "all"}),
    ("get_genetic_risk", {"kind": "prs", "panel": "all"}),
    ("get_genetic_risk", {"kind": "prs", "panel": "all", "extremes_only": True}),
    ("get_genetic_risk", {"kind": "absolute_risk"}),
    ("get_genetic_risk", {"kind": "prior_phenotype"}),
    *[("lookup_variants", {"mode": "site", "rsid": r}) for r in ("rs429358", "rs7412", "rs769449", "rs62117160", "rs6857")],
    *[("lookup_variants", {"mode": "site", "chrom": "chr19", "pos": p}) for p in (44908684, 44848259, 44914382, 44905000, 44740135)],
    *[("lookup_variants", {"mode": "rsid", "rsid": r}) for r in ("rs429358", "rs7412", "rs4420638", "rs445925")],
    *[("query_sql", {"action": "query", "sql": q}) for q in (
        "SELECT rsid, chrom, pos, ref, alt, genotype FROM variants ORDER BY pos",
        "SELECT COUNT(*) AS n FROM variants",
        "SELECT chrom, pos FROM user_locus_depth ORDER BY pos",
        "SELECT chrom, start_pos, end_pos, call_status FROM user_callable_blocks ORDER BY chrom, start_pos",
        "SELECT rsid, summary FROM user_allele_matches ORDER BY rsid",
        "SELECT symbol, rsid FROM user_gene_variants ORDER BY symbol, rsid",
        "SELECT symbol, variant_count FROM user_gene_variant_counts ORDER BY symbol",
        "SELECT pgs_id, percentile FROM prs_scores ORDER BY pgs_id",
        "SELECT condition, status FROM absolute_risk ORDER BY condition",
        "SELECT title FROM dna_insights ORDER BY id",
        "SELECT id, counts, call_counts, concordance FROM genome_sources ORDER BY id",
        "SELECT error_message, progress_current, progress_total FROM upload_jobs",
        "SELECT g.symbol, COUNT(*) AS n FROM user_gene_variants g JOIN variants v ON v.id = g.variant_id "
        "GROUP BY g.symbol ORDER BY g.symbol",
    )],
]


class _PgShim(T._KeepOpen):
    """Enough of the Postgres connection wrapper over SQLite for the genome
    routes: `%s` placeholders, `= ANY(%s)` over a list, `::int` casts."""

    def execute(self, query, params=None):
        params = list(params or ())
        if "%s" not in query:
            return self._conn.execute(re.sub(r"::\w+", "", query), params)
        out_params = []
        q = query
        # Expand `x = ANY(%s)` with a list param into `x IN (?, ...)`.
        parts = q.split("%s")
        rebuilt = parts[0]
        for i, part in enumerate(parts[1:]):
            p = params[i] if i < len(params) else None
            if isinstance(p, (list, tuple)) and rebuilt.rstrip().endswith("ANY("):
                rebuilt = re.sub(r"=\s*ANY\($", "", rebuilt.rstrip()) + " IN (" + ", ".join("?" * len(p))
                out_params.extend(p)
            else:
                rebuilt += "?"
                out_params.append(p)
            rebuilt += part
        q = re.sub(r"::\w+", "", rebuilt)
        return self._conn.execute(q, out_params)


def _jobs(conn):
    """GET /api/upload/jobs, over the fixture."""
    from contextlib import contextmanager
    from backend.routers import upload as UP

    @contextmanager
    def ctx():
        yield _PgShim(conn)

    class U:
        user_id = 1
    old = UP.get_db_context
    UP.get_db_context = ctx
    try:
        return [j.model_dump() if hasattr(j, "model_dump") else j for j in UP.list_jobs(user=U())]
    finally:
        UP.get_db_context = old


def _routes(conn) -> dict:
    """The genome routes that serve counts (review: counts)."""
    from contextlib import contextmanager
    from backend.routers import genome as G

    @contextmanager
    def ctx():
        yield _PgShim(conn)

    class U:
        user_id = 1
        email = T.ALICE

    old = G.get_db_context
    G.get_db_context = ctx
    try:
        out = {}
        for name, fn in (("density 1Mb", lambda: G.get_density(bin=1_000_000, user=U())),
                         ("density 5Mb", lambda: G.get_density(bin=5_000_000, user=U())),
                         ("qc", lambda: G.get_qc(user=U())),
                         ("source", lambda: G.get_genome_source(user=U())),
                         ("upload jobs", lambda: _jobs(conn))):
            try:
                out[f"route {name}"] = _norm(json.dumps(fn(), sort_keys=True, default=str))
            except Exception as e:  # noqa: BLE001
                ERRORS.add(f"route {name}: {type(e).__name__}: {e}")
                out[f"route {name}"] = "error"
        return out
    finally:
        G.get_db_context = old


class _Reader(T._KeepOpen):
    """run_sql_query's SQLite path wants an authorizer hook."""

    def set_authorizer(self, fn):
        self._conn.set_authorizer(fn)


def _walk(conn, value) -> dict:
    D.DATABASE_URL = "sqlite:///:memory:"
    D.get_db = lambda: _Reader(conn)  # noqa: E731
    conn.execute("DELETE FROM user_preferences WHERE user_id = 1")
    if value:
        conn.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (1, ?, ?)", (KEY, json.dumps(value)))
    conn.commit()
    out = {}
    for name, args in CALLS:
        resp = T._call(name, args, T.ALICE)
        if "result" not in resp:
            # Under "show" some site reads use Postgres-only SQL this SQLite
            # fixture can't run; only the hidden answers are compared.
            if value != "show":
                ERRORS.add(f"{name} {args} ({value}): {json.dumps(resp.get('error'))[:200]}")
            out[f"{name} {json.dumps(args)}"] = "error"
            continue
        out[f"{name} {json.dumps(args)}"] = _norm(resp["result"]["content"][0]["text"])
    if value != "show":
        out.update(_routes(conn))
    else:
        try:
            out.update(_routes(conn))
        except Exception:  # noqa: BLE001
            pass
    # Gene counts the routes serve (wiki suggest/resolve) for a hiding person.
    out["visible_gene_counts"] = json.dumps(DISC.visible_gene_counts(T._KeepOpen(conn), 1,
                                                                     ["TOMM40", "APOC1", "NECTIN2", "BCL3", "GENE7"]),
                                            sort_keys=True)
    # The variant detail page, by rsID, for each listed site asked about.
    from fastapi import HTTPException
    from backend.routers import variants as V
    nulls = ("s.gene", "categories", "allele_freq", "genotype_quality", "filter", "qual", "magnitude_source",
             "site_magnitude", "clinical_significance", "clinvar_phenotype", "gene_symbol", "review_status",
             "review_stars", "last_evaluated", "clinvar_gene", "clinvar_origin", "clinvar_id")
    old = V._DETAIL_SELECT, V._pharmgkb_for, V._gwas_for
    V._DETAIL_SELECT = ("SELECT v.*, s.magnitude, s.repute, s.summary, "
                        + ", ".join(f"NULL AS {c.split('.')[-1]}" for c in nulls)
                        + " FROM variants v LEFT JOIN snpedia_annotations s ON s.rsid = v.rsid")
    V._pharmgkb_for = lambda *a: ([], [])
    V._gwas_for = lambda *a: []
    try:
        for rsid in ("rs429358", "rs7412", "rs769449", "rs62117160", "rs9001"):
            try:
                d = V._variant_detail(T._KeepOpen(conn), 1, " WHERE v.user_id = ? AND v.rsid = ? ORDER BY v.id LIMIT 1",
                                      [1, rsid], rsid)
                out[f"detail {rsid}"] = _norm(d.model_dump_json() if hasattr(d, "model_dump_json") else d.json())
            except HTTPException as e:
                out[f"detail {rsid}"] = f"HTTP {e.status_code}"
    finally:
        V._DETAIL_SELECT, V._pharmgkb_for, V._gwas_for = old
    # The insight-generation context: the filter _gather_signal applies,
    # over the items each twin's rows would give it.
    items = []
    for r in conn.execute("SELECT v.rsid, v.chrom, v.pos, v.ref, s.summary FROM variants v "
                          "LEFT JOIN snpedia_annotations s ON s.rsid = v.rsid WHERE v.user_id = 1").fetchall():
        items.append({"source": "SNPedia", "rsid": r["rsid"], "chrom": r["chrom"], "pos": r["pos"], "ref": r["ref"],
                      "gene": GENE_OF.get(r["pos"]), "detail": r["summary"]})
    # Scores and risk through the loaders _gather_signal reads them with.
    from backend.services import absolute_risk, prs_stage
    for r in (prs_stage.load_scores(T._KeepOpen(conn), 1) or {}).get("scores") or []:
        if r.get("calibrated") and r.get("percentile") is not None:
            items.append({"source": "PRS", "pgs_id": r["pgs_id"], "trait": r["trait"], "percentile": r["percentile"],
                          "detail": f"{r['trait']} {r['percentile']}th"})
    for r in absolute_risk.load_risk(T._KeepOpen(conn), 1):
        items.append({"source": "AbsoluteRisk", "condition": r["condition"],
                      "detail": json.dumps({k: r.get(k) for k in ("model", "status", "risk_mid", "risk_with_prs",
                                                                   "prs_percentile", "family_leads")})})
    if DISC.apoe_hidden(T._KeepOpen(conn), 1):
        items = [it for it in items if not (DISC.row_is_apoe(it) or DISC.mentions_apoe(
            it.get("detail"), it.get("summary"), it.get("entry"), it.get("prior")))]
    out["insight context"] = json.dumps(sorted(items, key=lambda i: json.dumps(i, sort_keys=True, default=str)),
                                        sort_keys=True, default=str)
    return out


_fails: list[str] = []
ERRORS: set = set()


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  ok   {name}")
    else:
        _fails.append(name)
        print(f"  FAIL {name}" + (f": {str(detail)[:900]}" if detail is not None else ""))


def _pair(label: str, carrier: list):
    print(f"{label} vs ε3/ε3")
    for value in ("ask", "hide", None):
        a = _walk(_genome(carrier), value)
        b = _walk(_genome([]), value)
        diff = [k for k in a if a[k] != b[k]]
        check(f"preference {value!r}: every path answers the same for {label} and ε3/ε3", not diff,
              [(k, a[k][:300], b[k][:300]) for k in diff[:3]])
    a = _walk(_genome(carrier), "show")
    b = _walk(_genome([]), "show")
    differ = [k for k in a if a[k] != b[k]]
    check(f"shown: the twins differ (the test can tell them apart): {len(differ)} paths", len(differ) >= 10, differ)
    must = {"route density 1Mb", "route qc", "route source",
            'get_genetic_risk {"kind": "prs", "panel": "all"}',
            'get_genetic_risk {"kind": "absolute_risk"}',
            'get_genetic_risk {"kind": "prior_phenotype"}'}
    check("shown: the score, risk, prior and count paths are among them", must <= set(differ), sorted(must - set(differ)))
    # And the shared rows are really there for a hiding person.
    shown_hidden = _walk(_genome(carrier), "ask")
    rows = shown_hidden['query_sql {"action": "query", "sql": "SELECT rsid, chrom, pos, ref, alt, genotype FROM variants ORDER BY pos"}']
    check("while hidden, the region rows that predict nothing still read",
          all(r in rows for r in ("rs9001", "rs9002", "rs9003")), rows[:400])


def test_e4_twins():
    assert not any(DISC.position_hidden(c, p, ref) for _, _, c, p, ref, _ in SHARED), "a shared row is listed"
    assert all(DISC.is_apoe_site(c, p, r, ref) for _, r, c, p, ref, _ in E4_ROWS + E2_ROWS), "a twin row is not listed"
    _pair("ε4/ε4", E4_ROWS)


def test_e2_twins():
    _pair("ε2/ε2", E2_ROWS)


def _chip_source(genotypes: dict) -> dict:
    """Parse the 23andMe v3 fixture with some APOE-site genotypes replaced;
    the genome_sources record it would store (counts and coverage)."""
    import tempfile
    from pathlib import Path
    sys.path.insert(0, os.path.join(ROOT, "fixtures", "imports", "genome_array"))
    import genome_support as GS
    from backend.services.imports import contract as C
    import importlib
    GA = importlib.import_module("backend.services.imports.genome_array.parse")
    src = Path(ROOT, "fixtures", "imports", "genome_array", "23andme_v3", "input.txt")
    lines = []
    for line in src.read_text().splitlines():
        f = line.split("\t")
        if len(f) == 4 and f[0] in genotypes:
            f[3] = genotypes[f[0]]
            line = "\t".join(f)
        lines.append(line)
    path = Path(tempfile.mkdtemp(), "genome_v3.txt")
    path.write_text("\n".join(lines) + "\n")
    import datetime as _dt
    ctx = C.ImportContext(user_id=1, filename="genome_v3.txt", now=_dt.datetime(2026, 10, 11), tz="UTC",
                          providers=GS.providers(), options={})
    result = GA.parse(path, ctx)
    rec = next(r.values for r in result.records if r.table == "genome_sources")
    return {"counts": rec["counts"], "coverage": rec["coverage"]}


def test_chip_twins():
    """Security review: on a chip, classification decides counts — a hom-alt
    of the reference's complement is a no-call (strand_mismatch), a call
    otherwise. Two files that differ only at APOE sites store the same
    counts and coverage."""
    print("chip twins")
    hom_ref = _chip_source({"rs429358": "TT", "rs7412": "CC"})
    for name, gts in (("ε4/ε4 at rs429358", {"rs429358": "CC", "rs7412": "CC"}),
                      ("a strand-mismatch no-call at rs429358", {"rs429358": "AA", "rs7412": "CC"}),
                      ("a strand-mismatch no-call at rs7412", {"rs429358": "TT", "rs7412": "GG"}),
                      ("a non-reference het at rs7412", {"rs429358": "TT", "rs7412": "AG"}),
                      ("a no-call at rs429358", {"rs429358": "--", "rs7412": "CC"})):
        got = _chip_source(gts)
        check(f"chip: {name} stores the same counts and coverage as hom-ref", got == hom_ref,
              (got, hom_ref))


def test_every_path_ran():
    check("no tool errored while hidden (an error answers the same for both twins and proves nothing)",
          not ERRORS, sorted(ERRORS))


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                _fails.append(f"{name}: {type(e).__name__}: {e}")
    print(f"\n{'all passed' if not _fails else f'{len(_fails)} failed: ' + ', '.join(_fails[:10])}")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(_run())
