"""Lab units for display (HUD-123): US conventional against SI. Pure.

Run: python backend/services/test_lab_units.py
"""

import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.services import biomarker_registry as R  # noqa: E402
from backend.services import lab_units as L  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name} {'' if cond else detail}")
    if not cond:
        failures.append(name)


def series(cid, unit, points, **extra):
    return {"biomarker_name": cid, "category": "x", "unit": unit, "canonical_id": cid,
            "data_points": [{"date": f"2026-0{i + 1}-01", "value": v, "flag": None,
                             "range_low": lo, "range_high": hi, "unit": unit}
                            for i, (v, lo, hi) in enumerate(points)], **extra}


def test_table_is_consistent():
    for cid, (key, label, dec) in L.US_DISPLAY.items():
        check(f"{cid} is a registry analyte with a {key} conversion",
              cid in R.REGISTRY and key in R.CONVERSIONS.get(cid, {}), cid)
        check(f"{cid}: label matches the key", R.unit_key(label) == key, f"{label} vs {key}")
        check(f"{cid}: factor is positive", R.CONVERSIONS[cid][key][0] > 0)


def test_never_converted():
    for cid in ("lipoprotein_a", "lipoprotein_a_mass", "insulin", "urea", "c_reactive_protein",
                "hs_crp", "white_blood_cell_count", "platelets", "egfr"):
        check(f"{cid} has no US unit", L.us_unit(cid) is None)
        check(f"{cid} value is untouched", L.to_us(cid, 4.2) == (4.2, None))
    check("unknown and missing ids", L.to_us("nope", 1.0) == (1.0, None) and L.to_us(None, 1.0) == (1.0, None))


def test_known_values():
    # Textbook figures: LDL 3.0 mmol/L is 116 mg/dL; glucose 5.0 is 90;
    # HbA1c 42 mmol/mol is 6.0 %; creatinine 88.4 umol/L is 1.00 mg/dL;
    # vitamin D 75 nmol/L is 30 ng/mL; hemoglobin 140 g/L is 14.0 g/dL.
    cases = [("ldl_cholesterol", 3.0, 116.0), ("glucose", 5.0, 90.0), ("hba1c", 42.0, 6.0),
             ("creatinine", 88.4, 1.0), ("vitamin_d", 75.0, 30.0), ("haemoglobin", 140.0, 14.0),
             ("triglycerides", 1.7, 151.0), ("haematocrit", 0.45, 45.0), ("sodium", 140.0, 140.0)]
    for cid, si, us in cases:
        got, label = L.to_us(cid, si)
        check(f"{cid} {si} -> {us}", abs(got - us) < 0.51 * 10 ** -L.US_DISPLAY[cid][2] and label, f"{got} {label}")


def test_round_trip_to_what_the_lab_printed():
    # What a US lab printed, taken into canonical the way the importer does,
    # comes back as the same number.
    printed = {"ldl_cholesterol": 116.0, "glucose": 90.0, "hba1c": 6.0, "creatinine": 1.0, "vitamin_d": 30.0,
               "haemoglobin": 14.0, "ferritin": 85.0, "free_t4": 1.2, "cortisol": 14.5, "calcium": 9.5,
               "testosterone": 550.0, "albumin": 4.4}
    for cid, v in printed.items():
        key, label, dec = L.US_DISPLAY[cid]
        canon = R.to_canonical_units(cid, v, label)[0]
        back = L.to_us(cid, canon)[0]
        check(f"{cid} {v} {label} survives the round trip", abs(back - v) < 0.51 * 10 ** -dec, f"{back}")


def test_series():
    t = [series("ldl_cholesterol", "mmol/L", [(3.0, None, 3.0), (2.6, 1.0, 3.0)])]
    snapshot = copy.deepcopy(t)
    out = L.apply_to_trends(t, "us")[0]
    check("input untouched", t == snapshot)
    check("unit changes", out["unit"] == "mg/dL" and all(p["unit"] == "mg/dL" for p in out["data_points"]))
    check("values and ranges convert", [p["value"] for p in out["data_points"]] == [116.0, 101.0]
          and out["data_points"][1]["range_low"] == 39.0 and out["data_points"][0]["range_low"] is None
          and out["data_points"][0]["range_high"] == 116.0, out["data_points"])
    check("si returns the series as they are", L.apply_to_trends(t, "si") == snapshot)
    check("anything but us is si", L.apply_to_trends(t, "x") == snapshot)


def test_comparator_and_flag_survive():
    t = series("ldl_cholesterol", "mmol/L", [(3.0, None, 3.0)])
    t["data_points"][0].update(range_comparator="<", flag="H", result_id=7)
    p = L.apply_to_trends([t], "us")[0]["data_points"][0]
    check("comparator, flag and id untouched", p["range_comparator"] == "<" and p["flag"] == "H" and p["result_id"] == 7)


def test_left_alone():
    lpa = series("lipoprotein_a", "nmol/L", [(75.0, None, 75.0)])
    unres = series("glucose", "mmol/L", [(5.0, 3.0, 6.0)], unresolved="unit missing")
    no_cid = series("glucose", "mmol/L", [(5.0, 3.0, 6.0)])
    no_cid["canonical_id"] = None
    other = series("glucose", "mg/dL", [(90.0, 70.0, 100.0)])
    mixed = series("glucose", "mmol/L", [(5.0, 3.0, 6.0), (95.0, 70.0, 100.0)])
    mixed["data_points"][1]["unit"] = "mg/dL"   # HUD-40: a reading that couldn't convert
    for name, s in [("Lp(a)", lpa), ("unresolved", unres), ("no canonical id", no_cid),
                    ("series not in the canonical unit", other), ("series with a stray unit", mixed)]:
        check(f"{name} is not converted", L.apply_to_trends([copy.deepcopy(s)], "us") == [s])


def test_textbook_pairs():
    # Written from the standard SI-to-conventional tables, not from the code.
    pairs = [("calcium", 2.4, 9.6), ("magnesium", 0.85, 2.07), ("phosphate", 1.1, 3.4), ("iron", 15.0, 84.0),
             ("cortisol", 400.0, 14.5), ("free_t4", 15.0, 1.17), ("free_t3", 5.0, 3.3), ("total_t4", 100.0, 7.8),
             ("vitamin_b12", 300.0, 407.0), ("folate_serum", 20.0, 8.8), ("testosterone", 17.3, 499.0),
             ("uric_acid", 357.0, 6.0), ("bilirubin", 17.1, 1.0), ("albumin", 44.0, 4.4), ("apolipoprotein_b", 0.9, 90.0),
             ("hdl_cholesterol", 1.55, 60.0), ("zinc", 15.3, 100.0), ("ferritin", 4.5, 4.5), ("potassium", 4.2, 4.2)]
    for cid, si, us in pairs:
        got = L.to_us(cid, si)[0]
        check(f"{cid} {si} -> about {us}", abs(got - us) <= max(0.02 * us, 0.1), got)
    check("ferritin keeps a decimal", L.to_us("ferritin", 4.5) == (4.5, "ng/mL"))


def test_removed_on_physician_review():
    for cid in ("vitamin_b12_active", "bicarbonate", "anion_gap"):
        check(f"{cid} is not converted", L.us_unit(cid) is None)


def test_rows():
    row = {"biomarker_name": "LDL Cholesterol", "canonical_id": "ldl_cholesterol", "unit": "mmol/L",
           "value": 3.0, "reference_low": 1.0, "reference_high": 3.0, "range_low": 1.0, "range_high": 3.0, "flag": "H"}
    us_row = {**row, "unit": "mg/dL", "value": 116.0, "reference_low": 38.7, "reference_high": 116.0,
              "range_low": 38.7, "range_high": 116.0}
    snapshot = copy.deepcopy(row)
    out = L.apply_to_rows([row], "us")[0]
    check("a printed mmol/L row converts", out["unit"] == "mg/dL" and out["value"] == 116.0
          and out["range_low"] == 39.0 and out["reference_high"] == 116.0 and out["flag"] == "H", out)
    check("rows untouched and si returns them", row == snapshot and L.apply_to_rows([row], "si") == [row])
    out = L.apply_to_rows([us_row], "us")[0]
    check("a row printed in mg/dL keeps its number", out["unit"] == "mg/dL" and out["value"] == 116.0, out)
    left = [{**row, "unresolved": "unit missing"}, {**row, "unit": None}, {**row, "unit": "furlongs"},
            {**row, "value": None}, {**row, "canonical_id": "lipoprotein_a"}, {**row, "canonical_id": None}]
    for r in left:
        check(f"left alone: {r.get('unresolved') or r.get('unit') or r.get('canonical_id') or r.get('value')}",
              L.apply_to_rows([copy.deepcopy(r)], "us") == [r])
    urea = {"biomarker_name": "Urea", "canonical_id": "urea", "unit": "mg/dL", "value": 30.0}
    check("urea never becomes BUN", L.apply_to_rows([urea], "us") == [urea])


def test_nulls():
    t = series("glucose", "mmol/L", [(None, None, None), (5.0, None, None)])
    pts = L.apply_to_trends([t], "us")[0]["data_points"]
    check("a missing value stays missing", pts[0]["value"] is None and pts[1]["value"] == 90.0, pts)


def _run():
    for name in [n for n in list(globals()) if n.startswith("test_")]:
        print(f"\n{name}")
        try:
            globals()[name]()
        except Exception as e:  # noqa: BLE001 - a crash is a failure
            import traceback
            traceback.print_exc()
            check(f"{name} raised", False, repr(e))
    if failures:
        print(f"\n{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
