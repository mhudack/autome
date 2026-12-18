"""Tests for canonical biomarker resolution (#71).
`python backend/services/test_biomarker_registry.py`."""

import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import biomarker_registry as R  # noqa: E402


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE biomarker_registry (canonical_id TEXT PRIMARY KEY, display_name TEXT,
            loinc_code TEXT, canonical_unit TEXT, category TEXT);
        CREATE TABLE biomarker_aliases (raw_name TEXT PRIMARY KEY, canonical_id TEXT, match_type TEXT);
        CREATE TABLE biomarker_review_queue (raw_name TEXT PRIMARY KEY, seen_count INTEGER DEFAULT 1,
            suggested_canonical_id TEXT, status TEXT DEFAULT 'pending');
        """
    )
    R.seed(conn)
    return conn


def test_exact_alias():
    conn = _db()
    assert R.resolve(conn, "hs-CRP") == ("hs_crp", "exact")
    assert R.resolve(conn, "CRP") == ("c_reactive_protein", "exact")
    assert R.resolve(conn, "White Cell Count") == ("white_blood_cell_count", "exact")


def test_crp_and_hs_crp_are_different_analytes():
    """Different assay, lower detection limit: hs-CRP never merges into CRP
    (Sep 26, 2026 ticket). Spelling variants of each still share a history."""
    conn = _db()
    assert R.resolve(conn, "hs-CRP")[0] == R.resolve(conn, "High-sensitivity CRP")[0] == "hs_crp"
    assert R.resolve(conn, "CRP")[0] == R.resolve(conn, "C-Reactive Protein")[0] == "c_reactive_protein"
    assert R.display_name_of("hs-CRP") != R.display_name_of("CRP")


def test_normalized_match_writes_alias():
    conn = _db()
    cid, mt = R.resolve(conn, "hs CRP!!")   # punctuation/space variant
    assert cid == "hs_crp" and mt == "normalized"
    # now an exact alias exists
    assert R.resolve(conn, "hs crp!!")[1] == "exact"


def test_unknown_goes_to_queue():
    conn = _db()
    assert R.resolve(conn, "Some Novel Marker") == (None, None)
    row = conn.execute("SELECT seen_count, status FROM biomarker_review_queue WHERE raw_name='some novel marker'").fetchone()
    assert row["status"] == "pending"
    R.resolve(conn, "Some Novel Marker")
    assert conn.execute("SELECT seen_count FROM biomarker_review_queue WHERE raw_name='some novel marker'").fetchone()["seen_count"] == 2


def test_backfill_no_count_is_idempotent():
    conn = _db()
    R.resolve(conn, "Novel", count=False)
    R.resolve(conn, "Novel", count=False)
    assert conn.execute("SELECT seen_count FROM biomarker_review_queue WHERE raw_name='novel'").fetchone()["seen_count"] == 1


def test_approve_writes_manual_alias():
    conn = _db()
    R.resolve(conn, "Wibble")
    R.approve(conn, "Wibble", "glucose")
    assert R.resolve(conn, "Wibble") == ("glucose", "exact")
    assert conn.execute("SELECT status FROM biomarker_review_queue WHERE raw_name='wibble'").fetchone()["status"] == "approved"


def test_assay_and_sample_condition_tags():
    assert R.assay_of("hs-CRP") == "high_sensitivity"
    assert R.assay_of("CRP") == "standard"
    assert R.sample_condition_of("Glucose (Random)") == "random"
    assert R.sample_condition_of("Glucose (Fasting)") == "fasting"


# Synonym pairs from supported lab formats.
SPLIT_HISTORIES = [
    ("TC: HDL ratio", "Cholesterol:HDL Ratio", "cholesterol_hdl_ratio"),
    ("Apolipoprotein B:A1 ratio", "ApoB:ApoA Ratio", "apob_apoa1_ratio"),
    ("Apolipoprotein A1", "Apolipoprotein A", "apolipoprotein_a1"),
    ("Thyroid-Stimulating Hormone", "TSH", "tsh"),
    ("Y-Glutamyl Transferase", "GGT", "ggt"),          # the PDF's mangled gamma
    ("Magnesium Serum", "Magnesium", "magnesium"),
    ("Estimated Glomerular Filtration Rate", "eGFR", "egfr"),
    ("Free Triiodothyronine", "Free T3", "free_t3"),
    ("Sex Hormone-Binding Globulin", "SHBG", "shbg"),
    ("Active Vitamin B12", "Vitamin B12 (Active)", "vitamin_b12_active"),
    ("Blood Urea Nitrogen", "Urea", "urea"),
    ("C-Reactive Protein", "CRP", "c_reactive_protein"),
    ("White blood cells", "White Cell Count", "white_blood_cell_count"),
]


def test_reported_synonyms_share_one_history():
    conn = _db()
    for a, b, cid in SPLIT_HISTORIES:
        assert R.resolve(conn, a)[0] == cid, f"{a!r} did not resolve to {cid}"
        assert R.resolve(conn, b)[0] == cid, f"{b!r} did not resolve to {cid}"
        assert R.display_name_of(a) == R.display_name_of(b), f"{a!r} charts apart from {b!r}"


def test_absolute_count_is_not_a_percentage():
    """Neko reports Lymphocytes as x10^9/L. Stripping '%' merged it with
    'Lymphocytes %' and filed a cell count as a percentage."""
    conn = _db()
    assert R.resolve(conn, "Lymphocytes")[0] == "lymphocytes_absolute"
    assert R.resolve(conn, "Lymphocyte %")[0] == "lymphocyte_percent"
    assert R.normalize("Lymphocytes") != R.normalize("Lymphocytes %")


def _db_with_results():
    conn = _db()
    conn.executescript(
        """
        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER, test_date TEXT);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
            biomarker_category TEXT, value REAL, unit TEXT, reference_low REAL, reference_high REAL,
            flag TEXT, canonical_id TEXT, assay TEXT, sample_condition TEXT,
            original_name TEXT, original_unit TEXT, original_value REAL);
        INSERT INTO blood_test_reports VALUES (1, 1, '2026-01-01'), (2, 1, '2026-06-01'), (3, 1, '2026-08-01');
        INSERT INTO blood_test_results (report_id, biomarker_name, biomarker_category, value, unit, canonical_id, assay) VALUES
            (1, 'Free T3', 'Thyroid', 5.1, 'pmol/L', 'free_t3', NULL),
            (3, 'Free Triiodothyronine', 'Other', 4.9, 'pmol/L', 'free_t3', NULL),
            (1, 'TSH', 'Thyroid', 1.2, 'uIU/mL', 'tsh', NULL),
            (3, 'Thyroid-Stimulating Hormone', 'Other', 1.4, 'mU/L', 'tsh', NULL),
            (2, 'hs-CRP', 'Inflammation', 0.6, 'mg/L', 'c_reactive_protein', 'high_sensitivity'),
            (1, 'C-Reactive Protein', 'Other', 2.0, 'mg/L', 'c_reactive_protein', 'standard'),
            (3, 'Blood Urea Nitrogen', 'Other', 14.0, 'mg/dL', 'urea', NULL),
            (3, 'eGFR', 'Kidney', 92, 'Ratio', 'egfr', NULL),
            (2, 'Mystery Analyte', 'Other', 1.0, 'x', NULL, NULL);
        """
    )
    return conn


def test_canonicalize_rows_merges_names_and_keeps_originals():
    conn = _db_with_results()
    stats = R.canonicalize_rows(conn)
    rows = {(r["id"]): dict(r) for r in conn.execute("SELECT * FROM blood_test_results").fetchall()}
    ft3 = [r for r in rows.values() if r["canonical_id"] == "free_t3"]
    assert {r["biomarker_name"] for r in ft3} == {"Free T3"} and {r["biomarker_category"] for r in ft3} == {"Thyroid"}
    assert rows[2]["original_name"] == "Free Triiodothyronine" and rows[2]["original_unit"] == "pmol/L"
    tsh = [r for r in rows.values() if r["canonical_id"] == "tsh"]
    assert {r["unit"] for r in tsh} == {"mIU/L"} and rows[3]["original_unit"] == "uIU/mL"
    assert rows[5]["canonical_id"] == "hs_crp" and rows[5]["biomarker_name"] == "hs-CRP", "hs-CRP split from CRP"
    assert rows[6]["canonical_id"] == "c_reactive_protein" and rows[6]["biomarker_name"] == "CRP"
    assert rows[7]["biomarker_name"] == "Urea" and rows[7]["unit"] == "mmol/L" and abs(rows[7]["value"] - 4.998) < 0.01
    assert rows[7]["original_value"] == 14.0 and rows[7]["original_unit"] == "mg/dL", "BUN in mg/dL converted, original kept"
    assert rows[8]["unit"] == "mL/min/1.73m^2", "eGFR's 'Ratio' unit is a source oddity"
    assert rows[9]["biomarker_name"] == "Mystery Analyte" and rows[9]["canonical_id"] is None, "unknown names are left alone"
    assert stats["hs_crp_split"] == 1
    # idempotent: a second run changes nothing
    again = R.canonicalize_rows(conn)
    assert again["renamed"] == 0 and again["converted"] == 0 and again["recategorized"] == 0
    # reversible
    R.revert_rows(conn)
    r7 = dict(conn.execute("SELECT biomarker_name, unit, value FROM blood_test_results WHERE id = 7").fetchone())
    assert r7 == {"biomarker_name": "Blood Urea Nitrogen", "unit": "mg/dL", "value": 14.0}


def test_glued_values_and_measurements_resolve():
    conn = _db()
    assert R.strip_glued_value("Creatine Kinase 310 U/L") == "Creatine Kinase"
    assert R.strip_glued_value("Globulin 20 g/L") == "Globulin"
    assert R.strip_glued_value("Free T3") == "Free T3" and R.strip_glued_value("Vitamin B12 (Active)") == "Vitamin B12 (Active)"
    assert R.resolve(conn, "Creatine Kinase 310 U/L")[0] == "creatine_kinase"
    assert R.resolve(conn, "Globulin 20 g/L")[0] == "globulin"
    assert R.resolve(conn, "non-HDL")[0] == "non_hdl_cholesterol"
    assert R.resolve(conn, "Eye pressure")[0] == "intraocular_pressure"
    assert R.resolve(conn, "Coronary calcium score")[0] == "coronary_artery_calcium"
    assert R.resolve(conn, "Contract and reset time")[0] == "ecg_contract_and_reset_time"
    assert R.category_of("intraocular_pressure") == "Eyes"


def test_unit_conversion_keeps_a_series_comparable():
    v, u = R.to_canonical_units("folate_serum", 10.0, "ug/L")
    assert (round(v, 2), u) == (22.66, "nmol/L")
    v, u = R.to_canonical_units("hba1c", 6.0, "%")
    assert round(v) == 42 and u == "mmol/mol"


def test_unit_spellings_reduce_to_one_key():
    assert R.unit_key("µmol/L") == R.unit_key("umol/L") == R.unit_key("μmol/l")
    for s in ("x10^9/L", "×10⁹/L", "10*9/L", "10E9/L", "x10 ^9 / L"):
        assert R.unit_key(s) == "10^9/l", s
    assert R.to_canonical_units("creatinine", 80.0, "µmol/L") == (80.0, "umol/L")


def test_us_conventional_units_convert():
    v, u = R.to_canonical_units("total_cholesterol", 200.0, "mg/dL")
    assert (round(v, 2), u) == (5.17, "mmol/L")
    v, u = R.to_canonical_units("triglycerides", 150.0, "mg/dL")
    assert (round(v, 2), u) == (1.69, "mmol/L")
    v, u = R.to_canonical_units("haematocrit", 42.0, "%")
    assert (round(v, 2), u) == (0.42, "L/L")
    assert R.to_canonical_units("platelets", 250.0, "K/uL") == (250.0, "x10^9/L")
    assert R.to_canonical_units("ferritin", 120.0, "ng/mL") == (120.0, "ug/L")


def test_can_convert():
    assert R.can_convert("glucose", "mg/dL") and R.can_convert("glucose", None)
    assert not R.can_convert("tsh", "g/L")
    assert R.can_convert(None, "anything") and R.can_convert("heart_age", "years")


def test_conversion_passes_through_what_it_cannot_convert():
    assert R.to_canonical_units("hba1c", 34.0, "mmol/mol") == (34.0, "mmol/mol")
    assert R.to_canonical_units(None, 1.0, "g/L") == (1.0, "g/L")
    assert R.to_canonical_units("ggt", 27.0, "IU/L") == (27.0, "U/L")   # same unit, two spellings
    assert R.to_canonical_units("folate_serum", None, "ug/L") == (None, "ug/L")


def test_distinct_analytes_stay_distinct():
    """Merging is only safe where it is right."""
    conn = _db()
    pairs = [("Testosterone", "Free Testosterone"), ("Folate", "Red Cell Folate"),
             ("Calcium", "Calcium (Corrected)"), ("TIBC", "UIBC"),
             ("Total Cholesterol", "Non-HDL Cholesterol"), ("Free T3", "Free T4")]
    for a, b in pairs:
        assert R.resolve(conn, a)[0] != R.resolve(conn, b)[0], f"{a!r} merged with {b!r}"


# --- HUD-28: US lab names, units and the differential ------------------------

US_NAMES = [
    # Quest
    ("CHOLESTEROL, TOTAL", "total_cholesterol"), ("LDL-CHOLESTEROL", "ldl_cholesterol"),
    ("CHOL/HDLC RATIO", "cholesterol_hdl_ratio"), ("NON HDL CHOLESTEROL", "non_hdl_cholesterol"),
    ("UREA NITROGEN (BUN)", "urea"), ("EGFR", "egfr"), ("CARBON DIOXIDE", "bicarbonate"),
    ("PROTEIN, TOTAL", "total_protein"), ("BILIRUBIN, TOTAL", "bilirubin"),
    ("ALBUMIN/GLOBULIN RATIO", "albumin_globulin_ratio"), ("WHITE BLOOD CELL COUNT", "white_blood_cell_count"),
    ("RED BLOOD CELL COUNT", "red_cell_count"), ("PLATELET COUNT", "platelets"),
    ("T4, FREE", "free_t4"), ("T3, FREE", "free_t3"), ("VITAMIN D,25-OH,TOTAL,IA", "vitamin_d"),
    ("HEMOGLOBIN A1c", "hba1c"), ("INSULIN", "insulin"), ("VITAMIN B12", "vitamin_b12"), ("HS CRP", "hs_crp"),
    ("ABSOLUTE NEUTROPHILS", "neutrophils_absolute"), ("ABSOLUTE MONOCYTES", "monocytes_absolute"),
    # Labcorp
    ("Cholesterol, Total", "total_cholesterol"), ("LDL Chol Calc (NIH)", "ldl_cholesterol"),
    ("LDL Cholesterol Calc", "ldl_cholesterol"), ("VLDL Cholesterol Cal", "vldl_cholesterol"),
    ("T. Chol/HDL Ratio", "cholesterol_hdl_ratio"), ("Glucose, Serum", "glucose"), ("BUN", "urea"),
    ("BUN/Creatinine Ratio", "bun_creatinine_ratio"), ("Creatinine, Serum", "creatinine"),
    ("Sodium, Serum", "sodium"), ("Potassium, Serum", "potassium"),
    ("Carbon Dioxide, Total", "bicarbonate"), ("Globulin, Total", "globulin"),
    ("AST (SGOT)", "ast"), ("ALT (SGPT)", "alt"), ("Phosphorus", "phosphate"),
    ("Thyroxine (T4)", "total_t4"), ("T4,Free(Direct)", "free_t4"),
    ("Vitamin D, 25-Hydroxy", "vitamin_d"), ("Folate (Folic Acid), Serum", "folate_serum"),
    ("Neutrophils (Absolute)", "neutrophils_absolute"), ("Lymphs (Absolute)", "lymphocytes_absolute"),
    ("Monocytes(Absolute)", "monocytes_absolute"), ("Eos (Absolute)", "eosinophils_absolute"),
    ("Baso (Absolute)", "basophils_absolute"), ("Immature Grans (Abs)", "immature_granulocytes_absolute"),
    # Function Health, MyChart, the mixed-unit report
    ("Apolipoprotein B (ApoB)", "apolipoprotein_b"), ("Homocysteine", "homocysteine"),
    ("TPO Antibodies", "tpo_antibodies"), ("Testosterone, Total", "testosterone"), ("Cortisol", "cortisol"),
    ("CO2", "bicarbonate"), ("Anion Gap", "anion_gap"), ("Glucose, fasting", "glucose"),
    ("Hemoglobin A1c (IFCC)", "hba1c"), ("Vitamin D, 25-OH", "vitamin_d"),
]


def test_us_lab_names_resolve():
    conn = _db()
    for name, cid in US_NAMES:
        assert R.resolve(conn, name)[0] == cid, f"{name!r} -> {R.resolve(conn, name)[0]}, want {cid}"
        assert R.canonical_of(name) == cid, name


def test_labcorp_cardiac_crp_is_hs_crp():
    conn = _db()
    assert R.resolve(conn, "C-Reactive Protein, Cardiac")[0] == "hs_crp"
    assert R.assay_of("C-Reactive Protein, Cardiac") == "high_sensitivity"
    assert R.resolve(conn, "C-Reactive Protein")[0] == "c_reactive_protein"


def test_total_and_active_b12_stay_apart():
    conn = _db()
    assert R.resolve(conn, "Vitamin B12")[0] != R.resolve(conn, "Active B12")[0]


def test_a_percent_differential_is_never_a_count():
    """US reports print "NEUTROPHILS 57 %" beside "ABSOLUTE NEUTROPHILS 3477
    cells/uL". By name alone the 57 % resolved to the absolute count and
    would have been stored as 57 x10^9/L."""
    conn = _db()
    for name, pct, count in (("NEUTROPHILS", "neutrophil_percent", "neutrophils_absolute"),
                             ("Lymphs", "lymphocyte_percent", "lymphocytes_absolute"),
                             ("LYMPHOCYTES", "lymphocyte_percent", "lymphocytes_absolute"),
                             ("Monocytes", "monocyte_percent", "monocytes_absolute"),
                             ("Eos", "eosinophil_percent", "eosinophils_absolute"),
                             ("BASOPHILS", "basophil_percent", "basophils_absolute"),
                             ("Immature Granulocytes", "immature_granulocyte_percent",
                              "immature_granulocytes_absolute")):
        assert R.resolve(conn, name, unit="%")[0] == pct, name
        assert R.canonical_of(name, "%") == pct, name
        assert R.resolve(conn, name, unit="x10E3/uL")[0] == count, name
        assert R.resolve(conn, name, unit="cells/uL")[0] == count, name
        assert R.canonical_unit_of(pct) == "%"
    # Neko's absolute lymphocytes stay a count; "Lymphocyte %" with a count
    # unit is the count the unit says it is.
    assert R.resolve(conn, "Lymphocytes", unit="x10^9/L")[0] == "lymphocytes_absolute"
    assert R.resolve(conn, "Lymphocyte %", unit="%")[0] == "lymphocyte_percent"
    assert R.resolve(conn, "Lymphocyte %", unit="x10^9/L")[0] == "lymphocytes_absolute"
    # A % on anything else changes nothing.
    assert R.resolve(conn, "Hematocrit", unit="%")[0] == "haematocrit"
    assert R.display_name_of("NEUTROPHILS", "%") == "Neutrophil %"
    assert R.display_name_of("NEUTROPHILS", "cells/uL") == "Neutrophils"


def test_canonicalize_refiles_a_percent_stored_as_a_count():
    conn = _db_with_results()
    conn.executescript("""
        INSERT INTO blood_test_results (id, report_id, biomarker_name, biomarker_category, value, unit, canonical_id)
        VALUES (20, 3, 'NEUTROPHILS', 'Other', 57, '%', 'neutrophils_absolute'),
               (21, 3, 'ABSOLUTE NEUTROPHILS', 'Other', 3477, 'cells/uL', NULL);
    """)
    stats = R.canonicalize_rows(conn)
    r20 = dict(conn.execute("SELECT * FROM blood_test_results WHERE id = 20").fetchone())
    r21 = dict(conn.execute("SELECT * FROM blood_test_results WHERE id = 21").fetchone())
    assert (r20["canonical_id"], r20["biomarker_name"], r20["value"], r20["unit"]) == \
        ("neutrophil_percent", "Neutrophil %", 57, "%"), r20
    assert (r21["canonical_id"], r21["value"], r21["unit"]) == ("neutrophils_absolute", 3.477, "x10^9/L"), r21
    assert stats["differential_refiled"] == 1
    assert R.canonicalize_rows(conn)["differential_refiled"] == 0


def test_us_unit_spellings():
    k = R.unit_key
    assert k("Thousand/uL") == k("x10E3/uL") == k("10^3/µL") == k("Thousand/µL") == "10^3/ul"
    assert k("Million/uL") == k("x10E6/uL") == "10^6/ul"
    assert k("mcg/dL") == k("ug/dL") and k("mcg/L") == k("µg/L")
    assert k("% of total Hgb") == "%"
    assert k("(calc)") == "" and k("ratio (calc)") == "ratio"
    cases = [
        ("white_blood_cell_count", 6.1, "Thousand/uL", 6.1, "x10^9/L"),
        ("platelets", 231, "Thousand/µL", 231, "x10^9/L"),
        ("red_cell_count", 4.92, "Million/uL", 4.92, "x10^12/L"),
        ("neutrophils_absolute", 3477, "cells/uL", 3.477, "x10^9/L"),
        ("monocytes_absolute", 0.5, "x10E3/uL", 0.5, "x10^9/L"),
        ("hba1c", 5.8, "% of total Hgb", 39.89, "mmol/mol"),
        ("egfr", 85, "mL/min/1.73", 85, "mL/min/1.73m^2"),
        ("egfr", 92, "mL/min/1.73m2", 92, "mL/min/1.73m^2"),
        ("egfr", 60, "mL/min/1.73 m2", 60, "mL/min/1.73m^2"),
        ("egfr", 90, "mL/min/{1.73_m2}", 90, "mL/min/1.73m^2"),
        ("esr", 8, "mm/h", 8, "mm/hr"),
        ("cholesterol_hdl_ratio", 5.6, "(calc)", 5.6, "ratio"),
        ("zinc", 100, "ug/dL", 15.3, "umol/L"),
        ("copper", 100, "mcg/dL", 15.7, "umol/L"),
        ("calcium", 5.0, "mEq/L", 2.5, "mmol/L"),
        ("magnesium", 2.0, "mEq/L", 1.0, "mmol/L"),
        ("vitamin_b12", 812, "pg/mL", 599.26, "pmol/L"),
        ("total_t4", 7.8, "ug/dL", 100.39, "nmol/L"),
        ("cortisol", 14.2, "mcg/dL", 391.78, "nmol/L"),
        ("vldl_cholesterol", 29, "mg/dL", 0.75, "mmol/L"),
        ("insulin", 6.2, "uIU/mL", 6.2, "mIU/L"),
        ("insulin", 5.4, "µIU/mL", 5.4, "mIU/L"),
        ("alt", 48, "IU/L", 48, "U/L"),
        ("ferritin", 95, "µg/L", 95, "ug/L"),
    ]
    for cid, v, u, want_v, want_u in cases:
        got_v, got_u = R.to_canonical_units(cid, v, u)
        assert got_u == want_u and abs(got_v - want_v) < 0.01, f"{cid} {v} {u!r} -> {got_v} {got_u!r}"


def test_lp_a_has_no_mass_to_molar_conversion():
    """nmol/L and mg/dL Lp(a) are different measures; no factor joins them."""
    assert "lipoprotein_a" not in R.CONVERSIONS


def test_apo_little_a_is_lp_a_not_apoa1():
    """HUD-122: apo(a) is the protein of Lp(a). "Apolipoprotein (a)" used to
    normalize onto Alderley's ApoA1 spelling and be converted as ApoA1."""
    for name in ("Lp(a)", "LP(A)", "Lp (a)", "Lipoprotein(a)", "Lipoprotein (a)", "Lipoprotein a",
                 "Lipoprotein ( a )", "Apo(a)", "Apo (a)", "Apolipoprotein(a)", "Apolipoprotein (a)",
                 "Apolipoprotein ( a )", "LPA"):
        assert R.canonical_of(name) == "lipoprotein_a", name
        assert R.canonical_of(name, "nmol/L") == "lipoprotein_a", name
        assert R.canonical_of(name, "mg/dL") == "lipoprotein_a_mass", name
    # ApoA1 stays ApoA1, Alderley's "Apolipoprotein A" (g/L) included.
    for name in ("Apolipoprotein A1", "Apolipoprotein A", "ApoA1", "ApoA", "Apo A1",
                 "Apo A-I", "Apolipoprotein A-I", "apolipoprotein a-1"):
        assert R.canonical_of(name) == "apolipoprotein_a1", name
        assert R.canonical_of(name, "g/L") == "apolipoprotein_a1", name
        assert R.canonical_of(name, "mg/dL") == "apolipoprotein_a1", name
    # ApoA1 is never printed in nmol/L: an "ApoA" in nmol/L is Lp(a).
    assert R.canonical_of("Apolipoprotein A", "nmol/L") == "lipoprotein_a"
    assert R.canonical_of("ApoB:ApoA Ratio") == "apob_apoa1_ratio"


def test_lp_a_units_are_kept_never_crossed():
    """nmol/L stays nmol/L, mg/dL stays mg/dL; mass spellings join mg/dL."""
    assert R.to_canonical_units("lipoprotein_a", 75.0, "nmol/L") == (75.0, "nmol/L")
    assert R.to_canonical_units("lipoprotein_a_mass", 30.0, "mg/dL") == (30.0, "mg/dL")
    assert R.to_canonical_units("lipoprotein_a_mass", 300.0, "mg/L") == (30.0, "mg/dL")
    assert R.to_canonical_units("lipoprotein_a_mass", 0.3, "g/L") == (30.0, "mg/dL")
    # A molar value is never turned into a mass, nor the reverse.
    assert not R.can_convert("lipoprotein_a", "mg/dL")
    assert not R.can_convert("lipoprotein_a_mass", "nmol/L")
    assert "lipoprotein_a" not in R.CONVERSIONS
    assert all(R.unit_key(u) != "nmol/l" for u in R.CONVERSIONS["lipoprotein_a_mass"])
    assert R.LIPOPROTEIN_A_IDS <= R.ALWAYS_AMBIGUOUS
    # Two series, two names: /trends groups by name.
    assert R.display_name_for_id("lipoprotein_a") != R.display_name_for_id("lipoprotein_a_mass")
    for cid in R.LIPOPROTEIN_A_IDS:
        assert R.canonical_of(R.display_name_for_id(cid)) == cid, cid


def test_resolve_little_a_against_the_alias_table():
    """The database path agrees, and a new spelling of apo(a) is learned as
    Lp(a) even though it normalizes onto ApoA1's "apolipoprotein a"."""
    conn = _db(); R.seed(conn)
    assert R.resolve(conn, "Apolipoprotein ( a )", unit="nmol/L")[0] == "lipoprotein_a"
    assert R.resolve(conn, "Apolipoprotein ( a )", unit="mg/dL")[0] == "lipoprotein_a_mass"
    learned = conn.execute("SELECT canonical_id FROM biomarker_aliases WHERE raw_name = ?",
                           ("apolipoprotein ( a )",)).fetchone()
    assert learned["canonical_id"] == "lipoprotein_a"
    assert R.resolve(conn, "Lp(a)", unit="nmol/L")[0] == "lipoprotein_a"
    assert R.resolve(conn, "Apolipoprotein A", unit="g/L") == ("apolipoprotein_a1", "exact")
    assert R.resolve(conn, "Apolipoprotein-A", unit="g/L")[0] == "apolipoprotein_a1"
    # A learned apo(a) alias is never the normalized match for bare "Apo A".
    assert R.resolve(conn, "Apo (a)", unit="nmol/L")[0] == "lipoprotein_a"
    assert R.resolve(conn, "APO-A", unit="g/L")[0] == "apolipoprotein_a1"
    assert R.canonical_of("Apo A") == R.canonical_of("APO-A") == "apolipoprotein_a1"


def test_lp_a_only_at_the_start_and_not_its_cholesterol():
    """Physician review of HUD-122: a name that mentions Lp(a) later on is
    not Lp(a), and Lp(a) cholesterol is a different measurement."""
    for name in ("LDL cholesterol (corrected for Lp(a))", "LDL-C (Lp(a)-corrected)",
                 "Lp(a) cholesterol", "Lp(a)-C", "Lp(a) C", "Lp(a)-cholesterol",
                 "Lipoprotein(a) cholesterol"):
        assert R.canonical_of(name) not in R.LIPOPROTEIN_A_IDS, name
        assert R.canonical_of(name, "mg/dL") not in R.LIPOPROTEIN_A_IDS, name
    assert R.canonical_of("LDL cholesterol (corrected for Lp(a))") != "lipoprotein_a"
    conn = _db(); R.seed(conn)
    for name in ("LDL cholesterol (corrected for Lp(a))", "Lp(a) cholesterol", "Lp(a)-C"):
        assert R.resolve(conn, name, unit="mg/dL")[0] not in R.LIPOPROTEIN_A_IDS, name
    assert R.canonical_of("Lp(a) mass") == "lipoprotein_a_mass"
    assert R.canonical_of("Lp(a) 50") == "lipoprotein_a"


def test_apo_little_a_wins_over_a_manual_alias():
    """A manual alias filing apo(a) as ApoA1 (an approval made under the old
    mapping) never decides: the printed "(a)" does."""
    conn = _db(); R.seed(conn)
    R.approve(conn, "Apolipoprotein (a)", "apolipoprotein_a1")
    assert R.resolve(conn, "Apolipoprotein (a)", unit="nmol/L")[0] == "lipoprotein_a"
    assert R.resolve(conn, "Apolipoprotein (a)", unit="mg/dL")[0] == "lipoprotein_a_mass"


def test_every_us_fixture_row_resolves_and_converts():
    """Every numeric row of the US corpus, by its printed name and unit,
    lands on an analyte in its canonical unit, apart from the analytes the
    registry deliberately doesn't carry yet."""
    import glob
    import json
    not_carried = {"Lipoprotein (a)", "Omega-3 Total", "Lead (Venous)", "Mercury, Blood",
                   "T3 Uptake", "Free Thyroxine Index"}
    here = os.path.dirname(os.path.abspath(__file__))
    fixtures = os.path.join(here, "..", "..", "pipeline", "fixtures", "blood", "*.expected.json")
    files = [f for f in sorted(glob.glob(fixtures)) if "unknown_" not in f]
    assert files, "no fixtures found"
    for f in files:
        for b in json.load(open(f))["biomarkers"]:
            if b["value"] is None or b["name"] in not_carried:
                continue
            cid = R.canonical_of(b["name"], b["unit"])
            assert cid, f"{os.path.basename(f)}: {b['name']!r} unmapped"
            _, unit = R.to_canonical_units(cid, b["value"], b["unit"])
            assert unit == R.canonical_unit_of(cid), f"{b['name']!r} {b['unit']!r} -> {unit!r}"


def test_urea_in_mg_dl_converts_by_printed_name():
    """BUN in mg/dL is nitrogen (x0.357); plain urea in mg/dL is urea (x0.1665)."""
    for name in ("BUN", "Urea Nitrogen (BUN)", "Blood Urea Nitrogen", "Urea Nitrogen, Serum"):
        v, u = R.to_canonical_units("urea", 14.0, "mg/dL", name=name)
        assert u == "mmol/L" and abs(v - 4.998) < 0.01, (name, v)
    for name in ("Urea", "Serum Urea", "Urea, Serum", "Harnstoff Urea"):
        v, u = R.to_canonical_units("urea", 30.0, "mg/dL", name=name)
        assert u == "mmol/L" and abs(v - 4.995) < 0.01, (name, v)
    # mmol/L passes through whatever the name; no name keeps the BUN factor.
    assert R.to_canonical_units("urea", 7.5, "mmol/L", name="Blood Urea Nitrogen") == (7.5, "mmol/L")
    assert abs(R.to_canonical_units("urea", 14.0, "mg/dL")[0] - 4.998) < 0.01
    assert R.can_convert("urea", "mg/dL", "Urea")


def test_canonicalize_converts_plain_urea_at_the_urea_factor():
    conn = _db_with_results()
    conn.execute("INSERT INTO blood_test_results (id, report_id, biomarker_name, value, unit, canonical_id) "
                 "VALUES (50, 3, 'Urea', 30.0, 'mg/dL', 'urea')")
    conn.commit()
    R.canonicalize_rows(conn)
    r = dict(conn.execute("SELECT * FROM blood_test_results WHERE id = 50").fetchone())
    assert r["unit"] == "mmol/L" and abs(r["value"] - 4.995) < 0.01, r
    bun = dict(conn.execute("SELECT * FROM blood_test_results WHERE id = 7").fetchone())
    assert abs(bun["value"] - 4.998) < 0.01, bun


def test_canonicalize_converts_the_range_with_the_value():
    """HUD-28: a reconverted value takes its reference bounds with it, by the
    same conversion; the flag is the lab's and stays."""
    conn = _db()
    conn.executescript("""
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER, biomarker_name TEXT,
            biomarker_category TEXT, value REAL, unit TEXT, reference_low REAL, reference_high REAL,
            flag TEXT, canonical_id TEXT, assay TEXT, sample_condition TEXT,
            original_name TEXT, original_unit TEXT, original_value REAL);
        -- never converted: US glucose in mg/dL, printed range and the lab's flag
        INSERT INTO blood_test_results (id, biomarker_name, value, unit, reference_low, reference_high,
            flag, canonical_id) VALUES (1, 'Glucose', 104, 'mg/dL', 65, 99, 'H', 'glucose');
        -- converted once as BUN (x0.357), range with it; it is plain urea on
        -- the urea scale (range high 45), so x0.1665
        INSERT INTO blood_test_results (id, biomarker_name, value, unit, reference_low, reference_high,
            flag, canonical_id, original_name, original_unit, original_value)
            VALUES (2, 'Urea', 10.71, 'mmol/L', 5.355, 16.065, NULL, 'urea', 'Urea', 'mg/dL', 30.0);
        -- plain "Urea" never converted, BUN-scale range: BUN
        INSERT INTO blood_test_results (id, biomarker_name, value, unit, reference_low, reference_high,
            flag, canonical_id) VALUES (3, 'Urea', 14, 'mg/dL', 6, 20, NULL, 'urea');
        -- already canonical: nothing moves
        INSERT INTO blood_test_results (id, biomarker_name, value, unit, reference_low, reference_high,
            flag, canonical_id) VALUES (4, 'Sodium', 140, 'mmol/L', 135, 145, NULL, 'sodium');
    """)
    stats = R.canonicalize_rows(conn)
    rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM blood_test_results")}
    g = rows[1]
    assert g["unit"] == "mmol/L" and abs(g["value"] - 5.772) < 0.01, g
    assert abs(g["reference_low"] - 3.6075) < 0.001 and abs(g["reference_high"] - 5.4945) < 0.001, g
    assert g["flag"] == "H", "the lab's flag stays"
    u = rows[2]
    assert abs(u["value"] - 4.995) < 0.01, u
    assert abs(u["reference_low"] - 2.4975) < 0.001 and abs(u["reference_high"] - 7.4925) < 0.001, u
    b = rows[3]
    assert abs(b["value"] - 4.998) < 0.01, b
    assert abs(b["reference_low"] - 2.142) < 0.001 and abs(b["reference_high"] - 7.14) < 0.001, b
    assert (rows[4]["reference_low"], rows[4]["reference_high"]) == (135, 145)
    assert stats["converted"] == 3, stats
    assert stats["converted_by_canonical_id"] == {"glucose": 1, "urea": 2}, stats
    again = R.canonicalize_rows(conn)
    assert again["converted"] == 0 and again["converted_by_canonical_id"] == {}, again
    after = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM blood_test_results")}
    assert after == rows, "a second run moves nothing"


def test_canonicalize_leaves_an_inferred_unit_row_alone():
    """A row printed with no unit, converted from a unit read off its range
    (m162 unit_inferred): the unit isn't stored, so value and unit must not be
    recomputed from original_value, and original_unit stays None."""
    conn = _db_with_results()
    conn.execute("ALTER TABLE blood_test_results ADD COLUMN unit_inferred BOOLEAN")
    conn.execute("INSERT INTO blood_test_results (id, report_id, biomarker_name, value, unit, canonical_id, "
                 "original_name, original_unit, original_value, unit_inferred) "
                 "VALUES (60, 3, 'Vitamin D', 74.88, 'nmol/L', 'vitamin_d', 'Vitamin D', NULL, 30.0, 1)")
    conn.commit()
    R.canonicalize_rows(conn)
    R.canonicalize_rows(conn)
    r = dict(conn.execute("SELECT * FROM blood_test_results WHERE id = 60").fetchone())
    assert (r["value"], r["unit"], r["original_unit"], r["original_value"]) == (74.88, "nmol/L", None, 30.0), r


def test_tpo_and_percent_spellings():
    for u in ("kIU/L", "kU/L", "IU/mL", "iu/ml"):
        assert R.to_canonical_units("tpo_antibodies", 12.0, u) == (12.0, "IU/mL"), u
    assert R.unit_key("percent") == "%" and R.unit_key("Percent") == "%"
    assert R.to_canonical_units("rdw", 13.0, "percent") == (13.0, "%")
    # kU/L is not U/L: an ALT in kU/L is not silently read as U/L.
    assert not R.can_convert("alt", "kU/L")


def test_insulin_is_always_ambiguous():
    assert "insulin" in R.ALWAYS_AMBIGUOUS and "insulin" not in R.CONVERSIONS


def test_random_glucose_spellings_are_tagged():
    for n in ("Glucose (Random)", "Random Glucose", "Glucose, Random", "Glucose Random"):
        assert R.sample_condition_of(n) == "random", n
        assert R.canonical_of(n) == "glucose", n
    for n in ("Glucose (Non-Fasting)", "Non-Fasting Glucose", "Glucose, Non Fasting",
              "Glucose Non-Fasting", "Non-fasting glucose", "GLUCOSE, NON-FASTING"):
        assert R.sample_condition_of(n) == "non_fasting", n
        assert R.canonical_of(n) == "glucose", n
    assert R.sample_condition_of("Glucose, not fasting") == "non_fasting"


def test_fasting_spellings_are_tagged():
    for n in ("Glucose, Fasting", "Fasting Glucose", "Glucose (Fasting)", "GLUCOSE FASTING",
              "Insulin, Fasting"):
        assert R.sample_condition_of(n) == "fasting", n
    # No state named, or a name about the fast itself, is no sample state.
    for n in ("Glucose", "Fasting", "Hours Fasting", "Fasting Status", "", None):
        assert R.sample_condition_of(n) is None, n


def test_post_load_glucose_is_never_fasting():
    """HUD-81: a draw after a glucose load or a meal is 'post_load'."""
    for n in ("Glucose 2hr Post Fasting", "Glucose, 2 Hour", "Glucose 2-hour", "2 Hr Glucose",
              "Glucose, Postprandial", "Post-Prandial Glucose", "Post Prandial Glucose",
              "Glucose PP", "OGTT 120 min", "Glucose 120 min", "GTT, 2 Hour", "Glucose Tolerance, 1 hr",
              "Glucose, 1 Hour (Gestational)", "Insulin 2 h Post Load", "Glucose, Post Glucose Load"):
        assert R.sample_condition_of(n) == "post_load", (n, R.sample_condition_of(n))
    # An OGTT's fasting draw is fasting; no time and no "post".
    for n in ("Glucose, Fasting (OGTT)", "GTT Fasting", "Fasting Glucose"):
        assert R.sample_condition_of(n) == "fasting", (n, R.sample_condition_of(n))
    # About the patient or the fast, not a sample.
    for n in ("Patient Fasting", "Fasting Patient", "Hours Fasting", "Glucose, Fasting 12 hr"):
        assert R.sample_condition_of(n) is None, (n, R.sample_condition_of(n))
    # A time on an analyte that isn't about glucose is no load.
    for n in ("ESR 1 hr", "Sed Rate, 1 Hour", "Pancreatic Polypeptide (PP)", "Cortisol 30 min"):
        assert R.sample_condition_of(n) is None, (n, R.sample_condition_of(n))
    assert R.sample_condition_of("Glucose, Random") == "random"
    assert R.sample_condition_of("Glucose Non-Fasting") == "non_fasting"
    # The load test's fasting draw (physician review).
    for n in ("Glucose 0 hr GTT", "Glucose, Baseline (OGTT)", "OGTT 0 min", "Glucose Pre GTT"):
        assert R.sample_condition_of(n) == "fasting", (n, R.sample_condition_of(n))
    # Only C-peptide, not any peptide.
    assert R.sample_condition_of("C-Peptide 2 hr") == "post_load"
    assert R.sample_condition_of("BNP peptide 1 hr") is None
    # "Post Fasting Glucose" doesn't say after what: no state, never fasting.
    assert R.sample_condition_of("Post Fasting Glucose") is None


def test_physician_review_aliases():
    """HUD-28: each maps to an analyte already here and the same measurement."""
    expect = {
        "C-Reactive Protein, Quant": "c_reactive_protein",
        "CRP, Quantitative": "c_reactive_protein",
        "Folate, RBC": "red_cell_folate",
        "Insulin, Fasting": "insulin",
        "LDL (calc.)": "ldl_cholesterol",
        "PSA, total": "psa",
        "Vit. D (25-OH)": "vitamin_d",
        "Testosterone, Free": "free_testosterone",
    }
    conn = _db()
    for name, cid in expect.items():
        assert R.canonical_of(name) == cid, (name, R.canonical_of(name))
        assert R.resolve(conn, name)[0] == cid, name
    # Standard CRP, never hs.
    assert R.assay_of("C-Reactive Protein, Quant") == "standard"
    assert R.assay_of("CRP, Quantitative") == "standard"
    # Not the total: free testosterone is its own analyte, and ionized
    # calcium has none, so it stays unmapped.
    assert R.canonical_of("Testosterone, Free") != "testosterone"
    assert R.canonical_of("Calcium, Ionized") is None
    assert R.resolve(conn, "Calcium, Ionized") == (None, None)
    assert R.canonical_of("Calcium, Ionized") != "calcium"


def test_plain_urea_with_a_bun_range_is_bun():
    """A plain "Urea" in mg/dL whose printed range ends at or below 30 is BUN
    (x0.357); a urea range (about 15-45) keeps the urea factor (x0.1665)."""
    v, u = R.to_canonical_units("urea", 14.0, "mg/dL", name="Urea", range_high=20.0)
    assert u == "mmol/L" and abs(v - 4.998) < 0.01, v
    v, _ = R.to_canonical_units("urea", 14.0, "mg/dL", name="Urea", range_high=30.0)
    assert abs(v - 4.998) < 0.01, "30 is still the BUN scale"
    v, _ = R.to_canonical_units("urea", 30.0, "mg/dL", name="Urea", range_high=45.0)
    assert abs(v - 4.995) < 0.01, v
    v, _ = R.to_canonical_units("urea", 30.0, "mg/dL", name="Urea")
    assert abs(v - 4.995) < 0.01, "no range: the name decides"
    # The name saying nitrogen wins whatever the range.
    v, _ = R.to_canonical_units("urea", 14.0, "mg/dL", name="BUN", range_high=45.0)
    assert abs(v - 4.998) < 0.01, v
    # mmol/L is untouched by either rule.
    assert R.to_canonical_units("urea", 5.0, "mmol/L", name="Urea", range_high=7.8) == (5.0, "mmol/L")


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t(); print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
