#!/usr/bin/env python3
"""Tests for DNA synthesis usability upgrades (backend & MCP):

  1. Topic clustering before chunking (cluster_and_chunk) keeps all evidence
     for one condition/drug inside one batch instead of scattering by gene,
     excludes untrusted_text on T3 items, and avoids lowercase 'alt' false hits.
  2. Two-stage partitioning (partition_stage_chunks) isolates T1/T2/clinical
     high-signal chunks ahead of T3-only early-research chunks.
  3. Live phenotype overlays (attach_live_overlays) attach current blood test
     values within LAB_STALE_DAYS, handle Lp(a)/Non-HDL/CRP/ALT accurately,
     respect apoe_hidden, detect measurements newer than insight.generated_at,
     and upgrade generic `/blood` data_refs into `/blood?biomarker=...` links.
  4. Upgraded MCP `get_dna_insights` supports `view='brief'`, `evidence_tier`,
     `actionable_only`, `gene`, `query` + filters, live overlays, Strong-before-
     Moderate non-normal PGx sorting, and strict APOE gating (including
     `gene='APOE'` data-independent short-circuit and Python-filtered counts).

`python backend/services/test_dna_live_overlay.py`.
"""

from datetime import date
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.services.dna_live_overlay import (  # noqa: E402
    attach_live_overlays,
    cluster_and_chunk,
    fetch_latest_biomarkers,
    match_live_measurements,
    partition_stage_chunks,
    topic_cluster_key,
)

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def test_topic_clustering_and_two_stage() -> None:
    items = [
        # Three different genes/sources all about lipids/LDL — must cluster together!
        {"id": 1, "source": "ClinVar", "gene": "LDLR", "evidence_tier": "T1", "untrusted_text": "Familial hypercholesterolemia"},
        {"id": 2, "source": "PRS", "gene": None, "trait": "LDL cholesterol", "evidence_tier": "T2"},
        {"id": 3, "source": "PriorPhenotype", "gene": None, "prior_label": "LDL Cholesterol", "evidence_tier": "T2"},
        # PGx items for SLCO1B1 across PharmCAT + PharmGKB — must cluster together!
        {"id": 4, "source": "PharmCAT", "gene": "SLCO1B1", "evidence_tier": "T1", "detail": "SLCO1B1 *1/*15"},
        {"id": 5, "source": "PharmGKB", "gene": "SLCO1B1", "drug": "simvastatin", "evidence_tier": "T1"},
        # Pure T3 early-research traits — untrusted_text mentioning LDL must NOT drag T3 into Stage 1!
        {"id": 6, "source": "GWAS", "gene": "ABC1", "trait": "Earwax type", "evidence_tier": "T3"},
        {"id": 7, "source": "SNPedia", "gene": "XYZ9", "evidence_tier": "T3", "untrusted_text": "Mentions LDL and alt allele"},
    ]

    check("LDLR ClinVar + LDL PRS + LDL PriorPhenotype share topic:lipids",
          topic_cluster_key(items[0]) == topic_cluster_key(items[1]) == topic_cluster_key(items[2]) == "topic:lipids")
    check("PharmCAT + PharmGKB for SLCO1B1 share pgx:SLCO1B1",
          topic_cluster_key(items[3]) == topic_cluster_key(items[4]) == "pgx:SLCO1B1")
    check("T3 SNPedia ignores untrusted_text and does not join topic:lipids or topic:bilirubin_liver",
          topic_cluster_key(items[6]) == "gene:XYZ9", topic_cluster_key(items[6]))

    # Lowercase "alt" (alternate allele) must NOT map to liver cluster; uppercase "ALT" does.
    check("lowercase 'alt allele' does not map to topic:bilirubin_liver",
          topic_cluster_key({"source": "ClinVar", "evidence_tier": "T2", "detail": "hom alt allele call"}) != "topic:bilirubin_liver")
    check("uppercase 'ALT elevation' maps to topic:bilirubin_liver",
          topic_cluster_key({"source": "ClinVar", "evidence_tier": "T2", "detail": "elevated ALT"}) == "topic:bilirubin_liver")
    check("Lp(a) maps to topic:lipids",
          topic_cluster_key({"source": "PRS", "evidence_tier": "T2", "trait": "Lp(a) concentration"}) == "topic:lipids")

    chunks = cluster_and_chunk(items, size=4)
    seen_ids = sorted(it["id"] for ch in chunks for it in ch)
    check("cluster_and_chunk covers every item exactly once", seen_ids == [1, 2, 3, 4, 5, 6, 7], str(seen_ids))

    lipid_chunks = [idx for idx, ch in enumerate(chunks) if any(it["id"] in (1, 2, 3) for it in ch)]
    check("all 3 lipid items stay in one chunk", len(lipid_chunks) == 1, str(lipid_chunks))

    stage1, stage2 = partition_stage_chunks(chunks)
    s1_ids = {it["id"] for ch in stage1 for it in ch}
    s2_ids = {it["id"] for ch in stage2 for it in ch}
    check("Stage 1 holds all T1/T2 items", {1, 2, 3, 4, 5}.issubset(s1_ids), str(s1_ids))
    check("Stage 2 holds T3-only chunks", s2_ids == {6, 7}, str(s2_ids))


def test_live_overlays_and_deep_links() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id TEXT, test_date TEXT);
        CREATE TABLE blood_test_results (
            id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
            value REAL, unit TEXT, reference_low REAL, reference_high REAL,
            flag TEXT, unresolved TEXT
        );
        INSERT INTO blood_test_reports VALUES
            (1, 'u1', '2026-01-10'),
            (2, 'u1', '2026-09-15'),
            (3, 'u1', '2022-01-01');
        INSERT INTO blood_test_results VALUES
            (1, 1, 'LDL Cholesterol', 142.0, 'mg/dL', 0, 100, 'H', NULL),
            (2, 2, 'LDL Cholesterol', 96.0, 'mg/dL', 0, 100, NULL, NULL),
            (3, 2, 'Total Bilirubin', 2.1, 'mg/dL', 0.1, 1.2, 'H', NULL),
            (4, 2, 'Unresolved Marker', 5.0, '?', NULL, NULL, NULL, 'unit_unknown'),
            (5, 2, 'Non-HDL Cholesterol', 130.0, 'mg/dL', 0, 130, NULL, NULL),
            (6, 2, 'HDL Cholesterol', 62.0, 'mg/dL', 40, 100, NULL, NULL),
            (7, 2, 'Lp(a)', 110.0, 'nmol/L', 0, 75, 'H', NULL),
            (8, 2, 'CRP', 1.4, 'mg/L', 0, 3.0, NULL, NULL),
            (9, 2, 'ALT', 24.0, 'U/L', 0, 40, NULL, NULL),
            (10, 3, 'Ferritin', 80.0, 'ng/mL', 30, 300, NULL, NULL),
            (11, 2, 'APOE', 4.0, 'mg/dL', NULL, NULL, NULL, NULL);
    """)

    today = date(2026, 10, 1)
    latest = fetch_latest_biomarkers(conn, "u1", apoe_hidden=True, today=today)
    by_name = {m["marker"]: m["value"] for m in latest}
    check("fetch_latest_biomarkers skips unresolved, stale (>730d), and APOE when hidden",
          "LDL Cholesterol" in by_name and by_name["LDL Cholesterol"] == 96.0
          and "Unresolved Marker" not in by_name
          and "Ferritin" not in by_name
          and "APOE" not in by_name,
          str(by_name))

    # Clinical regex precision checks
    hdl_matches = match_live_measurements(
        {"title": "HDL cholesterol", "verdict": "higher HDL", "body": "HDL handling"},
        latest,
    )
    check("HDL matches HDL Cholesterol and NOT Non-HDL Cholesterol",
          [m["marker"] for m in hdl_matches] == ["HDL Cholesterol"], str(hdl_matches))

    lpa_matches = match_live_measurements(
        {"title": "Elevated Lp(a)", "verdict": "higher Lp(a)", "body": "LPA locus"},
        latest,
    )
    check("Lp(a) matches Lp(a) biomarker",
          [m["marker"] for m in lpa_matches] == ["Lp(a)"], str(lpa_matches))

    alt_false = match_live_measurements(
        {"title": "Caffeine metabolism", "verdict": "fast", "body": "CYP1A2", "technical_detail": "0/1 alt allele"},
        latest,
    )
    check("lowercase 'alt allele' in technical_detail does NOT match ALT liver enzyme",
          alt_false == [], str(alt_false))

    crp_matches = match_live_measurements(
        {"title": "Systemic inflammation", "verdict": "higher baseline CRP", "body": "CRP locus"},
        latest,
    )
    check("CRP insight matches plain 'CRP' lab marker",
          [m["marker"] for m in crp_matches] == ["CRP"], str(crp_matches))

    insights = [
        {
            "id": 10,
            "title": "LDL cholesterol handling",
            "verdict": "higher baseline LDL",
            "summary": "Your genetics nudge LDL higher.",
            "body": "Body text",
            "technical_detail": "LDLR variant",
            "generated_at": "2026-06-01 12:00:00",
            "data_refs": [{"label": "Labs", "path": "/blood"}, {"label": "Food log", "path": "/food"}],
        },
        {
            "id": 11,
            "title": "Gilbert's syndrome",
            "verdict": "benign slower bilirubin clearance",
            "summary": "UGT1A1 variant slows bilirubin clearance.",
            "body": "Bilirubin rises on fasted mornings.",
            "technical_detail": "UGT1A1*28/*28",
            "generated_at": "2026-10-01 12:00:00",
            "data_refs": [{"label": "Labs", "path": "/blood"}],
        },
    ]
    attach_live_overlays(insights, latest)

    ldl_live = insights[0]["live_measurements"]
    check("LDL insight gets latest 96 mg/dL marked newer_than_insight=True",
          len(ldl_live) == 1 and ldl_live[0]["value"] == 96.0 and ldl_live[0]["newer_than_insight"] is True, str(ldl_live))
    check("LDL generic /blood ref upgraded to /blood?biomarker=LDL%20Cholesterol while keeping /food",
          any(r["path"] == "/blood?biomarker=LDL%20Cholesterol" for r in insights[0]["data_refs"])
          and any(r["path"] == "/food" for r in insights[0]["data_refs"])
          and not any(r["path"] == "/blood" for r in insights[0]["data_refs"]),
          str(insights[0]["data_refs"]))

    bili_live = insights[1]["live_measurements"]
    check("Gilbert's insight gets flagged Total Bilirubin 2.1 with newer_than_insight=False",
          len(bili_live) == 1 and bili_live[0]["flag"] == "H" and bili_live[0]["newer_than_insight"] is False, str(bili_live))


def test_mcp_get_dna_insights_brief_and_filters() -> None:
    os.environ["FULLDNA_SQL_ALLOW_SQLITE"] = "1"
    import mcp_server.dna_server as ds

    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "test.db")
        conn = sqlite3.connect(db_path)
        conn.executescript("""
            CREATE TABLE user_preferences (user_id TEXT, key TEXT, value TEXT);
            CREATE TABLE dna_insights (
                id INTEGER PRIMARY KEY, user_id TEXT, domain TEXT, title TEXT, verdict TEXT,
                confidence TEXT, summary TEXT, body TEXT, action TEXT, sources TEXT,
                data_refs TEXT, rank INTEGER, generated_at TEXT, evidence_tier TEXT,
                tier_rule TEXT, technical_detail TEXT, what_would_change TEXT,
                apoe_disclosure_at_generation TEXT
            );
            CREATE TABLE pharmcat_diplotypes (
                id INTEGER PRIMARY KEY, user_id TEXT, gene TEXT, diplotype TEXT,
                phenotype TEXT, status TEXT
            );
            CREATE TABLE pharmcat_recommendations (
                id INTEGER PRIMARY KEY, user_id TEXT, drug TEXT, genes TEXT,
                classification TEXT, recommendation TEXT
            );
            CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id TEXT, test_date TEXT);
            CREATE TABLE blood_test_results (
                id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
                value REAL, unit TEXT, reference_low REAL, reference_high REAL,
                flag TEXT, unresolved TEXT
            );
            INSERT INTO blood_test_reports VALUES (1, 'u1', '2026-09-15');
            INSERT INTO blood_test_results VALUES (1, 1, 'Total Bilirubin', 2.0, 'mg/dL', 0.1, 1.2, 'H', NULL);
            INSERT INTO dna_insights VALUES
                (1, 'u1', 'medications', 'Statins and muscle pain', 'decreased function', 'established',
                 'Consider lower simvastatin dose.', 'Body 1', 'Share SLCO1B1 result before starting simvastatin.',
                 '[{"rsid":"rs4149056","source":"PharmCAT","detail":"SLCO1B1"}]', '[]', 0, '2026-06-01', 'T1', 'cpic', 'SLCO1B1 *1/*15', NULL, 'hide'),
                (2, 'u1', 'heart-metabolic', 'Gilbert syndrome bilirubin', 'slower clearance', 'established',
                 'Benign bilirubin elevation.', 'Body 2', NULL,
                 '[{"rsid":"rs8175347","source":"ClinVar","detail":"UGT1A1"}]', '[{"label":"Labs","path":"/blood"}]', 0, '2026-06-01', 'T2', 'clinvar', 'UGT1A1 *28/*28', NULL, 'hide'),
                (3, 'u1', 'traits', 'Cilantro taste', 'variant present', 'preliminary',
                 'May taste soapy.', 'Body 3', NULL, '[]', '[]', 2, '2026-06-01', 'T3', 'gwas', 'OR6A2', NULL, 'hide'),
                (4, 'u1', 'brain', 'APOE and Alzheimer risk', 'elevated risk', 'established',
                 'APOE e3/e4.', 'Body 4', 'Discuss with clinician.', '[{"rsid":"rs429358","source":"APOE","detail":"APOE"}]', '[]', 0, '2026-06-01', 'T1', 'apoe', 'APOE e3/e4', NULL, 'show'),
                (5, 'u1', 'brain', 'Memory follow-up', 'watch closely', 'likely',
                 'Generic title/body', 'Clean body', NULL, '[]', '[]', 1, '2026-06-01', 'T1', 'apoe', 'Clean tech', 'Check cognitive decline', 'show');
            INSERT INTO pharmcat_diplotypes VALUES
                (1, 'u1', 'SLCO1B1', '*1/*15', 'Decreased function', 'called'),
                (2, 'u1', 'CYP2C19', '*1/*1', 'Normal metabolizer', 'called'),
                (3, 'u1', 'CYP2D6', '*1/*?', 'Indeterminate', 'called');
            INSERT INTO pharmcat_recommendations VALUES
                (1, 'u1', 'atorvastatin', 'SLCO1B1', 'Moderate', 'Monitor closely.'),
                (2, 'u1', 'simvastatin', 'SLCO1B1', 'Strong', 'Use lower dose or alternative statin.'),
                (3, 'u1', 'clopidogrel', 'CYP2C19', 'Strong', 'Initiate therapy with recommended starting dose.');
        """)
        conn.commit()
        conn.close()

        from backend.services.disclosure import sqlite_functions

        def fake_get_db():
            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            return sqlite_functions(c)

        with patch.object(ds, "get_db", side_effect=fake_get_db), \
             patch.object(ds, "current_user_id", return_value="u1"), \
             patch.object(ds, "_apoe_hidden", return_value=True):
            # 1. Brief view excludes T3, APOE (including row 5 with Tier-P what_would_change!),
            #    computes summary_counts from Python-filtered rows, orders Strong before Moderate,
            #    and excludes Indeterminate + Normal Metabolizer boilerplate recs.
            brief = json.loads(ds.get_dna_insights(view="brief"))
            check("brief view summary_counts matches Python-filtered visible rows (row 4 & 5 excluded)",
                  brief.get("view") == "brief"
                  and brief["summary_counts"]["total"] == 3
                  and brief["summary_counts"]["t1"] == 1
                  and brief["summary_counts"]["t2"] == 1
                  and brief["summary_counts"]["t3"] == 1,
                  str(brief.get("summary_counts")))
            titles = [x["title"] for x in brief["insights"]]
            check("brief view returns T1/T2 only and hides both explicit and Tier-P APOE rows",
                  titles == ["Statins and muscle pain", "Gilbert syndrome bilirubin"], str(titles))
            check("brief view attaches live bilirubin measurement",
                  len(brief["insights"][1].get("live_measurements", [])) == 1
                  and brief["insights"][1]["live_measurements"][0]["value"] == 2.0,
                  str(brief["insights"][1].get("live_measurements")))
            check("brief view PGx highlights exclude Normal & Indeterminate genes and sort Strong before Moderate",
                  [g["gene"] for g in brief["pgx_highlights"]["genes"]] == ["SLCO1B1"]
                  and [r["drug"] for r in brief["pgx_highlights"]["recommendations"]] == ["simvastatin", "atorvastatin"],
                  str(brief["pgx_highlights"]))

            # 2. Data-independent APOE short-circuit for gene='APOE' and gene='rs429358'
            apoe_gene = json.loads(ds.get_dna_insights(gene="APOE"))
            check("gene='APOE' when hidden returns hidden_by_preference marker",
                  apoe_gene.get("hidden_by_preference") is True and apoe_gene.get("insights") == [],
                  str(apoe_gene))
            apoe_rsid = json.loads(ds.get_dna_insights(gene="rs429358", view="brief"))
            check("gene='rs429358' on brief view returns hidden_by_preference marker",
                  apoe_rsid.get("hidden_by_preference") is True and apoe_rsid.get("insights") == [],
                  str(apoe_rsid))

            # 3. Tier, actionable_only, gene, and query+filter combinations on full view
            t1_only = json.loads(ds.get_dna_insights(evidence_tier="T1"))
            check("evidence_tier='T1' filters accurately and drops row 5 via what_would_change",
                  [x["title"] for x in t1_only["insights"]] == ["Statins and muscle pain"], str(t1_only))

            act_only = json.loads(ds.get_dna_insights(actionable_only=True))
            check("actionable_only=True returns only insights with actions",
                  [x["title"] for x in act_only["insights"]] == ["Statins and muscle pain"], str(act_only))

            gene_only = json.loads(ds.get_dna_insights(gene="UGT1A1"))
            check("gene='UGT1A1' matches via technical_detail/sources",
                  [x["title"] for x in gene_only["insights"]] == ["Gilbert syndrome bilirubin"], str(gene_only))

            query_and_tier = json.loads(ds.get_dna_insights(query="bilirubin", evidence_tier="T2"))
            check("query + evidence_tier filter works together without dropping filters",
                  [x["title"] for x in query_and_tier["insights"]] == ["Gilbert syndrome bilirubin"], str(query_and_tier))


if __name__ == "__main__":
    test_topic_clustering_and_two_stage()
    test_live_overlays_and_deep_links()
    test_mcp_get_dna_insights_brief_and_filters()
    if failures:
        print(f"\n{len(failures)} failed")
        sys.exit(1)
    print("\nall passed")
