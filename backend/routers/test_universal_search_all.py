#!/usr/bin/env python3
"""Comprehensive end-to-end tests for universal search (/api/search/universal).

Exercises all 25 data sources against a real in-memory SQLite database:
  * Stale-table fixes (supplement_definitions/supplement_periods, manual_workouts/manual_sets/oura_workouts)
  * All new domains (narrative/life_insights/genome_labs_briefs, cached correlations,
    PGx, PRS, haplogroups + ClinGen, medical_documents, family_medical_history,
    health_actions, media_recommendations, food_log/foods, mood_state_of_mind + questionnaires,
    gratitude_entries, glp1_regimens/glp1_doses, books, expanded biometrics)
  * Strict user isolation (zero cross-user leakage across every table)
  * Strict APOE disclosure (HUD-66 / HUD-109 / HUD-395) across every genomic/insight/brief/action/correlation path
  * Strict feature-flag & preference gating (habits_off, gratitude.enabled, glp1.enabled, mike_only)
  * Non-blocking correlations cache (never triggers cold compute_correlations)
  * Relevance ranking (exact title > secondary > body) & biomarker/food deduplication
  * URL validity against frontend/src/AppRoutes.tsx (zero legacy redirect URLs)
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import sqlite3
import sys

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from backend.auth.dependencies import User  # noqa: E402
from backend.routers import search as S  # noqa: E402
from backend.services import correlations as CORR  # noqa: E402
from backend.services import disclosure as DISC  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


@contextlib.contextmanager
def patched(obj, attr: str, val):
    old = getattr(obj, attr)
    setattr(obj, attr, val)
    try:
        yield
    finally:
        setattr(obj, attr, old)


def make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE user_preferences (user_id INTEGER, key TEXT, value TEXT);
        CREATE TABLE user_addresses (id INTEGER PRIMARY KEY, user_id INTEGER, address TEXT, postcode TEXT, timezone TEXT, is_primary INTEGER);

        CREATE TABLE variants (id INTEGER PRIMARY KEY, user_id INTEGER, chrom TEXT, pos INTEGER, rsid TEXT, ref TEXT, alt TEXT, genotype TEXT, zygosity TEXT, depth INTEGER, qual REAL);
        CREATE TABLE snpedia_annotations (rsid TEXT, gene TEXT, magnitude REAL, repute TEXT, summary TEXT);
        CREATE TABLE user_clinvar_variants (user_id INTEGER, variant_id INTEGER, chrom TEXT, pos INTEGER, gene_symbol TEXT, rsid TEXT, clinical_significance TEXT);
        CREATE TABLE clinvar_annotations (rsid TEXT, chrom TEXT, pos INTEGER, ref TEXT);

        CREATE TABLE dna_insights (id INTEGER PRIMARY KEY, user_id INTEGER, domain TEXT, title TEXT, verdict TEXT, confidence TEXT, body TEXT, action TEXT, sources TEXT, rank INTEGER, apoe_disclosure_at_generation TEXT);
        CREATE TABLE life_insights (id INTEGER PRIMARY KEY, user_id INTEGER, domain TEXT, title TEXT, verdict TEXT, confidence TEXT, body TEXT, action TEXT, evidence TEXT, rank INTEGER, apoe_disclosure_at_generation TEXT);
        CREATE TABLE life_narrative (user_id INTEGER PRIMARY KEY, content TEXT, generated_at TEXT);
        CREATE TABLE genome_labs_briefs (id INTEGER PRIMARY KEY, user_id INTEGER, apoe_included INTEGER, engine TEXT, title TEXT, summary_md TEXT, status TEXT, generated_at TEXT);
        CREATE TABLE fitness_briefs (id INTEGER PRIMARY KEY, user_id INTEGER, engine TEXT, title TEXT, summary_md TEXT, status TEXT, generated_at TEXT);

        CREATE TABLE pharmcat_recommendations (id INTEGER PRIMARY KEY, user_id INTEGER, drug TEXT, source TEXT, genes TEXT, classification TEXT, recommendation TEXT, implications TEXT);
        CREATE TABLE pharmcat_diplotypes (id INTEGER PRIMARY KEY, user_id INTEGER, gene TEXT, diplotype TEXT, phenotype TEXT, activity_score TEXT);
        CREATE TABLE pharmgkb_annotations (rsid TEXT, gene TEXT, drug TEXT, phenotype_category TEXT, significance TEXT, phenotype TEXT, evidence_level TEXT, summary TEXT);

        CREATE TABLE prs_scores (user_id INTEGER, pgs_id TEXT, trait TEXT, category TEXT, panel TEXT, source TEXT, percentile REAL, z REAL, calibrated INTEGER, evidence_tier TEXT, apoe_excluded INTEGER, reference_population TEXT, superseded_by TEXT, retired_at TEXT);
        CREATE TABLE user_haplogroups (id INTEGER PRIMARY KEY, user_id INTEGER, lineage TEXT, haplogroup TEXT, quality TEXT, method TEXT, long_form TEXT);
        CREATE TABLE clingen_gene_validity (id INTEGER PRIMARY KEY, gene_symbol TEXT, disease TEXT, classification TEXT, moi TEXT, gcep TEXT);
        CREATE TABLE user_gene_variants (user_id INTEGER, variant_id INTEGER, symbol TEXT);

        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, test_date TEXT, lab_name TEXT, filename TEXT);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT, biomarker_category TEXT, value REAL, value_text TEXT, unit TEXT, flag TEXT);
        CREATE TABLE medical_documents (id INTEGER PRIMARY KEY, user_id INTEGER, doc_date TEXT, title TEXT, category TEXT, source TEXT, body TEXT);
        CREATE TABLE imaging_studies (id INTEGER PRIMARY KEY, user_id INTEGER, study_type TEXT, study_date TEXT, body_part TEXT, description TEXT, report_findings TEXT);

        CREATE TABLE supplement_definitions (id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, kind TEXT, category TEXT, notes TEXT, active_ingredients TEXT, target_biomarkers TEXT, position INTEGER DEFAULT 0, archived_at TEXT);
        CREATE TABLE supplement_periods (id INTEGER PRIMARY KEY, definition_id INTEGER, brand TEXT, morning_dose TEXT, evening_dose TEXT, form TEXT, start_date TEXT, end_date TEXT, end_reason TEXT, notes TEXT);

        CREATE TABLE health_actions (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, detail TEXT, source TEXT, insight_title TEXT, domain TEXT, priority TEXT, status TEXT, apoe_disclosure_at_generation TEXT);
        CREATE TABLE personal_medical_history (id INTEGER PRIMARY KEY, user_id INTEGER, condition TEXT, diagnosed_year INTEGER, status TEXT, notes TEXT);
        CREATE TABLE family_medical_history (id INTEGER PRIMARY KEY, user_id INTEGER, relation TEXT, condition TEXT, age_of_onset INTEGER, notes TEXT);
        CREATE TABLE health_notes (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, content TEXT, note_type TEXT, date TEXT);

        CREATE TABLE wiki_pages (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, is_daily INTEGER, content TEXT, updated_at TEXT);
        CREATE TABLE wiki_aliases (id INTEGER PRIMARY KEY, user_id INTEGER, page_id INTEGER, alias TEXT);
        CREATE TABLE wiki_blocks (id INTEGER PRIMARY KEY, user_id INTEGER, page_id INTEGER, content TEXT);

        CREATE TABLE daily_diary (id INTEGER PRIMARY KEY, user_id INTEGER, entry_date TEXT, content TEXT);
        CREATE TABLE mood_state_of_mind (id INTEGER PRIMARY KEY, user_id INTEGER, recorded_at TEXT, kind TEXT, valence REAL, valence_classification TEXT, labels TEXT);
        CREATE TABLE mood_phq9_responses (id INTEGER PRIMARY KEY, user_id INTEGER, response_date TEXT, total_score INTEGER);
        CREATE TABLE mood_gad7_responses (id INTEGER PRIMARY KEY, user_id INTEGER, response_date TEXT, total_score INTEGER);
        CREATE TABLE mood_asrm_responses (id INTEGER PRIMARY KEY, user_id INTEGER, response_date TEXT, total_score INTEGER);
        CREATE TABLE mood_shaps_responses (id INTEGER PRIMARY KEY, user_id INTEGER, response_date TEXT, total_score INTEGER);

        CREATE TABLE habits (id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, description TEXT, icon TEXT, archived_at TEXT);

        CREATE TABLE manual_workouts (id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, start_time TEXT, plan_date TEXT, duration_seconds INTEGER, activity_type TEXT, notes TEXT, status TEXT);
        CREATE TABLE manual_sets (id INTEGER PRIMARY KEY, workout_id INTEGER, user_id INTEGER, exercise_name TEXT, weight_kg REAL, reps INTEGER);
        CREATE TABLE oura_workouts (id TEXT PRIMARY KEY, user_id INTEGER, day TEXT, activity TEXT, label TEXT, duration INTEGER, calories REAL, intensity TEXT);

        CREATE TABLE food_log (id INTEGER PRIMARY KEY, user_id INTEGER, log_date TEXT, meal TEXT, food_name TEXT, calories REAL, protein REAL, carbs REAL, fat REAL);
        CREATE TABLE foods (id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, brand TEXT, calories REAL, protein REAL);

        CREATE TABLE media_recommendations (id INTEGER PRIMARY KEY, user_id INTEGER, media_type TEXT, title TEXT, creator TEXT, year INTEGER, status TEXT, rating TEXT, why TEXT, where_to_watch TEXT, recommended_by TEXT, notes TEXT, updated_at TEXT);
        CREATE TABLE gratitude_entries (id INTEGER PRIMARY KEY, user_id INTEGER, entry_date TEXT, items TEXT);
        CREATE TABLE glp1_regimens (id INTEGER PRIMARY KEY, user_id INTEGER, drug_id TEXT, custom_name TEXT, route TEXT, dose_mg REAL, schedule TEXT, started_on TEXT, ended_on TEXT);
        CREATE TABLE glp1_doses (id INTEGER PRIMARY KEY, user_id INTEGER, regimen_id INTEGER, local_date TEXT, dose_mg REAL, status TEXT, site TEXT, note TEXT);
        CREATE TABLE books (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, author TEXT, acquired_date TEXT, source TEXT, status TEXT, rating INTEGER, notes TEXT);
    """)

    # Seed user 1 across every single domain
    conn.executescript("""
        INSERT INTO variants VALUES (10, 1, 'chr1', 11796321, 'rs1801133', 'G', 'A', '0/1', 'heterozygous', 35, 99.0);
        INSERT INTO variants VALUES (11, 1, 'chr19', 44908684, 'rs429358', 'T', 'C', '0/1', 'heterozygous', 40, 99.0);
        INSERT INTO variants VALUES (12, 1, 'chr10', 94781859, 'rs4244285', 'G', 'A', '0/1', 'heterozygous', 38, 99.0);
        INSERT INTO variants VALUES (13, 1, 'chr19', 44908822, 'rs999999999', 'C', 'T', '0/1', 'heterozygous', 40, 99.0);
        INSERT INTO snpedia_annotations VALUES ('rs1801133', 'MTHFR', 2.5, 'bad', 'Reduced folate metabolism');
        INSERT INTO snpedia_annotations VALUES ('rs429358', 'APOE', 3.2, 'bad', 'APOE e4 Alzheimer risk allele');
        INSERT INTO snpedia_annotations VALUES ('rs999999999', 'TOMM40', 2.0, 'bad', 'CrypticCoordMarker lipid signal');
        INSERT INTO user_clinvar_variants VALUES (1, 10, 'chr1', 11796321, 'MTHFR', 'rs1801133', 'drug response');
        INSERT INTO user_clinvar_variants VALUES (1, 13, 'chr19', 44908822, 'TOMM40', 'rs999999999', 'CrypticCoordMarker risk');

        INSERT INTO dna_insights VALUES (1, 1, 'cardiovascular', 'LDL cholesterol', 'Genetically elevated', 'established', 'Driven by PCSK9 and LDLR variants.', 'Track ApoB annually.', '[]', 1, 'hide');
        INSERT INTO dna_insights VALUES (2, 1, 'neurology', 'APOE e4 status', 'One copy carried', 'established', 'APOE e4 increases Alzheimer risk.', 'Monitor lipids.', '["rs429358"]', 2, 'show');
        INSERT INTO dna_insights VALUES (3, 1, 'neurology', 'Lipid neuroprotection', 'Prioritize vascular health', 'likely', 'Clean body text.', NULL, '["APOE e4"]', 3, 'show');

        INSERT INTO life_insights VALUES (20, 1, 'cardiovascular', 'ApoB and Creatine stack', 'Strong synergy', 'established', 'Creatine and cardio lowered ApoB.', 'Keep training.', '[]', 1, 'hide');
        INSERT INTO life_insights VALUES (21, 1, 'neurology', 'Alzheimer prevention', 'APOE e4 guided', 'likely', 'Discuss APOE status with clinician.', NULL, '[]', 2, 'show');
        INSERT INTO life_narrative VALUES (1, 'Your cardiovascular markers and creatine supplementation show steady progress.', '2026-10-01');
        INSERT INTO genome_labs_briefs VALUES (1, 1, 0, 'agy', 'Genome & Labs Brief', 'Safe brief highlighting MTHFR and ApoB without restricted loci.', 'ready', '2026-10-01');
        INSERT INTO genome_labs_briefs VALUES (2, 1, 1, 'agy', 'Genome & Labs Brief (Full)', 'Includes APOE e4 carrier status alongside ApoB.', 'ready', '2026-10-01');
        INSERT INTO fitness_briefs VALUES (1, 1, 'agy', 'Your Fitness Brief', 'Posterior-chain hinge volume and Zone 2 aerobic capacity trends.', 'ready', '2026-10-01');

        INSERT INTO pharmcat_recommendations VALUES (1, 1, 'clopidogrel', 'CPIC', 'CYP2C19', 'Strong', 'Consider alternative antiplatelet therapy.', 'Reduced activation');
        INSERT INTO pharmcat_diplotypes VALUES (1, 1, 'CYP2C19', '*1/*2', 'Intermediate Metabolizer', '1.0');
        INSERT INTO pharmgkb_annotations VALUES ('rs4244285', 'CYP2C19', 'omeprazole', 'Metabolism/PK', 'yes', 'Increased plasma concentrations', '1A', 'CYP2C19*2 slows omeprazole clearance');
        INSERT INTO pharmgkb_annotations VALUES ('rs999999999', 'TOMM40', 'CrypticCoordDrug', 'Metabolism/PK', 'yes', 'lipid response', '2A', 'CrypticCoordMarker PGx annotation');

        INSERT INTO prs_scores VALUES (1, 'PGS000018', 'Coronary artery disease', 'cardiovascular', 'cardio', 'in_app', 78.0, 0.77, 1, 'high', 0, 'EUR', NULL, NULL);
        INSERT INTO prs_scores VALUES (1, 'PGS000025', 'Alzheimer disease', 'neurology', 'neuro', 'in_app', 91.0, 1.34, 1, 'high', 0, 'EUR', NULL, NULL);
        INSERT INTO prs_scores VALUES (1, 'PGS000061', 'LDL cholesterol', 'cardiovascular', 'lipids', 'in_app', 84.0, 1.0, 1, 'high', 0, 'EUR', NULL, NULL);

        INSERT INTO user_haplogroups VALUES (1, 1, 'maternal', 'H1a1', 'high', 'HaploGrep', 'L3 -> N -> R -> H -> H1a1');
        INSERT INTO clingen_gene_validity VALUES (1, 'LDLR', 'Familial hypercholesterolemia', 'Definitive', 'AD', 'FH GCEP');
        INSERT INTO clingen_gene_validity VALUES (2, 'APOE', 'Alzheimer disease', 'Definitive', 'SD', 'Neuro GCEP');
        INSERT INTO user_gene_variants VALUES (1, 10, 'LDLR');
        INSERT INTO user_gene_variants VALUES (1, 11, 'APOE');

        INSERT INTO blood_test_reports VALUES (1, 1, '2026-06-01', 'Thriva', 'thriva_june.pdf');
        INSERT INTO blood_test_reports VALUES (2, 1, '2026-09-15', 'Medichecks', 'medichecks_sep.pdf');
        INSERT INTO blood_test_results VALUES (101, 1, 'ApoB', 'Lipids', 0.85, NULL, 'g/L', NULL);
        INSERT INTO blood_test_results VALUES (102, 2, 'ApoB', 'Lipids', 0.72, NULL, 'g/L', NULL);
        INSERT INTO blood_test_results VALUES (103, 2, 'Vitamin D', 'Vitamins', 95.0, NULL, 'nmol/L', NULL);
        INSERT INTO blood_test_results VALUES (104, 2, 'Genotype Panel', 'Genetics', NULL, 'APOE e3/e4', NULL, NULL);

        INSERT INTO medical_documents VALUES (1, 1, '2026-08-20', 'Cardiology Consultation Letter', 'letter', 'Harley Street', 'Reviewed ApoB and coronary calcium score of zero.');
        INSERT INTO imaging_studies VALUES (1, 1, 'ct', '2026-07-10', 'Chest', 'Coronary Calcium Score CT', 'Agatston score 0, no calcified plaque.');

        INSERT INTO supplement_definitions VALUES (42, 1, 'Creatine Monohydrate', 'supplement', 'Performance', '5g daily for cognition and strength', '[{"name":"Creatine","amount":5,"unit":"g"}]', '["Creatinine"]', 0, NULL);
        INSERT INTO supplement_periods VALUES (420, 42, 'Thorne', '5g', NULL, 'powder', '2026-01-01', NULL, NULL, 'Mix in water');

        INSERT INTO health_actions VALUES (1, 1, 'Retest ApoB in 6 months', 'Confirm lipid response after diet change', 'insight', 'LDL cholesterol', 'cardiovascular', 'high', 'open', 'hide');
        INSERT INTO health_actions VALUES (2, 1, 'Schedule neurology baseline', 'Baseline cognitive check', 'insight', 'APOE e4 status', 'neurology', 'high', 'open', 'show');

        INSERT INTO personal_medical_history VALUES (1, 1, 'Asthma', 2005, 'resolved', 'Mild childhood asthma');
        INSERT INTO family_medical_history VALUES (1, 1, 'father', 'Hypertension', 55, 'Managed on ACE inhibitor');
        INSERT INTO health_notes VALUES (1, 1, 'Annual Physical Summary', 'Blood pressure optimal and ApoB improving.', 'clinical', '2026-09-20');

        INSERT INTO wiki_pages VALUES (1, 1, 'Longevity Protocol', 0, 'Core stack includes creatine and zone 2 training.', '2026-10-01');
        INSERT INTO wiki_aliases VALUES (1, 1, 1, 'Stack');
        INSERT INTO wiki_blocks VALUES (1, 1, 1, 'Key biomarker target is ApoB below 0.7.');

        INSERT INTO daily_diary VALUES (1, 1, '2026-09-28', 'Felt super sharp after morning sauna and cold plunge.');
        INSERT INTO mood_state_of_mind VALUES (1, 1, '2026-09-28T09:00:00Z', 'daily_mood', 0.8, 'pleasant', '["energized", "calm"]');
        INSERT INTO mood_phq9_responses VALUES (1, 1, '2026-09-25', 2);

        INSERT INTO habits VALUES (7, 1, 'Morning Sauna', '20 min sauna session', '🔥', NULL);

        INSERT INTO manual_workouts VALUES (88, 1, 'Upper Body Push', '2026-09-29T08:00:00Z', NULL, 3600, 'strength_training', 'Felt strong on bench press', 'completed');
        INSERT INTO manual_sets VALUES (880, 88, 1, 'Barbell Bench Press', 100.0, 5);
        INSERT INTO oura_workouts VALUES ('oura-w-1', 1, '2026-09-27', 'running', 'Thames Tempo Run', 2400, 420.0, 'moderate');

        INSERT INTO food_log VALUES (1, 1, '2026-09-28', 'lunch', 'Wild Salmon Bowl', 620, 48, 45, 24);
        INSERT INTO food_log VALUES (2, 1, '2026-09-29', 'lunch', 'Wild Salmon Bowl', 640, 50, 45, 24);
        INSERT INTO foods VALUES (1, 1, 'Greek Yogurt', 'Fage', 150, 18);

        INSERT INTO media_recommendations VALUES (1, 1, 'book', 'Outlive', 'Peter Attia', 2023, 'done', 'loved', 'Longevity medicine framework', NULL, 'Claude', 'Great ApoB chapter', '2026-09-01');
        INSERT INTO gratitude_entries VALUES (1, 1, '2026-09-29', '["Sunny walk in Bath", "Family dinner", "Good sleep"]');
        INSERT INTO glp1_regimens VALUES (1, 1, 'zepbound', NULL, 'injection', 5.0, 'weekly', '2026-06-01', NULL);
        INSERT INTO glp1_doses VALUES (1, 1, 1, '2026-09-25', 5.0, 'taken', 'abdomen_left', 'Zero nausea this week');
        INSERT INTO books VALUES (1, 1, 'The Emperor of All Maladies', 'Siddhartha Mukherjee', '2026-05-01', 'kindle', 'reading', 5, 'Remarkable oncology history');

        -- Seed User 2 with canary token across tables for strict isolation checks
        INSERT INTO supplement_definitions VALUES (999, 2, 'CANARY_OTHER_USER_999', 'supplement', 'Secret', 'Private', NULL, NULL, 0, NULL);
        INSERT INTO blood_test_reports VALUES (999, 2, '2026-09-01', 'CANARY_OTHER_USER_999', 'secret.pdf');
        INSERT INTO blood_test_results VALUES (999, 999, 'CANARY_OTHER_USER_999', 'Secret', 1.0, NULL, 'u', NULL);
        INSERT INTO medical_documents VALUES (999, 2, '2026-09-01', 'CANARY_OTHER_USER_999', 'letter', 'Clinic', 'Secret');
        INSERT INTO manual_workouts VALUES (999, 2, 'CANARY_OTHER_USER_999', '2026-09-01T08:00:00Z', NULL, 1800, 'strength', 'Secret', 'completed');
        INSERT INTO life_insights VALUES (999, 2, 'cardiovascular', 'CANARY_OTHER_USER_999', 'Secret', 'likely', 'Secret', NULL, '[]', 1, 'hide');
        INSERT INTO fitness_briefs VALUES (999, 2, 'agy', 'CANARY_OTHER_USER_999', 'Secret fitness brief', 'ready', '2026-09-01');
        INSERT INTO health_actions VALUES (999, 2, 'CANARY_OTHER_USER_999', 'Secret', 'manual', NULL, 'cardiovascular', 'high', 'open', 'hide');
        INSERT INTO media_recommendations VALUES (999, 2, 'book', 'CANARY_OTHER_USER_999', 'Author', 2025, 'queued', NULL, 'Secret', NULL, 'Claude', NULL, '2026-09-01');
        INSERT INTO food_log VALUES (999, 2, '2026-09-01', 'dinner', 'CANARY_OTHER_USER_999', 500, 30, 40, 20);
        INSERT INTO gratitude_entries VALUES (999, 2, '2026-09-01', '["CANARY_OTHER_USER_999", "", ""]');
        INSERT INTO glp1_doses VALUES (999, 2, 999, '2026-09-01', 2.5, 'taken', 'abdomen_left', 'CANARY_OTHER_USER_999');
        INSERT INTO books VALUES (999, 2, 'CANARY_OTHER_USER_999', 'Other', '2026-01-01', 'kindle', 'unread', NULL, 'Secret');
        INSERT INTO wiki_pages VALUES (999, 2, 'CANARY_OTHER_USER_999', 0, 'Secret', '2026-09-01');
        INSERT INTO family_medical_history VALUES (999, 2, 'mother', 'CANARY_OTHER_USER_999', 60, 'Secret');
        INSERT INTO pharmcat_recommendations VALUES (999, 2, 'CANARY_OTHER_USER_999', 'CPIC', 'CYP2D6', 'Strong', 'Secret', 'Secret');
    """)
    conn.commit()
    return conn


def _ctx(conn):
    @contextlib.contextmanager
    def _cm():
        yield conn
    return _cm


def _user(uid: int = 1, email: str = "u1@example.com") -> User:
    return User(user_id=uid, email=email, name="Test User", picture=None)


def run_search(conn, q: str, *, uid: int = 1, sources=None, limit: int = 10, mike_only: bool = False):
    with patched(S, "get_db_context", _ctx(conn)), patched(S, "_is_mike_only_enabled", lambda u: mike_only):
        return S.universal_search(q=q, sources=sources, limit=limit, user=_user(uid))


def set_pref(conn, uid: int, key: str, value) -> None:
    conn.execute("DELETE FROM user_preferences WHERE user_id = ? AND key = ?", (uid, key))
    conn.execute("INSERT INTO user_preferences VALUES (?, ?, ?)", (uid, key, json.dumps(value)))
    conn.commit()


def test_all_sources_and_stale_table_fixes():
    conn = make_db()
    set_pref(conn, 1, "gratitude.enabled", True)
    set_pref(conn, 1, "glp1.enabled", True)

    # Seed cached correlation for user 1 (apoe_hidden=True, habits_off=False, glp1_on=True, lab_unit="si")
    CORR.invalidate_cache(1)
    CORR._cache_put(
        ("1", 180, True, False, True, "si"),
        {
            "generated_at": "2026-10-01T00:00:00Z",
            "window_days": 180,
            "findings": [
                {
                    "id": "sauna_hrv",
                    "key": "abcd1234abcd1234",
                    "category": "fast_moving",
                    "headline": "Morning sauna correlates with higher overnight HRV",
                    "summary": "On sauna days overnight HRV averaged +7 ms.",
                    "exposure": "Morning Sauna",
                    "outcome": "HRV",
                    "effect_label": "+7 ms",
                    "confidence": "likely",
                    "dismissed": False,
                },
                {
                    "id": "apoe_corr",
                    "key": "ffff1111ffff1111",
                    "category": "genetics_clinical",
                    "headline": "APOE e4 and LDL elevation",
                    "summary": "APOE e4 carriers often show higher LDL.",
                    "exposure": "APOE",
                    "outcome": "LDL",
                    "effect_label": "+18%",
                    "confidence": "established",
                    "dismissed": False,
                },
            ],
        },
    )

    # Supplements (from supplement_definitions + supplement_periods -> /supplements/42)
    r = run_search(conn, "Creatine", mike_only=True)
    supp = [x for x in r.results if x.source == "supplements"]
    check("supplements queries supplement_definitions + periods", len(supp) == 1 and supp[0].title == "Creatine Monohydrate")
    check("supplements deep-links to /supplements/{id}", supp and supp[0].url == "/supplements/42", str(supp))
    check("supplements includes brand from supplement_periods", supp and "Thorne" in (supp[0].subtitle or ""))

    # Brand search matches via supplement_periods
    r_brand = run_search(conn, "Thorne", sources="supplements")
    check("supplements matches brand on supplement_periods", len(r_brand.results) == 1)

    # Workouts: manual_workouts, manual_sets, oura_workouts
    r_wk = run_search(conn, "Bench Press", sources="workouts")
    urls = {x.url for x in r_wk.results}
    check("workouts finds manual_workouts + manual_sets exercise", "/workouts/manual/88" in urls and "/workouts/exercise/Barbell%20Bench%20Press" in urls, str(urls))
    r_oura_wk = run_search(conn, "Thames Tempo", sources="workouts")
    check("workouts finds oura_workouts", len(r_oura_wk.results) == 1 and r_oura_wk.results[0].url == "/workouts/oura/oura-w-1")

    # Correlations (from cache, APOE finding filtered)
    r_corr = run_search(conn, "sauna", sources="correlations")
    check("correlations finds cached finding", len(r_corr.results) == 1 and r_corr.results[0].url == "/insights?tab=correlations&category=fast_moving")

    # Narrative, Life Insights, Genome & Labs Brief, Fitness Brief
    r_nar = run_search(conn, "ApoB", sources="narrative")
    nar_urls = {x.url for x in r_nar.results}
    check("narrative finds life_insights + genome_labs_brief", "/insights" in nar_urls and "/insights#genome-labs" in nar_urls, str(nar_urls))
    r_nar2 = run_search(conn, "cardiovascular markers", sources="narrative")
    check("narrative finds life_narrative", any(x.title == "Your Health Narrative" for x in r_nar2.results))
    r_fit = run_search(conn, "Posterior-chain", sources="narrative")
    check("narrative finds fitness_briefs linking to /insights#training",
          len(r_fit.results) == 1 and r_fit.results[0].url == "/insights#training",
          str(r_fit.results))

    # DNA Insights deep-link to /insights?tab=dna
    r_di = run_search(conn, "PCSK9", sources="dna_insights")
    check("dna_insights links to /insights?tab=dna&domain=&highlight=",
          len(r_di.results) == 1 and r_di.results[0].url == "/insights?tab=dna&domain=cardiovascular&highlight=1",
          str(r_di.results))

    # Blood tests deduplication (2 ApoB draws -> 1 result with latest date + count + /blood?biomarker=ApoB)
    r_lab = run_search(conn, "ApoB", sources="blood_tests")
    check("blood_tests deduplicates repeated biomarker dates", len(r_lab.results) == 1, str(r_lab.results))
    check("blood_tests keeps latest date and count", r_lab.results and "2026-09-15" in (r_lab.results[0].subtitle or "") and "2 results" in (r_lab.results[0].subtitle or ""))
    check("blood_tests links to /blood?biomarker=", r_lab.results and r_lab.results[0].url == "/blood?biomarker=ApoB")
    r_lab_name = run_search(conn, "Medichecks", sources="blood_tests")
    check("blood_tests matches lab_name", len(r_lab_name.results) >= 1)

    # Medical documents & Imaging
    r_doc = run_search(conn, "Harley Street", sources="documents")
    check("documents finds medical_documents", len(r_doc.results) == 1 and r_doc.results[0].url == "/health-history")
    r_img = run_search(conn, "Agatston", sources="imaging")
    check("imaging links to /imaging", len(r_img.results) == 1 and r_img.results[0].url == "/imaging")

    # DNA PGx (PharmCAT rec, diplotype, PharmGKB)
    r_pgx = run_search(conn, "CYP2C19", sources="dna_pgx")
    check("dna_pgx returns rec + diplotype + PharmGKB", len(r_pgx.results) >= 3, str([(x.title, x.url) for x in r_pgx.results]))
    check("dna_pgx links rec to /dna?tab=medications&med=", any(x.url == "/dna?tab=medications&med=clopidogrel" for x in r_pgx.results))

    # DNA PRS scores
    r_prs = run_search(conn, "Coronary artery", sources="dna_scores")
    check("dna_scores finds non-APOE PRS", len(r_prs.results) == 1 and "78th percentile" in (r_prs.results[0].subtitle or "") and r_prs.results[0].url == "/dna?tab=scores")

    # DNA Ancestry (haplogroups + user-carried ClinGen)
    r_anc = run_search(conn, "H1a1", sources="dna_ancestry")
    check("dna_ancestry finds haplogroup", len(r_anc.results) == 1 and r_anc.results[0].url == "/dna?tab=ancestry")
    r_cg = run_search(conn, "LDLR", sources="dna_ancestry")
    check("dna_ancestry finds user-carried ClinGen gene", len(r_cg.results) == 1 and r_cg.results[0].url == "/dna/gene/LDLR")

    # DNA Variants (exact rsID + SNPedia/ClinVar)
    r_var = run_search(conn, "rs1801133", sources="dna_variants")
    check("dna_variants finds MTHFR rs1801133", len(r_var.results) == 1 and r_var.results[0].url == "/variant/rs1801133")

    # Health Actions, Family & Personal History, Notes
    r_act = run_search(conn, "Retest ApoB", sources="actions")
    check("actions finds health_actions", len(r_act.results) == 1 and r_act.results[0].url == "/actions")
    r_fam = run_search(conn, "Hypertension", sources="medical_history")
    check("medical_history finds family_medical_history", len(r_fam.results) == 1 and "Family" in (r_fam.results[0].subtitle or "") and r_fam.results[0].url == "/health-history")
    r_pers = run_search(conn, "Asthma", sources="medical_history")
    check("medical_history finds personal_medical_history", len(r_pers.results) == 1 and r_pers.results[0].url == "/health-history")
    r_note = run_search(conn, "Annual Physical", sources="notes")
    check("notes links to /health-history", len(r_note.results) == 1 and r_note.results[0].url == "/health-history")

    # Wiki, Diary, Mood, Habits
    r_wiki = run_search(conn, "Stack", sources="wiki")
    check("wiki finds alias and links to /wiki/Longevity%20Protocol", len(r_wiki.results) == 1 and r_wiki.results[0].url == "/wiki/Longevity%20Protocol")
    r_diary = run_search(conn, "cold plunge", sources="diary")
    check("diary links to /mood", len(r_diary.results) == 1 and r_diary.results[0].url == "/mood")
    r_mood = run_search(conn, "energized", sources="mood")
    check("mood finds mood_state_of_mind label", len(r_mood.results) == 1 and r_mood.results[0].url == "/mood")
    r_phq = run_search(conn, "PHQ-9", sources="mood")
    check("mood finds PHQ-9 questionnaire", len(r_phq.results) == 1 and "Latest score: 2" in (r_phq.results[0].snippet or ""))
    r_hab = run_search(conn, "Morning Sauna", sources="habits")
    check("habits links to /habits/{id}", len(r_hab.results) == 1 and r_hab.results[0].url == "/habits/7")

    # Food (deduplicated food_log + saved foods)
    r_food = run_search(conn, "Salmon", sources="food")
    check("food deduplicates food_log entries", len(r_food.results) == 1 and "Logged 2×" in (r_food.results[0].subtitle or "") and r_food.results[0].url == "/food")
    r_f2 = run_search(conn, "Fage", sources="food")
    check("food searches user saved foods", len(r_f2.results) == 1 and r_f2.results[0].title == "Greek Yogurt")

    # Biometrics (Oura, Withings, Biological Age, Apple Health)
    r_bio_w = run_search(conn, "Body Fat", sources="oura")
    check("biometrics finds Withings body fat -> /scales", any(x.url == "/scales" for x in r_bio_w.results))
    r_bio_age = run_search(conn, "PhenoAge", sources="oura")
    check("biometrics finds PhenoAge -> /biological-age", any(x.url == "/biological-age" for x in r_bio_age.results))
    r_bio_ah = run_search(conn, "Apple Health", sources="oura")
    check("biometrics finds Apple Health -> /oura", any(x.url == "/oura" for x in r_bio_ah.results))

    # Recommendations, Gratitude, GLP-1, Books
    r_rec = run_search(conn, "Outlive", sources="recommendations")
    check("recommendations finds media_recommendations", len(r_rec.results) == 1 and r_rec.results[0].url == "/recommendations")
    r_grat = run_search(conn, "Bath", sources="gratitude")
    check("gratitude finds gratitude_entries when enabled", len(r_grat.results) == 1 and r_grat.results[0].url == "/gratitude")
    r_glp = run_search(conn, "tirzepatide", sources="glp1")
    check("glp1 matches catalog generic name for zepbound", len(r_glp.results) == 1 and r_glp.results[0].url == "/glp1")
    r_glp_dose = run_search(conn, "nausea", sources="glp1")
    check("glp1 finds dose note", len(r_glp_dose.results) == 1 and r_glp_dose.results[0].url == "/glp1")
    r_bk = run_search(conn, "Mukherjee", sources="books", mike_only=True)
    check("books finds books when mike_only with highlight param", len(r_bk.results) == 1 and r_bk.results[0].url == "/books?highlight=1")

    CORR.invalidate_cache(1)


def test_strict_user_isolation():
    conn = make_db()
    set_pref(conn, 1, "gratitude.enabled", True)
    set_pref(conn, 1, "glp1.enabled", True)
    r = run_search(conn, "CANARY_OTHER_USER_999", uid=1, mike_only=True)
    check("user 1 sees zero rows belonging to user 2", r.total_results == 0, str([(x.source, x.title) for x in r.results]))


def test_apoe_disclosure_everywhere():
    conn = make_db()
    # Default preference is 'ask' (hidden)
    CORR.invalidate_cache(1)
    CORR._cache_put(
        ("1", 180, True, False, False, "si"),
        {
            "generated_at": "2026-10-01T00:00:00Z",
            "window_days": 180,
            "findings": [
                {
                    "id": "apoe_corr",
                    "key": "ffff1111ffff1111",
                    "category": "genetics_clinical",
                    "headline": "APOE e4 and LDL elevation",
                    "summary": "APOE e4 carriers often show higher LDL.",
                    "exposure": "APOE",
                    "outcome": "LDL",
                    "effect_label": "+18%",
                    "confidence": "established",
                    "dismissed": False,
                },
            ],
        },
    )

    # 1. Explicit "APOE" query -> only the single HIDDEN_NOTE marker, zero real rows
    r_apoe = run_search(conn, "APOE")
    check("APOE hidden: query 'APOE' returns exactly 1 HIDDEN_NOTE", len(r_apoe.results) == 1 and r_apoe.results[0].snippet == DISC.HIDDEN_NOTE and r_apoe.results[0].url == DISC.SETTINGS_PATH, str(r_apoe.results))

    # 2. Direct rsID lookup for rs429358 -> hidden + HIDDEN_NOTE
    r_rs = run_search(conn, "rs429358")
    check("APOE hidden: rs429358 returns only HIDDEN_NOTE", len(r_rs.results) == 1 and r_rs.results[0].id == 0 and r_rs.results[0].snippet == DISC.HIDDEN_NOTE, str(r_rs.results))

    # 3. Clean-text insight whose `sources` mention APOE -> hidden!
    r_clean_ins = run_search(conn, "Lipid neuroprotection", sources="dna_insights")
    check("APOE hidden: dna_insight with APOE in sources is hidden", len(r_clean_ins.results) == 0, str(r_clean_ins.results))

    # 4. Clean-text health action derived from hidden APOE insight (HUD-395) -> hidden!
    r_act = run_search(conn, "neurology baseline", sources="actions")
    check("APOE hidden: action from hidden APOE insight is hidden (HUD-395)", len(r_act.results) == 0, str(r_act.results))

    # 5. Alzheimer's PRS PGS000025 -> hidden! (Query names Alzheimer -> only HIDDEN_NOTE, zero dna_scores)
    #    Region-led PGS000061 -> withheld (no percentile!)
    r_alz_prs = run_search(conn, "Alzheimer", sources="dna_scores")
    check("APOE hidden: Alzheimer PRS is hidden", not any(x.source == "dna_scores" for x in r_alz_prs.results), str(r_alz_prs.results))
    r_ldl_prs = run_search(conn, "LDL cholesterol", sources="dna_scores")
    check("APOE hidden: region-led LDL PRS is withheld with no percentile", len(r_ldl_prs.results) == 1 and "percentile" not in (r_ldl_prs.results[0].subtitle or "") and "APOE" in (r_ldl_prs.results[0].snippet or ""), str(r_ldl_prs.results))

    # 6. Genome & Labs Brief: APOE-hidden brief returned, APOE-aware brief never leaked
    r_brief = run_search(conn, "restricted loci", sources="narrative")
    check("APOE hidden: serves apoe_included=FALSE brief", len(r_brief.results) == 1)
    r_brief_leak = run_search(conn, "carrier status", sources="narrative")
    check("APOE hidden: never serves apoe_included=TRUE brief", len(r_brief_leak.results) == 0, str(r_brief_leak.results))

    # 7. ClinGen APOE gene -> hidden!
    r_cg = run_search(conn, "APOE", sources="dna_ancestry")
    check("APOE hidden: ClinGen APOE gene hidden (only HIDDEN_NOTE)", all(x.id == 0 for x in r_cg.results), str(r_cg.results))

    # 7b. Coordinate-level APOE SQL gate: non-APOE-named variant/PGx at hidden chr19:44908822
    r_coord = run_search(conn, "CrypticCoordMarker", sources="dna_variants,dna_pgx")
    check("APOE hidden: non-APOE-named variant & PGx at hidden APOE coord are blocked in SQL",
          len(r_coord.results) == 0, str(r_coord.results))

    # 7c. Blood test row whose value_text carries an APOE genotype -> hidden!
    r_lab_apoe = run_search(conn, "Genotype Panel", sources="blood_tests")
    check("APOE hidden: blood test row with APOE value_text is dropped",
          len(r_lab_apoe.results) == 0, str(r_lab_apoe.results))

    # 8. When preference is 'show', APOE results appear and no HIDDEN_NOTE
    set_pref(conn, 1, DISC.APOE_PREF_KEY, "show")
    r_show = run_search(conn, "APOE")
    check("APOE shown: surfaces APOE findings without HIDDEN_NOTE",
          any(x.source == "dna_insights" for x in r_show.results)
          and any(x.source == "dna_variants" and x.id == 11 for x in r_show.results)
          and not any(x.snippet == DISC.HIDDEN_NOTE for x in r_show.results),
          str([(x.source, x.id, x.title) for x in r_show.results]))

    CORR.invalidate_cache(1)


def test_feature_flag_gating():
    conn = make_db()

    # Default: habits ON, gratitude OFF, glp1 OFF, mike_only OFF
    r_def = run_search(conn, "sauna", mike_only=False)
    avail = {s.key for s in r_def.available_sources}
    check("default available_sources includes habits", "habits" in avail)
    check("default available_sources omits gratitude, glp1, books",
          not ({"gratitude", "glp1", "books"} & avail), str(avail))

    # Explicit source requests for gated sources must still return 0
    check("gratitude off blocks explicit sources=gratitude", len(run_search(conn, "Bath", sources="gratitude").results) == 0)
    check("glp1 off blocks explicit sources=glp1", len(run_search(conn, "zepbound", sources="glp1").results) == 0)
    check("mike_only off blocks explicit sources=books", len(run_search(conn, "Mukherjee", sources="books", mike_only=False).results) == 0)

    # habits_off = True (HUD-435)
    set_pref(conn, 1, "habits.enabled", False)
    r_hoff = run_search(conn, "Sauna", sources="habits")
    check("habits_off blocks explicit sources=habits", len(r_hoff.results) == 0)
    check("habits_off omits habits from available_sources", "habits" not in {s.key for s in r_hoff.available_sources})

    # Enable all gates
    set_pref(conn, 1, "habits.enabled", True)
    set_pref(conn, 1, "gratitude.enabled", True)
    set_pref(conn, 1, "glp1.enabled", True)
    r_all = run_search(conn, "a", mike_only=True)
    avail_all = {s.key for s in r_all.available_sources}
    check(f"all gates enabled exposes all {len(S.ALL_SOURCE_KEYS)} sources", len(avail_all) == len(S.ALL_SOURCE_KEYS), f"{len(avail_all)} vs {len(S.ALL_SOURCE_KEYS)}")


def test_correlations_never_blocks_on_cold_cache():
    conn = make_db()
    CORR.invalidate_cache(1)
    called = []

    def boom(*args, **kwargs):
        called.append(True)
        raise AssertionError("compute_correlations must never be called during universal search")

    with patched(CORR, "compute_correlations", boom):
        r = run_search(conn, "sauna", sources="correlations")
    check("cold correlation cache returns empty without calling compute_correlations", len(r.results) == 0 and not called)
    check("warm_correlations_async is a no-op on SQLite", CORR.warm_correlations_async(conn, 1) is False)

    # Verify single-flight + cooldown guard on a fake Postgres connection
    spawned = []
    with CORR._WARM_LOCK:
        CORR._WARM_INFLIGHT.clear()
        CORR._WARM_LAST_ATTEMPT.clear()

    class _FakePg:
        pass
    _FakePg.__module__ = "psycopg2.extensions"

    from backend.services import db_context
    with patched(db_context, "spawn", lambda fn, **kw: spawned.append(kw.get("as_user_id"))):
        first = CORR.warm_correlations_async(_FakePg(), 1)
        second = CORR.warm_correlations_async(_FakePg(), 1)
    with CORR._WARM_LOCK:
        CORR._WARM_INFLIGHT.clear()
        CORR._WARM_LAST_ATTEMPT.clear()
    check("warm_correlations_async spawns once per user and deduplicates concurrent calls",
          first is True and second is False and spawned == [1], f"{first}, {second}, {spawned}")


def test_relevance_ranking_exact_beats_body():
    conn = make_db()
    # "Outlive" is exact title in recommendations, and let's add a diary body mention of "Outlive"
    conn.execute("INSERT INTO daily_diary VALUES (2, 1, '2026-09-30', 'Read a chapter of Outlive before bed.')")
    conn.commit()
    r = run_search(conn, "Outlive")
    check("exact title outranks diary body mention", len(r.results) >= 2 and r.results[0].source == "recommendations" and r.results[0].relevance == 1.0 and r.results[-1].relevance < 0.7, str([(x.source, x.relevance) for x in r.results]))


def test_all_emitted_urls_match_real_non_redirecting_routes():
    routes_src = (ROOT / "frontend/src/AppRoutes.tsx").read_text(encoding="utf-8")
    # Collect non-redirecting Route paths (exclude <Navigate ... /> routes)
    real_routes: list[str] = []
    redirect_routes: set[str] = set()
    for m in re.finditer(r'<Route\s+path="([^"]+)"\s+element=\{([^}]+)\}', routes_src):
        path, elem = m.group(1), m.group(2)
        if "Navigate" in elem:
            redirect_routes.add(path)
        else:
            real_routes.append(path)
    # Also handle multiline <Route\n  path="..."\n  element={\n    <Layout>...
    for m in re.finditer(r'<Route\s+path="([^"]+)"\s+element=\{\s*<Layout>', routes_src):
        if m.group(1) not in real_routes:
            real_routes.append(m.group(1))

    def matches_route(url: str) -> bool:
        path = url.split("?")[0].split("#")[0]
        if path in redirect_routes:
            return False
        for rp in real_routes:
            pattern = "^" + re.sub(r":[^/]+", r"[^/]+", rp) + "$"
            if re.fullmatch(pattern, path):
                return True
        return False

    conn = make_db()
    set_pref(conn, 1, "gratitude.enabled", True)
    set_pref(conn, 1, "glp1.enabled", True)
    CORR.invalidate_cache(1)
    CORR._cache_put(
        ("1", 180, True, False, True, "si"),
        {"findings": [{"id": "c1", "key": "1111222233334444", "category": "fast_moving", "headline": "a test", "summary": "a", "exposure": "a", "outcome": "a", "confidence": "likely", "dismissed": False}]},
    )

    urls: set[str] = set()
    for q in ("a", "e", "o", "Creatine", "ApoB", "Bench Press", "Thames", "CYP2C19", "H1a1", "LDLR", "rs1801133", "Body Fat", "PhenoAge", "APOE"):
        res = run_search(conn, q, limit=20, mike_only=True)
        for item in res.results:
            urls.add(item.url)

    check("collected URLs across sources", len(urls) >= 18, f"only {len(urls)}: {sorted(urls)}")
    bad = sorted(u for u in urls if not matches_route(u))
    check("every emitted URL maps to a real non-redirecting AppRoutes.tsx route", not bad, f"invalid/redirect URLs: {bad}")
    CORR.invalidate_cache(1)


def _run() -> int:
    tests = (
        test_all_sources_and_stale_table_fixes,
        test_strict_user_isolation,
        test_apoe_disclosure_everywhere,
        test_feature_flag_gating,
        test_correlations_never_blocks_on_cold_cache,
        test_relevance_ranking_exact_beats_body,
        test_all_emitted_urls_match_real_non_redirecting_routes,
    )
    for fn in tests:
        print(fn.__name__)
        fn()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
