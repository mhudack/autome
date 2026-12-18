"""Canonical biomarker registry + alias resolution (#71).

Different labs report the same analyte under different names (CRP vs hs-CRP,
WBC vs White Cell Count, ...), splitting histories. This resolves every
reported name to a canonical analyte at ingest, preserving the raw name.

Tiered matching (no silent fuzzy merges):
  1. exact alias  -> auto-assign
  2. normalized   -> auto-assign (lowercase, strip punctuation/space)
  3. no match     -> review queue (a human approves, which writes a manual alias)
"""

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

# canonical_id -> (display_name, loinc_code|None, canonical_unit|None, category)
#
# Canonical IDs unify alternate spellings across lab reports.
REGISTRY = {
    # Lipids
    "total_cholesterol": ("Total Cholesterol", "2093-3", "mmol/L", "Lipids"),
    "hdl_cholesterol": ("HDL Cholesterol", "2085-9", "mmol/L", "Lipids"),
    "ldl_cholesterol": ("LDL Cholesterol", "13457-7", "mmol/L", "Lipids"),
    "non_hdl_cholesterol": ("Non-HDL Cholesterol", "43396-1", "mmol/L", "Lipids"),
    "triglycerides": ("Triglycerides", "2571-8", "mmol/L", "Lipids"),
    "cholesterol_hdl_ratio": ("Cholesterol:HDL ratio", "9830-1", "ratio", "Lipids"),
    "apolipoprotein_a1": ("Apolipoprotein A1", "1869-7", "g/L", "Lipids"),
    "apolipoprotein_b": ("Apolipoprotein B", "1884-6", "g/L", "Lipids"),
    "apob_apoa1_ratio": ("ApoB:ApoA1 ratio", None, "ratio", "Lipids"),
    # Lp(a) is printed as a particle count (nmol/L) or a mass (mg/dL). No
    # factor joins the two (the mass depends on the apo(a) isoform size), so
    # they are two series, each kept in its own unit and never converted
    # into the other. for_unit picks one by the printed unit.
    "lipoprotein_a": ("Lipoprotein(a)", "43583-4", "nmol/L", "Lipids"),
    "lipoprotein_a_mass": ("Lipoprotein(a) mass", "10835-7", "mg/dL", "Lipids"),
    "vldl_cholesterol": ("VLDL Cholesterol", "13458-5", "mmol/L", "Lipids"),

    # Liver
    "alt": ("ALT", "1742-6", "U/L", "Liver"),
    "ast": ("AST", "1920-8", "U/L", "Liver"),
    "ggt": ("GGT", "2324-2", "U/L", "Liver"),
    "alkaline_phosphatase": ("Alkaline phosphatase", "6768-6", "U/L", "Liver"),
    "bilirubin": ("Bilirubin", "1975-2", "umol/L", "Liver"),
    "albumin": ("Albumin", "1751-7", "g/L", "Liver"),
    "total_protein": ("Total Protein", "2885-2", "g/L", "Liver"),
    "globulin": ("Globulin", "2336-6", "g/L", "Liver"),
    "albumin_globulin_ratio": ("Albumin:Globulin ratio", "1759-0", "ratio", "Liver"),

    # Kidney
    "creatinine": ("Creatinine", "2160-0", "umol/L", "Kidney"),
    "urea": ("Urea", "3094-0", "mmol/L", "Kidney"),
    "egfr": ("eGFR", "33914-3", "mL/min/1.73m^2", "Kidney"),
    "uric_acid": ("Uric Acid", "3084-1", "umol/L", "Kidney"),
    "bun_creatinine_ratio": ("BUN:Creatinine ratio", "3097-3", "ratio", "Kidney"),

    # Metabolic
    "glucose": ("Glucose", "2345-7", "mmol/L", "Metabolic"),
    "hba1c": ("HbA1c", "4548-4", "mmol/mol", "Metabolic"),
    # mIU/L is uIU/mL (EQUIVALENT_UNITS). UK labs often report pmol/L; that
    # factor is assay-dependent (6.0 or 6.945), so it is not written down.
    "insulin": ("Insulin", "20448-7", "mIU/L", "Metabolic"),
    "homocysteine": ("Homocysteine", "13965-9", "umol/L", "Metabolic"),

    # Thyroid
    "tsh": ("TSH", "3016-3", "mIU/L", "Thyroid"),
    "free_t4": ("Free T4", "3024-7", "pmol/L", "Thyroid"),
    "free_t3": ("Free T3", "3051-0", "pmol/L", "Thyroid"),
    "total_t4": ("Total T4", "3026-2", "nmol/L", "Thyroid"),
    "tpo_antibodies": ("TPO antibodies", "8099-4", "IU/mL", "Thyroid"),

    # Hormones
    "testosterone": ("Testosterone", "2986-8", "nmol/L", "Hormones"),
    "free_testosterone": ("Free Testosterone", "2991-8", "nmol/L", "Hormones"),
    "shbg": ("SHBG", "13967-5", "nmol/L", "Hormones"),
    "free_androgen_index": ("Free Androgen Index", None, "ratio", "Hormones"),
    "psa": ("PSA", "2857-1", "ug/L", "Hormones"),
    "cortisol": ("Cortisol", "2143-6", "nmol/L", "Hormones"),

    # Hematology
    "haemoglobin": ("Hemoglobin", "718-7", "g/L", "Hematology"),
    "haematocrit": ("Hematocrit", "4544-3", "L/L", "Hematology"),
    "white_blood_cell_count": ("White blood cell count", "6690-2", "x10^9/L", "Hematology"),
    "red_cell_count": ("Red Cell Count", "789-8", "x10^12/L", "Hematology"),
    "platelets": ("Platelets", "777-3", "x10^9/L", "Hematology"),
    "mcv": ("Mean corpuscular volume", "787-2", "fL", "Hematology"),
    "mch": ("Mean corpuscular hemoglobin", "785-6", "pg", "Hematology"),
    "mchc": ("Mean corpuscular Hb concentration", "786-4", "g/L", "Hematology"),
    "mpv": ("Mean platelet volume", "32623-1", "fL", "Hematology"),
    "rdw": ("Red cell distribution width", "788-0", "%", "Hematology"),
    "esr": ("ESR", "30341-2", "mm/hr", "Hematology"),
    # Absolute counts and percentages are DIFFERENT measurements — see the
    # note on normalize(). Neko reports absolute; keep them apart.
    "neutrophils_absolute": ("Neutrophils", "751-8", "x10^9/L", "Hematology"),
    "lymphocytes_absolute": ("Lymphocytes", "731-0", "x10^9/L", "Hematology"),
    "eosinophils_absolute": ("Eosinophils", "711-2", "x10^9/L", "Hematology"),
    "basophils_absolute": ("Basophils", "704-7", "x10^9/L", "Hematology"),
    "monocytes_absolute": ("Monocytes", "742-7", "x10^9/L", "Hematology"),
    "immature_granulocytes_absolute": ("Immature granulocytes", "51584-1", "x10^9/L", "Hematology"),
    # The differential as percentages of the white count. US reports print
    # both, under the same plain name ("NEUTROPHILS 57 %" beside "ABSOLUTE
    # NEUTROPHILS 3477 cells/uL"); the unit decides which one a row is
    # (see for_unit()).
    "neutrophil_percent": ("Neutrophil %", "770-8", "%", "Hematology"),
    "lymphocyte_percent": ("Lymphocyte %", "736-9", "%", "Hematology"),
    "monocyte_percent": ("Monocyte %", "5905-5", "%", "Hematology"),
    "eosinophil_percent": ("Eosinophil %", "713-8", "%", "Hematology"),
    "basophil_percent": ("Basophil %", "706-2", "%", "Hematology"),
    "immature_granulocyte_percent": ("Immature granulocyte %", "71695-1", "%", "Hematology"),

    # Iron studies
    "ferritin": ("Ferritin", "2276-4", "ug/L", "Iron"),
    "iron": ("Iron", "2498-4", "umol/L", "Iron"),
    "tibc": ("TIBC", "2500-7", "umol/L", "Iron"),
    "uibc": ("UIBC", "22753-8", "umol/L", "Iron"),
    "transferrin_saturation": ("Transferrin Saturation", "2502-3", "%", "Iron"),

    # Vitamins and minerals
    "vitamin_d": ("Vitamin D", "14635-7", "nmol/L", "Vitamins"),
    # Total B12 (cobalamin) and active B12 (holotranscobalamin) are different
    # assays with different ranges; they do not share a series.
    "vitamin_b12": ("Vitamin B12", "2132-9", "pmol/L", "Vitamins"),
    "vitamin_b12_active": ("Vitamin B12 (Active)", "72576-2", "pmol/L", "Vitamins"),
    "folate_serum": ("Folate", "2284-8", "nmol/L", "Vitamins"),
    "red_cell_folate": ("Red Cell Folate", "2286-3", "nmol/L", "Vitamins"),
    "magnesium": ("Magnesium", "2601-3", "mmol/L", "Minerals"),
    "zinc": ("Zinc", "5763-8", "umol/L", "Minerals"),
    "copper": ("Copper", "2170-9", "umol/L", "Minerals"),
    "calcium": ("Calcium", "17861-6", "mmol/L", "Minerals"),
    "calcium_corrected": ("Calcium (Corrected)", "29265-6", "mmol/L", "Minerals"),
    "phosphate": ("Phosphate", "2777-1", "mmol/L", "Minerals"),
    "sodium": ("Sodium", "2951-2", "mmol/L", "Electrolytes"),
    "potassium": ("Potassium", "2823-3", "mmol/L", "Electrolytes"),
    "chloride": ("Chloride", "2075-0", "mmol/L", "Electrolytes"),
    "bicarbonate": ("Bicarbonate", "1963-8", "mmol/L", "Electrolytes"),
    "anion_gap": ("Anion Gap", "33037-3", "mmol/L", "Electrolytes"),

    # Inflammation / muscle. hs-CRP is a different assay with a lower
    # detection limit and is NOT the same analyte as standard CRP.
    "c_reactive_protein": ("CRP", "1988-5", "mg/L", "Inflammation"),
    "hs_crp": ("hs-CRP", "30522-7", "mg/L", "Inflammation"),

    # Physical measurements that arrive on lab-style reports (Neko Health's
    # body scan, a CT report). Not analytes, but they are series the same
    # way, and the prior-vs-phenotype map reads IOP and the calcium score.
    "systolic_bp": ("Systolic blood pressure", "8480-6", "mmHg", "Heart & circulation"),
    "diastolic_bp": ("Diastolic blood pressure", "8462-4", "mmHg", "Heart & circulation"),
    "heart_rate": ("Heart rate", "8867-4", "bpm", "Heart & circulation"),
    "blood_oxygen": ("Blood oxygen", "59408-5", "%", "Heart & circulation"),
    "ankle_brachial_index": ("Ankle-brachial index", "41979-6", "ratio", "Heart & circulation"),
    "ankle_pressure": ("Ankle pressure", None, "mmHg", "Heart & circulation"),
    "heart_age": ("Heart age", None, "years", "Heart & circulation"),
    "coronary_artery_calcium": ("Coronary calcium score", "97555-1", "Agatston", "Heart & circulation"),
    "ecg_conduction_time": ("Conduction time (PR interval)", "8625-6", "ms", "ECG"),
    "ecg_ventricular_contraction": ("Ventricular contraction (QRS duration)", "8633-0", "ms", "ECG"),
    "ecg_contract_and_reset_time": ("Contract and reset time (QT interval)", "8634-8", "ms", "ECG"),
    "intraocular_pressure": ("Eye pressure", "79893-4", "mmHg", "Eyes"),
    "bmi": ("BMI", "39156-5", "kg/m2", "Body"),
    "grip_strength": ("Grip strength", None, "kg", "Body"),
    "creatine_kinase": ("Creatine Kinase", "2157-6", "U/L", "Muscle"),
}

# raw reported name -> canonical_id (seed aliases). Keys matched case-insensitively.
SEED_ALIASES = {
    # Inflammation
    "non-hdl": "non_hdl_cholesterol", "non hdl": "non_hdl_cholesterol",
    # Neko Health measurement names; the ECG ones are Neko's plain-language
    # labels for the PR interval, QRS duration and QT interval.
    "systolic blood pressure": "systolic_bp", "diastolic blood pressure": "diastolic_bp",
    "heart rate": "heart_rate", "blood oxygen": "blood_oxygen", "abi": "ankle_brachial_index",
    "ankle-brachial index": "ankle_brachial_index", "ankle pressure": "ankle_pressure",
    "heart age": "heart_age", "coronary calcium score": "coronary_artery_calcium",
    "cac score": "coronary_artery_calcium", "agatston score": "coronary_artery_calcium",
    "conduction time": "ecg_conduction_time", "pr interval": "ecg_conduction_time",
    "ventricular contraction": "ecg_ventricular_contraction", "qrs duration": "ecg_ventricular_contraction",
    "contract and reset time": "ecg_contract_and_reset_time", "qt interval": "ecg_contract_and_reset_time",
    "eye pressure": "intraocular_pressure", "intraocular pressure": "intraocular_pressure", "iop": "intraocular_pressure",
    "bmi": "bmi", "body mass index": "bmi", "grip strength": "grip_strength",
    "c-reactive protein": "c_reactive_protein", "crp": "c_reactive_protein",
    "hs-crp": "hs_crp", "hscrp": "hs_crp", "hs crp": "hs_crp",
    "high-sensitivity crp": "hs_crp", "high sensitivity crp": "hs_crp",
    "high-sensitivity c-reactive protein": "hs_crp", "c-reactive protein (high sensitivity)": "hs_crp",

    # Lipids
    "total cholesterol": "total_cholesterol", "cholesterol": "total_cholesterol",
    "serum cholesterol": "total_cholesterol",
    "hdl cholesterol": "hdl_cholesterol", "hdl": "hdl_cholesterol",
    "ldl cholesterol": "ldl_cholesterol", "ldl": "ldl_cholesterol",
    "non-hdl cholesterol": "non_hdl_cholesterol", "non hdl cholesterol": "non_hdl_cholesterol",
    "triglycerides": "triglycerides", "trigs": "triglycerides",
    # Alderley writes "TC: HDL ratio"; it wrote "Cholesterol:HDL Ratio" before.
    "cholesterol:hdl ratio": "cholesterol_hdl_ratio", "tc: hdl ratio": "cholesterol_hdl_ratio",
    "tc:hdl ratio": "cholesterol_hdl_ratio", "chol:hdl ratio": "cholesterol_hdl_ratio",
    "total cholesterol:hdl ratio": "cholesterol_hdl_ratio",
    # "Apolipoprotein A" and "ApoA" stay on ApoA1: Alderley prints ApoA1 that
    # way (g/L, range 0.95-1.86, beside "ApoB:ApoA Ratio"). The "(a)" with
    # parentheses is apo(a), the protein of Lp(a): see _LITTLE_A.
    "apolipoprotein a1": "apolipoprotein_a1", "apolipoprotein a": "apolipoprotein_a1",
    "apoa1": "apolipoprotein_a1", "apo a1": "apolipoprotein_a1", "apoa": "apolipoprotein_a1",
    "apo a": "apolipoprotein_a1", "apo a-i": "apolipoprotein_a1", "apolipoprotein a-i": "apolipoprotein_a1",
    "apolipoprotein a-1": "apolipoprotein_a1", "apo a-1": "apolipoprotein_a1",
    "lipoprotein(a)": "lipoprotein_a", "lipoprotein (a)": "lipoprotein_a",
    "lipoprotein a": "lipoprotein_a", "lp(a)": "lipoprotein_a", "lp (a)": "lipoprotein_a",
    "lpa": "lipoprotein_a", "apolipoprotein(a)": "lipoprotein_a",
    "apolipoprotein (a)": "lipoprotein_a", "apo(a)": "lipoprotein_a", "apo (a)": "lipoprotein_a",
    "lipoprotein(a) mass": "lipoprotein_a_mass", "lp(a) mass": "lipoprotein_a_mass",
    "apolipoprotein b": "apolipoprotein_b", "apob": "apolipoprotein_b", "apo b": "apolipoprotein_b",
    "apob:apoa ratio": "apob_apoa1_ratio", "apolipoprotein b:a1 ratio": "apob_apoa1_ratio",
    "apob:apoa1 ratio": "apob_apoa1_ratio", "apob/apoa1": "apob_apoa1_ratio",

    # Liver
    "alt": "alt", "alanine aminotransferase": "alt", "alanine transaminase": "alt", "sgpt": "alt",
    "ast": "ast", "aspartate aminotransferase": "ast", "sgot": "ast",
    # "Y-Glutamyl Transferase" is the PDF's gamma losing its glyph.
    "ggt": "ggt", "gamma gt": "ggt", "gamma-glutamyl transferase": "ggt",
    "gamma glutamyl transferase": "ggt", "y-glutamyl transferase": "ggt",
    "\u03b3-glutamyl transferase": "ggt",
    "alp": "alkaline_phosphatase", "alkaline phosphatase": "alkaline_phosphatase",
    "bilirubin": "bilirubin", "total bilirubin": "bilirubin",
    "albumin": "albumin", "total protein": "total_protein", "globulin": "globulin",

    # Kidney. Alderley labels its urea test "Blood Urea Nitrogen" but reports
    # urea in mmol/L on the UK reference range (2.8-8.1), not nitrogen — the
    # 7.5 sits in that range, and a true BUN in mmol/L would be about half it.
    "creatinine": "creatinine",
    "urea": "urea", "blood urea nitrogen": "urea", "bun": "urea", "urea nitrogen": "urea",
    "egfr": "egfr", "estimated glomerular filtration rate": "egfr", "gfr": "egfr",
    "uric acid": "uric_acid", "urate": "uric_acid",

    # Metabolic
    "glucose": "glucose", "glucose (random)": "glucose", "glucose (fasting)": "glucose",
    "random glucose": "glucose", "fasting glucose": "glucose",
    "glucose (non-fasting)": "glucose", "non-fasting glucose": "glucose",
    "glucose, non-fasting": "glucose", "glucose, random": "glucose",
    "hba1c": "hba1c", "haemoglobin a1c": "hba1c", "hemoglobin a1c": "hba1c",
    "glycated haemoglobin": "hba1c",

    # Thyroid
    "tsh": "tsh", "thyroid-stimulating hormone": "tsh", "thyroid stimulating hormone": "tsh",
    "thyrotropin": "tsh",
    "free t4": "free_t4", "ft4": "free_t4", "free thyroxine": "free_t4",
    "free t3": "free_t3", "ft3": "free_t3", "free triiodothyronine": "free_t3",

    # Hormones
    "testosterone": "testosterone", "total testosterone": "testosterone",
    "free testosterone": "free_testosterone",
    "shbg": "shbg", "sex hormone-binding globulin": "shbg",
    "sex hormone binding globulin": "shbg",
    "free androgen index": "free_androgen_index", "fai": "free_androgen_index",
    "psa": "psa", "prostate specific antigen": "psa",

    # Hematology
    "haemoglobin": "haemoglobin", "hemoglobin": "haemoglobin", "hb": "haemoglobin",
    "haematocrit": "haematocrit", "hematocrit": "haematocrit", "hct": "haematocrit",
    "white blood cell count": "white_blood_cell_count", "wbc": "white_blood_cell_count",
    "white cell count": "white_blood_cell_count", "leukocytes": "white_blood_cell_count",
    "white blood cells": "white_blood_cell_count",
    "red cell count": "red_cell_count", "rbc": "red_cell_count",
    "red blood cell count": "red_cell_count",
    "platelets": "platelets", "platelet count": "platelets",
    "mcv": "mcv", "mch": "mch", "mchc": "mchc", "mpv": "mpv", "rdw": "rdw",
    "esr": "esr",
    "neutrophils": "neutrophils_absolute", "lymphocytes": "lymphocytes_absolute",
    "eosinophils": "eosinophils_absolute", "basophils": "basophils_absolute",
    "lymphocyte %": "lymphocyte_percent", "lymphocytes %": "lymphocyte_percent",

    # Iron
    "ferritin": "ferritin", "iron": "iron", "serum iron": "iron",
    "tibc": "tibc", "total iron binding capacity": "tibc",
    "uibc": "uibc", "transferrin saturation": "transferrin_saturation",

    # Vitamins and minerals
    "vitamin d": "vitamin_d", "25-oh vitamin d": "vitamin_d",
    "25-hydroxyvitamin d": "vitamin_d", "vitamin d (25 oh)": "vitamin_d",
    "vitamin b12 (active)": "vitamin_b12_active", "active vitamin b12": "vitamin_b12_active",
    "active b12": "vitamin_b12_active", "holotranscobalamin": "vitamin_b12_active",
    "folate": "folate_serum", "serum folate": "folate_serum", "folate serum": "folate_serum",
    "red cell folate": "red_cell_folate",
    "magnesium": "magnesium", "magnesium serum": "magnesium", "serum magnesium": "magnesium",
    "zinc": "zinc", "copper": "copper",
    "calcium": "calcium", "calcium (corrected)": "calcium_corrected",
    "corrected calcium": "calcium_corrected", "adjusted calcium": "calcium_corrected",
    "phosphate": "phosphate", "sodium": "sodium", "potassium": "potassium",
    "chloride": "chloride", "bicarbonate": "bicarbonate",

    # Muscle
    "creatine kinase": "creatine_kinase", "ck": "creatine_kinase",

    # US spellings (HUD-28): Quest, Labcorp (v2.00, v1.00, DOC1), Function
    # Health and Epic MyChart, as printed in pipeline/fixtures/blood/.
    # Labcorp's "LDL Chol Calc (NIH)" is the NIH equation and Quest's
    # LDL-CHOLESTEROL is Martin-Hopkins; both join the one LDL series with UK
    # Friedewald and direct LDL (the physician's call, Oct 10, 2026).
    "cholesterol, total": "total_cholesterol",
    "ldl-cholesterol": "ldl_cholesterol", "ldl chol calc (nih)": "ldl_cholesterol",
    "ldl cholesterol calc": "ldl_cholesterol", "ldl chol calc": "ldl_cholesterol",
    "vldl cholesterol": "vldl_cholesterol", "vldl cholesterol cal": "vldl_cholesterol",
    "vldl cholesterol calc": "vldl_cholesterol",
    "chol/hdlc ratio": "cholesterol_hdl_ratio", "t. chol/hdl ratio": "cholesterol_hdl_ratio",
    "cholesterol/hdl ratio": "cholesterol_hdl_ratio",
    "apolipoprotein b (apob)": "apolipoprotein_b",
    "ast (sgot)": "ast", "alt (sgpt)": "alt",
    "bilirubin, total": "bilirubin", "protein, total": "total_protein",
    "globulin, total": "globulin",
    "albumin/globulin ratio": "albumin_globulin_ratio", "a/g ratio": "albumin_globulin_ratio",
    "urea nitrogen (bun)": "urea", "bun/creatinine ratio": "bun_creatinine_ratio",
    "creatinine, serum": "creatinine",
    "glucose, serum": "glucose", "glucose, fasting": "glucose", "glucose, plasma": "glucose",
    "hemoglobin a1c (ifcc)": "hba1c",
    "insulin": "insulin", "homocysteine": "homocysteine",
    "sodium, serum": "sodium", "potassium, serum": "potassium", "chloride, serum": "chloride",
    "calcium, serum": "calcium",
    # Total CO2 on a US metabolic panel is almost all bicarbonate, and is what
    # a UK panel reports as bicarbonate.
    "carbon dioxide": "bicarbonate", "carbon dioxide, total": "bicarbonate", "co2": "bicarbonate",
    "total co2": "bicarbonate",
    "anion gap": "anion_gap", "phosphorus": "phosphate",
    "t4, free": "free_t4", "t4,free(direct)": "free_t4", "free t4 (direct)": "free_t4",
    "t3, free": "free_t3",
    "thyroxine (t4)": "total_t4", "t4, total": "total_t4", "total t4": "total_t4",
    "tpo antibodies": "tpo_antibodies", "thyroid peroxidase antibodies": "tpo_antibodies",
    "vitamin d, 25-hydroxy": "vitamin_d", "vitamin d,25-oh,total,ia": "vitamin_d",
    "vitamin d, 25-oh": "vitamin_d", "vitamin d 25-oh": "vitamin_d",
    "vitamin b12": "vitamin_b12", "b12": "vitamin_b12", "cobalamin": "vitamin_b12",
    "folate (folic acid), serum": "folate_serum",
    # Labcorp's cardiac CRP is the high-sensitivity assay; never standard CRP.
    "c-reactive protein, cardiac": "hs_crp",
    "testosterone, total": "testosterone",
    # HUD-28 physician review: printed names for analytes already here, each
    # the same measurement. "Testosterone, Free" is free testosterone, never
    # the total; "Calcium, Ionized" has no analyte of its own and stays
    # unmapped rather than joining total calcium.
    "c-reactive protein, quant": "c_reactive_protein", "crp, quantitative": "c_reactive_protein",
    "folate, rbc": "red_cell_folate", "rbc folate": "red_cell_folate",
    "insulin, fasting": "insulin",
    "ldl (calc.)": "ldl_cholesterol",
    "psa, total": "psa",
    "vit. d (25-oh)": "vitamin_d",
    "testosterone, free": "free_testosterone",
    "cortisol": "cortisol", "cortisol, total": "cortisol",
    # The white-cell differential. A plain name ("Neutrophils", "Lymphs")
    # names the absolute count here; for_unit() moves a % row to its percent
    # analyte.
    "absolute neutrophils": "neutrophils_absolute", "neutrophils (absolute)": "neutrophils_absolute",
    "absolute lymphocytes": "lymphocytes_absolute", "lymphs (absolute)": "lymphocytes_absolute",
    "lymphocytes (absolute)": "lymphocytes_absolute", "lymphs": "lymphocytes_absolute",
    "monocytes": "monocytes_absolute", "absolute monocytes": "monocytes_absolute",
    "monocytes(absolute)": "monocytes_absolute",
    "absolute eosinophils": "eosinophils_absolute", "eos (absolute)": "eosinophils_absolute",
    "eosinophils (absolute)": "eosinophils_absolute", "eos": "eosinophils_absolute",
    "absolute basophils": "basophils_absolute", "baso (absolute)": "basophils_absolute",
    "basophils (absolute)": "basophils_absolute", "basos": "basophils_absolute",
    "immature granulocytes": "immature_granulocytes_absolute",
    "immature grans (abs)": "immature_granulocytes_absolute",
    "neutrophil %": "neutrophil_percent", "neutrophils %": "neutrophil_percent",
    "monocyte %": "monocyte_percent", "monocytes %": "monocyte_percent",
    "eosinophil %": "eosinophil_percent", "eosinophils %": "eosinophil_percent",
    "basophil %": "basophil_percent", "basophils %": "basophil_percent",
    "immature granulocytes %": "immature_granulocyte_percent",
}

# Absolute count <-> percentage of the white count, for the differential.
COUNT_TO_PERCENT = {
    "neutrophils_absolute": "neutrophil_percent",
    "lymphocytes_absolute": "lymphocyte_percent",
    "monocytes_absolute": "monocyte_percent",
    "eosinophils_absolute": "eosinophil_percent",
    "basophils_absolute": "basophil_percent",
    "immature_granulocytes_absolute": "immature_granulocyte_percent",
}
PERCENT_TO_COUNT = {v: k for k, v in COUNT_TO_PERCENT.items()}

# Assay / sample-condition metadata kept alongside the canonical id.
ASSAY_TAGS = {"hs-crp": "high_sensitivity", "hscrp": "high_sensitivity", "hs crp": "high_sensitivity",
              "high-sensitivity crp": "high_sensitivity", "high sensitivity crp": "high_sensitivity",
              "c-reactive protein, cardiac": "high_sensitivity",
              "crp": "standard", "c-reactive protein": "standard",
              "c-reactive protein, quant": "standard", "crp, quantitative": "standard"}
# The sample state a printed name carries ("Glucose, Random", "Fasting
# Glucose", "Insulin, Fasting"), read by sample_condition_of from the name's
# words in any order, case and punctuation. Non-fasting is checked before
# fasting, since its words contain it.
SAMPLE_CONDITION_WORDS = (("nonfasting", "non_fasting"), ("random", "random"), ("fasting", "fasting"))
# A row whose name is about the fast itself ("Hours Fasting", "Fasting
# Status", "Patient Fasting") is not a sample taken in that state.
_NOT_A_SAMPLE_STATE = frozenset({"hours", "hour", "hrs", "hr", "status", "time", "duration", "patient"})
# A draw taken after a glucose load or a meal ("Glucose 2hr Post Fasting",
# "Glucose, 2-Hour Postprandial", "OGTT 120 min"): sample_condition
# 'post_load'. Checked before every other state, since these names often say
# "fasting" too. A name that says fasting and no time or "post" ("Glucose,
# Fasting (OGTT)") is the test's fasting draw and stays 'fasting'.
#
# OGTT, GTT and postprandial say so on their own. A time, "PP", "post load"
# and the like count only on a glucose-handling analyte, since "ESR 1 hr" and
# "Pancreatic Polypeptide (PP)" are no glucose load.
_POST_LOAD_WORDS = frozenset({"ogtt", "gtt", "postprandial"})
_POST_LOAD_CONTEXT_WORDS = frozenset({"pp", "postload", "postglucose", "tolerance"})
_GLUCOSE_ANALYTE_WORDS = frozenset({"glucose", "glu", "gluc", "sugar", "insulin", "cpeptide"})
# The fasting draw of a load test: "Glucose 0 hr GTT", "Glucose, Baseline (OGTT)".
_FASTING_DRAW_WORDS = frozenset({"baseline", "pre", "preload", "fasting"})
_ZERO_TIME = re.compile(r"\b0\s*(?:h|hr|hrs|hour|hours|m|min|mins|minutes)\b")
_POST_LOAD_PAIRS = frozenset({("post", "prandial"), ("post", "load"), ("post", "glucose"), ("post", "dose"),
                              ("post", "meal"), ("glucose", "challenge"), ("glucose", "load")})
# 1 to 4 hours, or 30 to 240 minutes, after the load: "2hr", "2 h", "2-hour",
# "1 hour", "120 min". A fast is counted in longer spans (8 to 14 hours).
_POST_LOAD_TIME = re.compile(r"\b(?:[1-4]\s*(?:h|hr|hrs|hour|hours)|(?:30|45|60|90|120|150|180|240)\s*(?:m|min|mins|minutes))\b")

# Unit harmonisation, applied when one analyte's history spans two units.
# value_in_canonical_unit = value * mult + add.
#
# Normalize values before combining reports to avoid artificial jumps in trends.
CONVERSIONS = {
    "folate_serum": {"ug/l": (2.266, 0.0), "ng/ml": (2.266, 0.0)},
    "red_cell_folate": {"ug/l": (2.266, 0.0), "ng/ml": (2.266, 0.0)},
    # DCCT % -> IFCC mmol/mol
    "hba1c": {"%": (10.929, -23.5)},
    "vitamin_d": {"ng/ml": (2.496, 0.0)},
    "vitamin_b12_active": {"pg/ml": (0.738, 0.0)},
    "testosterone": {"ng/dl": (0.0347, 0.0)},
    "haemoglobin": {"g/dl": (10.0, 0.0)},
    "mchc": {"g/dl": (10.0, 0.0)},
    # A lab that reports urea as BUN in mg/dL: urea mmol/L = BUN mg/dL x 0.357.
    # That factor is for the nitrogen's mass; urea itself printed in mg/dL (a
    # European "Urea 30 mg/dL") converts at x0.1665 — see NAME_CONVERSIONS,
    # which needs the printed name. (Alderley labels its urea "Blood Urea
    # Nitrogen" but reports mmol/L on the UK range, which passes straight
    # through as urea.)
    "urea": {"mg/dl": (0.357, 0.0)},
    "glucose": {"mg/dl": (0.0555, 0.0)},
    "creatinine": {"mg/dl": (88.4, 0.0)},

    # US conventional units (HUD-28). A US lab read by the AI fallback is
    # validated against what this table can convert, so without these every
    # American panel would be refused rather than stored. Standard SI factors.
    "total_cholesterol": {"mg/dl": (0.02586, 0.0)},
    "hdl_cholesterol": {"mg/dl": (0.02586, 0.0)},
    "ldl_cholesterol": {"mg/dl": (0.02586, 0.0)},
    "non_hdl_cholesterol": {"mg/dl": (0.02586, 0.0)},
    "triglycerides": {"mg/dl": (0.01129, 0.0)},
    "apolipoprotein_a1": {"mg/dl": (0.01, 0.0)},
    "apolipoprotein_b": {"mg/dl": (0.01, 0.0)},
    # Within the mass family only; never to or from nmol/L.
    "lipoprotein_a_mass": {"mg/l": (0.1, 0.0), "g/l": (100.0, 0.0)},
    "bilirubin": {"mg/dl": (17.1, 0.0)},
    "albumin": {"g/dl": (10.0, 0.0)},
    "total_protein": {"g/dl": (10.0, 0.0)},
    "globulin": {"g/dl": (10.0, 0.0)},
    "uric_acid": {"mg/dl": (59.48, 0.0)},
    "calcium": {"mg/dl": (0.2495, 0.0), "meq/l": (0.5, 0.0)},
    "calcium_corrected": {"mg/dl": (0.2495, 0.0), "meq/l": (0.5, 0.0)},
    "phosphate": {"mg/dl": (0.3229, 0.0)},
    "magnesium": {"mg/dl": (0.4114, 0.0), "meq/l": (0.5, 0.0)},
    "iron": {"ug/dl": (0.1791, 0.0)},
    "tibc": {"ug/dl": (0.1791, 0.0)},
    "uibc": {"ug/dl": (0.1791, 0.0)},
    "ferritin": {"ng/ml": (1.0, 0.0)},
    "psa": {"ng/ml": (1.0, 0.0)},
    "free_t4": {"ng/dl": (12.87, 0.0)},
    "free_t3": {"pg/ml": (1.536, 0.0)},
    "free_testosterone": {"pg/ml": (0.003467, 0.0)},
    "c_reactive_protein": {"mg/dl": (10.0, 0.0)},
    "hs_crp": {"mg/dl": (10.0, 0.0)},
    "haematocrit": {"%": (0.01, 0.0)},
    "white_blood_cell_count": {"10^3/ul": (1.0, 0.0), "k/ul": (1.0, 0.0)},
    "platelets": {"10^3/ul": (1.0, 0.0), "k/ul": (1.0, 0.0)},
    "red_cell_count": {"10^6/ul": (1.0, 0.0), "m/ul": (1.0, 0.0)},
    "sodium": {"meq/l": (1.0, 0.0)},
    "potassium": {"meq/l": (1.0, 0.0)},
    "chloride": {"meq/l": (1.0, 0.0)},
    "bicarbonate": {"meq/l": (1.0, 0.0)},
    "anion_gap": {"meq/l": (1.0, 0.0)},

    # HUD-28, the US lab corpus. Thousand/uL and Million/uL reach the
    # 10^3/ul and 10^6/ul entries above through unit_key. Quest prints the
    # absolute differential in cells/uL: 3477 cells/uL is 3.477 x10^9/L.
    "neutrophils_absolute": {"10^3/ul": (1.0, 0.0), "k/ul": (1.0, 0.0), "cells/ul": (0.001, 0.0)},
    "lymphocytes_absolute": {"10^3/ul": (1.0, 0.0), "k/ul": (1.0, 0.0), "cells/ul": (0.001, 0.0)},
    "monocytes_absolute": {"10^3/ul": (1.0, 0.0), "k/ul": (1.0, 0.0), "cells/ul": (0.001, 0.0)},
    "eosinophils_absolute": {"10^3/ul": (1.0, 0.0), "k/ul": (1.0, 0.0), "cells/ul": (0.001, 0.0)},
    "basophils_absolute": {"10^3/ul": (1.0, 0.0), "k/ul": (1.0, 0.0), "cells/ul": (0.001, 0.0)},
    "immature_granulocytes_absolute": {"10^3/ul": (1.0, 0.0), "k/ul": (1.0, 0.0), "cells/ul": (0.001, 0.0)},
    "vldl_cholesterol": {"mg/dl": (0.02586, 0.0)},
    "vitamin_b12": {"pg/ml": (0.738, 0.0), "ng/l": (0.738, 0.0)},
    "total_t4": {"ug/dl": (12.87, 0.0)},
    "cortisol": {"ug/dl": (27.59, 0.0)},
    "zinc": {"ug/dl": (0.153, 0.0)},
    "copper": {"ug/dl": (0.157, 0.0)},
}

# Conversions that depend on the printed name as well as the analyte: one
# canonical series, two things a lab can mean by the number. The predicate is
# called with the printed name; when it says yes, its factors replace the
# CONVERSIONS entry for that unit. Used only when the caller passes the name
# (to_canonical_units(..., name=)); without one, CONVERSIONS stands.
def _is_urea_nitrogen(name) -> bool:
    """BUN: the printed name says nitrogen ("Urea Nitrogen (BUN)", "Blood
    Urea Nitrogen", "BUN"). Plain "Urea" is the urea molecule."""
    n = normalize(name or "")
    return "nitrogen" in n or "bun" in n.split()


# A BUN reference range tops out around 20-25 mg/dL; urea's is about 15-45.
# A row printed as plain "Urea" in mg/dL whose own printed range ends at or
# below this is BUN under a shortened name, and converts as BUN.
BUN_RANGE_HIGH_MAX = 30.0


def _is_urea_molecule(name, range_high=None) -> bool:
    """Plain urea (x0.1665 from mg/dL), not BUN (x0.357): the name doesn't
    say nitrogen, and the printed range high, when there is one, is not on
    the BUN scale (BUN_RANGE_HIGH_MAX)."""
    if _is_urea_nitrogen(name):
        return False
    try:
        rh = float(range_high) if range_high is not None else None
    except (TypeError, ValueError):
        rh = None
    if rh is not None and 0 < rh <= BUN_RANGE_HIGH_MAX:
        return False
    return True


NAME_CONVERSIONS = {
    # urea mmol/L = urea mg/dL / 60.06 x 10 = x0.1665 (BUN is x0.357).
    # The predicate gets the printed name and the printed range high.
    "urea": (_is_urea_molecule, {"mg/dl": (0.1665, 0.0)}),
}

# Analytes whose units differ by an assay-dependent factor, or that are
# printed in several units with nothing on the page to say which: a missing
# unit is never read as canonical, and never inferred from a range. Insulin
# is mIU/L or pmol/L (x6.0 or x6.945 by assay); Lp(a) is mg/dL or nmol/L,
# which don't convert at all.
ALWAYS_AMBIGUOUS = frozenset({"insulin", "lipoprotein_a", "lipoprotein_a_mass"})

LIPOPROTEIN_A_IDS = frozenset({"lipoprotein_a", "lipoprotein_a_mass"})
_LPA_MASS_UNITS = frozenset({"mg/dl", "mg/l", "g/l"})

# "Apo(a)", "Apolipoprotein (a)", "Lp(a)", "Lipoprotein ( a )": the "(a)" in
# parentheses is apo(a). normalize() strips the parentheses, which would make
# "Apolipoprotein (a)" the same string as Alderley's ApoA1 "Apolipoprotein
# A", so this is read off the printed name before normalizing, and it wins
# over the alias table. Anchored to the start: "LDL cholesterol (corrected
# for Lp(a))" is LDL, not Lp(a).
_PAREN_A = r"(?:apo(?:lipoprotein)?|lp|lipoprotein)\s*-?\s*\(\s*a\s*\)"
_LITTLE_A = re.compile(r"^\s*" + _PAREN_A + r"(?P<rest>.*)$", re.I | re.S)
_ANY_PAREN_A = re.compile(r"\b" + _PAREN_A, re.I)
# Lp(a) cholesterol (Lp(a)-C) is the cholesterol carried in Lp(a), a
# different measurement: left unresolved, never filed as Lp(a).
_LPA_CHOLESTEROL = re.compile(r"^\s*(?:-\s*)?(?:c\b|chol)", re.I)


def _little_a(raw_name):
    """lipoprotein_a (or lipoprotein_a_mass, when the name says mass) when
    the printed name starts with apo(a) or Lp(a), else None."""
    m = _LITTLE_A.match(raw_name or "")
    if not m or _LPA_CHOLESTEROL.match(m.group("rest")):
        return None
    return "lipoprotein_a_mass" if re.search(r"\bmass\b", m.group("rest"), re.I) else "lipoprotein_a"

# Unit spellings that only make sense for one analyte: eGFR arrived once as
# "Ratio" from a lab whose PDF put the unit in the wrong column.
ANALYTE_UNIT_FIXES = {
    "egfr": {"ratio": "mL/min/1.73m^2"},
}

# Why each of the merged sets is merged (or kept apart) — the ticket of
# Sep 26, 2026. Stored on the alias rows as `notes`.
ALIAS_NOTES = {
    "free triiodothyronine": "Alderley long form of Free T3",
    "thyroid-stimulating hormone": "Alderley long form of TSH; mU/L = mIU/L",
    "sex hormone-binding globulin": "Alderley long form of SHBG",
    "estimated glomerular filtration rate": "Alderley long form of eGFR; 'ml/min/1.7' is the truncated unit",
    "y-glutamyl transferase": "PDF's mangled gamma; GGT",
    "magnesium serum": "Alderley spelling of Magnesium",
    "active vitamin b12": "Alderley spelling of Vitamin B12 (Active)",
    "apolipoprotein a": "Alderley reports g/L on the ApoA1 range (1.0-2.0); read as ApoA1. Apo(a), with parentheses, is Lp(a)",
    "lp(a)": "nmol/L and mg/dL are two series (lipoprotein_a, lipoprotein_a_mass); never converted into each other",
    "apob:apoa ratio": "ApoB:ApoA1 ratio; unit 'NA' on the source is a ratio",
    "apolipoprotein b:a1 ratio": "ApoB:ApoA1 ratio",
    "tc: hdl ratio": "Cholesterol:HDL ratio",
    "c-reactive protein": "standard CRP; hs-CRP is a separate analyte (different assay, lower detection limit)",
    "hs-crp": "high-sensitivity assay; kept apart from CRP",
    "glucose (random)": "same analyte as Glucose; the fasting state is the sample_condition attribute, not a second series",
    "blood urea nitrogen": "Alderley reports mmol/L on the UK urea range; a true BUN in mg/dL converts x0.357",
    "white blood cells": "Neko spelling; x10^9/L on both sides",
    "white cell count": "Dr Martin spelling; x10^9/L",
}

# Units that are the same measurement written differently — no conversion, but
# they shouldn't look like a unit change either.
EQUIVALENT_UNITS = {
    "iu/l": "U/L", "u/l": "U/L",
    "uiu/ml": "mIU/L", "miu/l": "mIU/L", "mu/l": "mIU/L",
    "ratio": "ratio", "na": "ratio",
    "ml/min/1.73m^2": "mL/min/1.73m^2", "ml/min/1.7": "mL/min/1.73m^2",
    "ml/min/1.73m2": "mL/min/1.73m^2",
    # Labcorp truncates the unit to "mL/min/1.73"; UCUM writes the body
    # surface area as an annotation.
    "ml/min/1.73": "mL/min/1.73m^2", "ml/min/{1.73_m2}": "mL/min/1.73m^2",
    "mm/h": "mm/hr", "mm/hr": "mm/hr",
    # TPO antibodies: kIU/L is IU/mL (x1000 / x1000), and kU/L with it.
    "kiu/l": "IU/mL", "ku/l": "IU/mL",
}


_SUPERSCRIPTS = str.maketrans({"\u2070": "0", "\u00b9": "1", "\u00b2": "2", "\u00b3": "3",
                               "\u2074": "4", "\u2075": "5", "\u2076": "6", "\u2077": "7",
                               "\u2078": "8", "\u2079": "9"})


def unit_key(unit) -> str:
    """A unit spelling reduced to one comparable form: lowercase, no spaces,
    micro as u, a multiplication sign as x, and powers of ten as 10^n with no
    leading x. So "µmol/L" matches "umol/L", and "×10⁹/L", "x10^9/L" and
    "10*9/L" are one unit."""
    u = (unit or "").strip().lower()
    u = u.replace("\u00b5", "u").replace("\u03bc", "u").replace("\u00d7", "x")
    u = re.sub(r"\s+", "", u)
    u = re.sub(r"10([\u2070\u00b9\u00b2\u00b3\u2074-\u2079]+)",
               lambda m: "10^" + m.group(1).translate(_SUPERSCRIPTS), u)
    u = re.sub(r"10(?:\*|e|\*\*)(\d+)", r"10^\1", u)
    u = re.sub(r"^x(?=10\^)", "", u)
    # Quest marks a calculated result's unit "(calc)"; it is not part of it.
    u = re.sub(r"\(calc\)$", "", u)
    u = u.replace("mcg", "ug")
    u = re.sub(r"^thousand/", "10^3/", u)
    u = re.sub(r"^million/", "10^6/", u)
    # Quest's HbA1c unit, "% of total Hgb"; and "percent" written out.
    if u in ("%oftotalhgb", "percent", "pct"):
        u = "%"
    return u


_EQUIVALENT_KEYS = {unit_key(k): v for k, v in EQUIVALENT_UNITS.items()}
_CONVERSION_KEYS = {cid: {unit_key(k): f for k, f in convs.items()} for cid, convs in CONVERSIONS.items()}


_GLUED_VALUE = re.compile(r"^(.*?[a-z\)])\s+\d[\d.,]*\s*[^\s\d]*$", re.I)


def strip_glued_value(raw_name: str) -> str:
    """A parser sometimes glues the value and unit onto the name
    ("Creatine Kinase 310 U/L", "Globulin 20 g/L"); the name is what is
    left in front of the number."""
    m = _GLUED_VALUE.match((raw_name or "").strip())
    return m.group(1).strip() if m else (raw_name or "").strip()


def for_unit(canonical_id, unit):
    """The analyte a row is, given its unit as well as its name.

    US reports print the differential twice under one plain name:
    "NEUTROPHILS 57 %" and "ABSOLUTE NEUTROPHILS 3477 cells/uL", and Labcorp
    "Neutrophils 58 %" beside "Neutrophils (Absolute) 3.9 x10E3/uL". Resolved
    by name alone, the 57 % was filed as a count of 57 x10^9/L. So a % row of
    a count analyte is the percent analyte, and a row of a percent analyte in
    a count unit is the absolute one. No unit, or any other analyte, is left
    as the name said."""
    if not canonical_id or not unit:
        return canonical_id
    u = unit_key(unit)
    # Lp(a): the printed unit says which series. ApoA1 is never printed in
    # nmol/L, so an "ApoA" in nmol/L is Lp(a).
    if canonical_id in LIPOPROTEIN_A_IDS or (canonical_id == "apolipoprotein_a1" and u == "nmol/l"):
        if u == "nmol/l":
            return "lipoprotein_a"
        if u in _LPA_MASS_UNITS:
            return "lipoprotein_a_mass"
        return canonical_id
    if canonical_id in COUNT_TO_PERCENT and u == "%":
        return COUNT_TO_PERCENT[canonical_id]
    if canonical_id in PERCENT_TO_COUNT and u != "%":
        count = PERCENT_TO_COUNT[canonical_id]
        if to_canonical_units(count, 1.0, unit)[1] == canonical_unit_of(count):
            return count
    return canonical_id


_NORM_SEED_ALIASES: Optional[dict[str, str]] = None


def _norm_seed_aliases() -> dict[str, str]:
    """Precomputed O(1) normalized lookup preserving SEED_ALIASES first-match
    order (HUD-546): avoids scanning every alias with regex normalize() on
    every row."""
    global _NORM_SEED_ALIASES
    if _NORM_SEED_ALIASES is None:
        table: dict[str, str] = {}
        for alias, cid in SEED_ALIASES.items():
            if not _ANY_PAREN_A.search(alias):
                table.setdefault(normalize(alias), cid)
        _NORM_SEED_ALIASES = table
    return _NORM_SEED_ALIASES


def canonical_of(raw_name: str, unit=None):
    """canonical_id for a reported name, using the in-memory seed map only.

    Read paths (charting) need this without a database round trip per row.
    Returns None when the name isn't known — callers keep the raw name.
    Pass the row's unit wherever it is known: it decides between a
    differential's count and its percentage (for_unit).
    """
    if not raw_name:
        return None
    stripped = strip_glued_value(raw_name)
    candidates = (raw_name,) if stripped == raw_name else (raw_name, stripped)
    norm_aliases = _norm_seed_aliases()
    for candidate in candidates:
        la = _little_a(candidate)
        if la:
            return for_unit(la, unit)
        key = candidate.lower().strip()
        if key in SEED_ALIASES:
            return for_unit(SEED_ALIASES[key], unit)
        hit = norm_aliases.get(normalize(candidate))
        if hit is not None:
            return for_unit(hit, unit)
    return None


def display_name_of(raw_name: str, unit=None) -> str:
    """The name a reported analyte should chart under."""
    cid = canonical_of(raw_name, unit)
    if cid and cid in REGISTRY:
        return REGISTRY[cid][0]
    return raw_name


def display_name_for_id(canonical_id):
    """The registry's display name for a canonical id, or None. Storage uses
    this with the id resolve() returned (unit-aware, from the alias table),
    rather than re-resolving the name through the seed map."""
    entry = REGISTRY.get(canonical_id or "")
    return entry[0] if entry else None


def has_unresolved_column(conn) -> bool:
    """Whether blood_test_results has the m161 `unresolved` column. A row
    with it set was stored as printed (HUD-28): its unit can't be trusted to
    say what scale it is on, so it must never be re-resolved by name,
    converted, or merged into a canonical series. canonicalize_rows also runs
    from m139, before m161 exists on a fresh database."""
    return _has_column(conn, "unresolved")


def has_unit_inferred_column(conn) -> bool:
    """Whether blood_test_results has the m162 `unit_inferred` column. A row
    with it true was printed with no unit; the unit it was converted from
    was read off its reference range and is not stored (original_unit stays
    what the lab printed: nothing). So its value can't be re-derived from
    original_value, and canonicalize_rows leaves value and unit alone."""
    return _has_column(conn, "unit_inferred")


def _has_column(conn, column: str) -> bool:
    try:
        conn.execute(f"SELECT {column} FROM blood_test_results WHERE 1 = 0").fetchall()
        return True
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return False


def canonical_unit_of(canonical_id):
    entry = REGISTRY.get(canonical_id or "")
    return entry[2] if entry else None


def to_canonical_units(canonical_id, value, unit, name=None, range_high=None):
    """Convert a value into the analyte's canonical unit.

    Returns (value, unit). Unknown analyte, unknown unit or a value already in
    the canonical unit all pass straight through — this only ever fires on a
    conversion that is written down above.

    `name` is the name the lab printed. Pass it wherever it is known: urea in
    mg/dL is BUN (x0.357) only when the name says nitrogen, and plain urea
    (x0.1665) otherwise (NAME_CONVERSIONS). Without it, CONVERSIONS stands.
    `range_high` is the row's printed reference high, in the printed unit:
    a plain "Urea" in mg/dL with a range ending at or below 30 is BUN.
    Pass the same one when converting the value and both of its bounds.
    """
    if value is None or not canonical_id:
        return value, unit
    target = canonical_unit_of(canonical_id)
    if not target:
        return value, unit
    u = unit_key(unit)
    u = unit_key(ANALYTE_UNIT_FIXES.get(canonical_id, {}).get(u, u))
    t = unit_key(target)
    if not u or u == t or unit_key(_EQUIVALENT_KEYS.get(u, "")) == t:
        return value, target
    conv = _CONVERSION_KEYS.get(canonical_id, {}).get(u)
    by_name = NAME_CONVERSIONS.get(canonical_id)
    if name is not None and by_name and by_name[0](name, range_high):
        conv = {unit_key(k): f for k, f in by_name[1].items()}.get(u, conv)
    if not conv:
        return value, unit
    mult, add = conv
    return round(value * mult + add, 4), target


def can_convert(canonical_id, unit, name=None, range_high=None) -> bool:
    """Whether a value in `unit` can be stored in this analyte's canonical
    unit: it already is that unit (or a spelling of it), or a conversion is
    written down. A missing unit counts, since storage reads it as canonical.
    An analyte with no canonical unit (or no id) accepts anything."""
    if not canonical_unit_of(canonical_id):
        return True
    return to_canonical_units(canonical_id, 1.0, unit, name, range_high)[1] == canonical_unit_of(canonical_id)


def normalize(name: str) -> str:
    """Lowercase, drop punctuation, collapse whitespace.

    '%' survives as a word rather than being stripped. Dropping it made
    "Lymphocytes %" normalize to "lymphocytes", so Neko's absolute lymphocyte
    count (2.0 x10^9/L) resolved to lymphocyte_percent and a cell count was
    filed as a percentage.
    """
    lowered = (name or "").lower().replace("%", " percent ")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", lowered)).strip()


def assay_of(raw_name: str):
    return ASSAY_TAGS.get((raw_name or "").lower().strip())


def _is_post_load(norm: str, words: list) -> bool:
    """The normalized name of a draw taken after a glucose load or a meal."""
    ws = set(words)
    if any(pair == ("c", "peptide") for pair in zip(words, words[1:])):
        ws = ws | {"cpeptide"}
    if _POST_LOAD_WORDS & ws:
        return True
    if not _GLUCOSE_ANALYTE_WORDS & ws:
        return False
    return bool(_POST_LOAD_CONTEXT_WORDS & ws or _POST_LOAD_TIME.search(norm)
                or any(pair in _POST_LOAD_PAIRS for pair in zip(words, words[1:])))


def sample_condition_of(raw_name: str):
    """'post_load', 'non_fasting', 'random' or 'fasting' when the printed name
    says the sample was taken that way, else None. Case, punctuation and word
    order don't matter: "Glucose, Non Fasting", "Glucose Non-Fasting" and
    "Non-fasting glucose" are one state. The name must name something besides
    the state ("Fasting" alone is no analyte).

    'post_load' is a draw after a glucose load or a meal ("Glucose 2hr Post
    Fasting", "2-Hour Postprandial Glucose", "OGTT 120 min"); it is never
    'fasting', and PhenoAge never reads it. A name that says fasting with no
    time and no "post" ("Glucose, Fasting (OGTT)") is the test's fasting draw."""
    norm = normalize(raw_name or "")
    words = norm.split()
    if words and _is_post_load(norm, words):
        # The test's own fasting draw: says fasting, baseline or pre, or
        # time zero, and no time after the load and no "post".
        fasting_draw = ((_FASTING_DRAW_WORDS & set(words) or _ZERO_TIME.search(norm))
                        and "post" not in words
                        and not _POST_LOAD_TIME.search(norm)
                        and not ({"postprandial", "postload", "postglucose", "pp"} & set(words))
                        and "non" not in words and "not" not in words)
        return "fasting" if fasting_draw else "post_load"
    if "post" in words and _GLUCOSE_ANALYTE_WORDS & set(words):
        # "Post Fasting Glucose": after what isn't said, so no state.
        return None
    # "non fasting", "non-fasting" and "not fasting" are one word here.
    joined, i = [], 0
    while i < len(words):
        if words[i] in ("non", "not") and i + 1 < len(words) and words[i + 1] == "fasting":
            joined.append("nonfasting"); i += 2
        else:
            joined.append(words[i]); i += 1
    states = {w for w, _ in SAMPLE_CONDITION_WORDS}
    rest = [w for w in joined if w not in states]
    if not rest or _NOT_A_SAMPLE_STATE & set(rest):
        return None
    for word, state in SAMPLE_CONDITION_WORDS:
        if word in joined:
            return state
    return None


def seed(conn) -> None:
    """Idempotently populate the registry + alias tables."""
    for cid, (disp, loinc, unit, cat) in REGISTRY.items():
        conn.execute(
            """INSERT INTO biomarker_registry (canonical_id, display_name, loinc_code, canonical_unit, category)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (canonical_id) DO UPDATE SET
                 display_name = EXCLUDED.display_name, loinc_code = EXCLUDED.loinc_code,
                 canonical_unit = EXCLUDED.canonical_unit, category = EXCLUDED.category""",
            (cid, disp, loinc, unit, cat),
        )
    for raw, cid in SEED_ALIASES.items():
        conn.execute(
            """INSERT INTO biomarker_aliases (raw_name, canonical_id, match_type)
               VALUES (?, ?, 'exact')
               ON CONFLICT (raw_name) DO UPDATE SET canonical_id = EXCLUDED.canonical_id
               WHERE biomarker_aliases.match_type IN ('exact', 'normalized')""",
            (raw, cid),
        )
    for raw, note in ALIAS_NOTES.items():
        try:
            conn.execute("UPDATE biomarker_aliases SET notes = ? WHERE raw_name = ?", (note, raw))
        except Exception:
            pass  # notes column arrives with m139


def category_of(canonical_id):
    entry = REGISTRY.get(canonical_id or "")
    return entry[3] if entry else None


def _printed_bounds(r, cid, orig_unit, orig_value, orig_name):
    """(low, high, known): a stored row's reference range in the unit the
    lab printed, for reconverting it beside the value.

    A row whose stored unit is still the printed one holds the printed range.
    A row already converted holds a range converted with the value (storage
    converts both), so it is taken back by the value's own ratio, which is
    exact for every multiplicative conversion. When that can't be done (an
    offset conversion, or a zero value) known is False and the stored range
    is left as it is."""
    low, high = r["reference_low"], r["reference_high"]
    if unit_key(r["unit"]) == unit_key(orig_unit):
        return low, high, True
    try:
        stored, printed = float(r["value"]), float(orig_value)
    except (TypeError, ValueError):
        return None, None, False
    offset, _ = to_canonical_units(cid, 0.0, orig_unit, name=orig_name)
    if not stored or not printed or offset:
        return None, None, False
    ratio = printed / stored
    back = lambda b: None if b is None else round(float(b) * ratio, 6)  # noqa: E731
    return back(low), back(high), True


def canonicalize_rows(conn, log=None) -> dict:
    """Rewrite stored results to canonical names, categories and units,
    keeping the lab's own name, unit and value on the row.

    Idempotent: a row already canonical is not touched; a row with no
    canonical id is left as the lab wrote it (and sits in
    unmapped_biomarkers). Reversible with revert_rows(). Also re-resolves
    rows whose canonical id is missing, and clears review-queue entries
    that the registry now covers."""
    log = log or (lambda _m: None)
    # Rows stored as printed (m161 `unresolved`) are never touched: their unit
    # doesn't say what scale they are on, so re-resolving the name would
    # convert a number that may already be in another unit. Checked before
    # seed(), since a failed probe rolls the transaction back.
    resolved_only = " AND unresolved IS NULL" if has_unresolved_column(conn) else ""
    # Rows whose unit was inferred (m162): the unit converted from isn't
    # stored, so value and unit are never recomputed from the originals.
    inferred_col = ("COALESCE(unit_inferred, FALSE) AS unit_inferred"
                    if has_unit_inferred_column(conn) else "FALSE AS unit_inferred")
    seed(conn)
    stats = {"resolved": 0, "renamed": 0, "recategorized": 0, "converted": 0, "hs_crp_split": 0, "queue_cleared": 0,
             "differential_refiled": 0, "range_not_rescaled": 0, "converted_by_canonical_id": {}}
    # 1. rows with no canonical id: try again (aliases have grown)
    for r in conn.execute("SELECT id, biomarker_name, COALESCE(original_unit, unit) AS u "
                          f"FROM blood_test_results WHERE canonical_id IS NULL{resolved_only}").fetchall():
        cid, _ = resolve(conn, r["biomarker_name"], count=False, unit=r["u"])
        if cid:
            conn.execute("UPDATE blood_test_results SET canonical_id = ? WHERE id = ?", (cid, r["id"]))
            stats["resolved"] += 1
    # 1b. a differential row filed by name alone: a % row under a count
    # analyte, or a count under a percent one (for_unit).
    diff_ids = sorted(set(COUNT_TO_PERCENT) | set(PERCENT_TO_COUNT))
    marks = ", ".join("?" for _ in diff_ids)
    for r in conn.execute(f"SELECT id, canonical_id, COALESCE(original_unit, unit) AS u "
                          f"FROM blood_test_results WHERE canonical_id IN ({marks}){resolved_only}",
                          diff_ids).fetchall():
        cid = for_unit(r["canonical_id"], r["u"])
        if cid != r["canonical_id"]:
            conn.execute("UPDATE blood_test_results SET canonical_id = ? WHERE id = ?", (cid, r["id"]))
            stats["differential_refiled"] += 1
    # 2. hs-CRP rows filed under CRP: their own analyte
    n = conn.execute(
        "UPDATE blood_test_results SET canonical_id = 'hs_crp' WHERE canonical_id = 'c_reactive_protein'"
        f"{resolved_only} "
        "AND (assay = 'high_sensitivity' OR lower(COALESCE(original_name, biomarker_name)) LIKE '%hs%crp%' "
        "OR lower(COALESCE(original_name, biomarker_name)) LIKE '%high%sensitivity%')").rowcount
    stats["hs_crp_split"] = n or 0
    # 3. names, categories, units, and the reference range with the value
    rows = conn.execute("SELECT id, biomarker_name, biomarker_category, value, unit, reference_low, "
                        "reference_high, canonical_id, original_name, original_unit, original_value, "
                        f"{inferred_col} FROM blood_test_results "
                        f"WHERE canonical_id IS NOT NULL{resolved_only}").fetchall()
    for r in rows:
        cid = r["canonical_id"]
        if cid not in REGISTRY:
            continue
        disp, _, cunit, cat = REGISTRY[cid]
        orig_name = r["original_name"] or r["biomarker_name"]
        inferred = bool(r["unit_inferred"])
        orig_unit = r["original_unit"] if r["original_unit"] is not None or inferred else r["unit"]
        orig_value = r["original_value"] if r["original_value"] is not None else r["value"]
        printed_low = printed_high = None
        if inferred:
            value, unit = r["value"], r["unit"]
        else:
            printed_low, printed_high, bounds_known = _printed_bounds(r, cid, orig_unit, orig_value, orig_name)
            # With the printed name and range high: urea in mg/dL is BUN only
            # when the name says so or its range is on the BUN scale.
            value, unit = to_canonical_units(cid, orig_value, orig_unit, name=orig_name,
                                             range_high=printed_high)
        changes = {}
        if r["biomarker_name"] != disp:
            changes["biomarker_name"] = disp; stats["renamed"] += 1
        if r["biomarker_category"] != cat:
            changes["biomarker_category"] = cat; stats["recategorized"] += 1
        if unit != r["unit"] or (value is not None and r["value"] is not None and abs(float(value) - float(r["value"])) > 1e-9):
            changes["unit"] = unit; changes["value"] = value; stats["converted"] += 1
            by_cid = stats["converted_by_canonical_id"]
            by_cid[cid] = by_cid.get(cid, 0) + 1
            # The range is on the value's scale, so it moves with it: the same
            # conversion, from the same printed unit, with the same range
            # high. The flag stays: it is the lab's call and scale-free.
            if bounds_known:
                for col, b in (("reference_low", printed_low), ("reference_high", printed_high)):
                    nb, _ = to_canonical_units(cid, b, orig_unit, name=orig_name, range_high=printed_high)
                    if nb != r[col]:
                        changes[col] = nb
            else:
                stats["range_not_rescaled"] += 1
        if r["original_name"] is None:
            changes["original_name"] = orig_name
        if r["original_unit"] is None and not inferred:
            changes["original_unit"] = orig_unit
        if r["original_value"] is None:
            changes["original_value"] = orig_value
        if changes:
            sets = ", ".join(f"{k} = ?" for k in changes)
            conn.execute(f"UPDATE blood_test_results SET {sets} WHERE id = ?", (*changes.values(), r["id"]))
    # 4. the review queue: anything the registry now resolves is not unmapped
    for q in conn.execute("SELECT raw_name FROM biomarker_review_queue WHERE status = 'pending'").fetchall():
        if canonical_of(q["raw_name"]):
            conn.execute("UPDATE biomarker_review_queue SET status = 'approved', suggested_canonical_id = ? "
                         "WHERE raw_name = ?", (canonical_of(q["raw_name"]), q["raw_name"]))
            stats["queue_cleared"] += 1
    conn.commit()
    log(f"canonicalized: {stats}")
    return stats


def revert_rows(conn) -> int:
    """Put the lab's own name, unit and value back on every row that was
    rewritten (the originals are kept, so this is exact)."""
    n = conn.execute("""
        UPDATE blood_test_results
        SET biomarker_name = original_name, unit = original_unit, value = original_value
        WHERE original_name IS NOT NULL
    """).rowcount
    conn.commit()
    return n or 0


def unmapped(conn) -> list:
    """Names seen at import that resolve to nothing: the log of what a new
    lab brought that the registry does not cover."""
    return [dict(r) for r in conn.execute(
        "SELECT raw_name, seen_count, suggested_canonical_id FROM biomarker_review_queue "
        "WHERE status = 'pending' ORDER BY seen_count DESC, raw_name").fetchall()]


def seed_reference(get_conn) -> None:
    """seed(), on its own connection under its reason: reference data no
    person's transaction may write (HUD-438)."""
    from . import db_context
    with db_context.cross_user("upload.biomarker_names"), get_conn() as conn:
        seed(conn)
        conn.commit()


def apply_deferred(get_conn, writes: list) -> None:
    """The alias and queue writes resolve(defer=) held back, after the
    person's transaction has committed. Best effort: an alias is a cache and
    the queue a tally, and neither is worth losing an upload over."""
    if not writes:
        return
    from . import db_context
    try:
        with db_context.cross_user("upload.biomarker_names"), get_conn() as conn:
            for sql, params in writes:
                conn.execute(sql, params)
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.error("biomarker registry: deferred writes failed: %s", type(e).__name__)


def resolve(conn, raw_name: str, count: bool = True, unit=None, defer: Optional[list] = None):
    """Return (canonical_id, match_type) or (None, None). On no confident match
    the name is pushed to the review queue. Never fuzzy-merges. `count=False`
    (backfill) inserts the queue row without bumping seen_count, so re-running
    a backfill changes nothing. `unit`, when given, settles a differential's
    count against its percentage (for_unit); pass it wherever it is known.
    `defer`: collect the shared-table writes in this list instead of making
    them on `conn`, for a caller in a person's transaction (apply_deferred)."""
    if not raw_name:
        return None, None
    key = raw_name.lower().strip()

    def write(sql, params):
        if defer is None:
            conn.execute(sql, params)
        else:
            defer.append((sql, params))

    # Apo(a)/Lp(a) is read off the printed name and wins over every alias,
    # a manual one included: no alias may file apo(a) as ApoA1 (HUD-122).
    little_a = _little_a(raw_name) or _little_a(strip_glued_value(raw_name))
    if little_a:
        write(
            "INSERT INTO biomarker_aliases (raw_name, canonical_id, match_type) "
            "VALUES (?, ?, 'normalized') ON CONFLICT (raw_name) DO NOTHING",
            (key, little_a),
        )
        return for_unit(little_a, unit), "normalized"

    row = conn.execute(
        "SELECT canonical_id FROM biomarker_aliases WHERE lower(raw_name) = ?", (key,)
    ).fetchone()
    if row:
        return for_unit(row["canonical_id"], unit), "exact"

    norms = {normalize(raw_name), normalize(strip_glued_value(raw_name))}
    for a in conn.execute("SELECT raw_name, canonical_id FROM biomarker_aliases", ()).fetchall():
        # An apo(a) alias is never a normalized target: without its
        # parentheses it reads as ApoA1 ("Apo(a)" -> "apo a").
        if normalize(a["raw_name"]) in norms and not _ANY_PAREN_A.search(a["raw_name"]):
            write(  # record the normalized hit as a reusable alias
                "INSERT INTO biomarker_aliases (raw_name, canonical_id, match_type) "
                "VALUES (?, ?, 'normalized') ON CONFLICT (raw_name) DO NOTHING",
                (key, a["canonical_id"]),
            )
            return for_unit(a["canonical_id"], unit), "normalized"

    # No confident match -> review queue (suggest, never auto-commit).
    if count:
        write(
            """INSERT INTO biomarker_review_queue (raw_name, seen_count, status)
               VALUES (?, 1, 'pending')
               ON CONFLICT (raw_name) DO UPDATE SET seen_count = biomarker_review_queue.seen_count + 1""",
            (key,),
        )
    else:
        write(
            "INSERT INTO biomarker_review_queue (raw_name, seen_count, status) "
            "VALUES (?, 1, 'pending') ON CONFLICT (raw_name) DO NOTHING",
            (key,),
        )
    return None, None


def approve(conn, raw_name: str, canonical_id: str) -> None:
    """Approve a queued name: write an authoritative manual alias so it
    auto-resolves forever after, and mark the queue row resolved."""
    key = raw_name.lower().strip()
    conn.execute(
        "INSERT INTO biomarker_aliases (raw_name, canonical_id, match_type) "
        "VALUES (?, ?, 'manual') ON CONFLICT (raw_name) DO UPDATE SET "
        "canonical_id = EXCLUDED.canonical_id, match_type = 'manual'",
        (key, canonical_id),
    )
    conn.execute(
        "UPDATE biomarker_review_queue SET status = 'approved', suggested_canonical_id = ? "
        "WHERE lower(raw_name) = ?",
        (canonical_id, key),
    )
