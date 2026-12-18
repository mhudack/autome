"""Checks on AI-read blood test rows (HUD-28).
`python backend/services/test_blood_test_validation.py`. No database."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import blood_test_validation as V  # noqa: E402


def _row(name, value, unit):
    return {"name": name, "value": value, "unit": unit}


def _good_panel():
    return [
        _row("Total Cholesterol", 5.2, "mmol/L"),
        _row("HDL Cholesterol", 1.4, "mmol/L"),
        _row("Haemoglobin", 145, "g/L"),
        _row("Creatinine", 82, "µmol/L"),
        _row("TSH", 2.1, "mIU/L"),
        _row("Platelets", 250, "x10^9/L"),
        _row("Ferritin", 120, "ug/L"),
        _row("Glucose", 5.0, "mmol/L"),
    ]


def test_good_rows_pass():
    v = V.validate_ai_rows(_good_panel())
    assert v.dropped == [], v.dropped
    assert len(v.kept) == 8 and not v.refused


def test_us_units_pass_through_conversion():
    v = V.validate_ai_rows([
        _row("Total Cholesterol", 190, "mg/dL"),
        _row("Glucose", 95, "mg/dL"),
        _row("HbA1c", 5.4, "%"),
        _row("Platelets", 250, "K/uL"),
    ])
    assert v.dropped == [], v.dropped


def test_unknown_analyte_only_needs_a_sane_number():
    # Neko-only and unmapped metrics have no unit to check against.
    v = V.validate_ai_rows([_row("Heart age", 41, "years"), _row("Some new marker", 3.3, "zz/L")])
    assert len(v.kept) == 2


def test_non_numeric_value_is_dropped():
    for bad in ("see note", "INS", "N/A", "", None, True, "1.2-3.4", float("nan"), float("inf")):
        assert V.check_row(_row("Glucose", bad, "mmol/L")) == "value is not a number", bad


def test_qualitative_result_is_kept_as_text():
    # HUD-401: a serology printed in words keeps its words, with no value.
    for printed in ("Reactive", "Non Reactive", "non-reactive", "Negative", "Detected",
                    "Not Detected", "Positive", "Negative (<1:10)"):
        r = _row("HIV", printed, None)
        assert V.check_row(r) is None, printed
        assert r["value"] is None and r["value_text"] == printed and r["value_comparator"] is None
        assert not r.get("unresolved")
    # The words may be in value_text, as the rule parser returns them.
    r = {"name": "Hep B surface antigen", "value": None, "value_text": "Non Reactive"}
    assert V.check_row(r) is None and r["value_text"] == "Non Reactive"


def test_qualitative_text_is_bounded_and_cleaned():
    assert V.check_row(_row("HIV", "Reactive " + "x" * 80, None)) == "value is not a number"
    assert V.check_row(_row("HIV", "see note: reactive", None)) == "value is not a number"
    assert V.check_row(_row("HIV", "Negativefoo", None)) == "value is not a number"
    assert V.check_row(_row("HIV", "Negative; drop table", None)) == "value is not a number"
    assert V.check_row(_row("HIV", "Positive 1:160", None)) is None
    assert V.check_row(_row("HIV", "Undetectable", None)) is None
    r = _row("HIV", "Non\u200b Reactive", None)
    assert V.check_row(r) is None and r["value_text"] == "Non Reactive"
    # A qualitative row counts as kept, so a read of only serology isn't refused.
    v = V.validate_ai_rows([_row("HIV", "Non Reactive", None), _row("HCV", "Negative", None)])
    assert len(v.kept) == 2 and v.dropped == [] and not v.refused


def test_numeric_strings_and_limits_are_read():
    r = _row("hs-CRP", "<0.3", "mg/L")
    assert V.check_row(r) is None and r["value"] == 0.3
    r = _row("eGFR", ">90", "mL/min/1.73m^2")
    assert V.check_row(r) is None and r["value"] == 90.0
    r = _row("Platelets", "1,250", "x10^9/L")
    assert V.check_row(r) is None and r["value"] == 1250.0


def test_unrecognized_unit_is_unresolved_not_dropped():
    # TSH has no conversion from g/L; ferritin none from mmol/L. Stored as
    # printed, without a canonical id, rather than dropped.
    for r in (_row("TSH", 2.1, "g/L"), _row("Ferritin", 120, "mmol/L")):
        assert V.check_row(r) is None
        assert r["unresolved"] == V.UNRESOLVED_UNIT and r["unit"] in ("g/L", "mmol/L")
    v = V.validate_ai_rows([_row("TSH", 2.1, "g/L"), _row("Ferritin", 120, "mmol/L")])
    assert not v.kept and len(v.unresolved) == 2 and v.dropped_count == 0 and not v.refused


def test_absurd_value_is_dropped():
    # A lost decimal point, and mg/dL read with no unit as mmol/L.
    assert V.check_row(_row("Potassium", 42, "mmol/L")) == "value outside plausible range"
    assert V.check_row(_row("Glucose", 95, "mmol/L")) == "value outside plausible range"
    assert V.check_row(_row("Haemoglobin", 14.5, "g/L")) == "value outside plausible range"
    # ...but the same figure in its own unit converts and passes.
    assert V.check_row(_row("Haemoglobin", 14.5, "g/dL")) is None


def test_zero_is_a_result_and_negative_is_dropped():
    for r in (_row("Basophils", 0.0, "x10^9/L"), _row("Immature Granulocytes", 0, "%"),
              _row("Some new marker", "0.0", None), _row("CRP", 0, "mg/L")):
        assert V.check_row(r) is None and r["value"] == 0.0 and not r.get("unresolved"), r
    assert V.check_row(_row("Some new marker", -1, None)) == "value is negative"
    assert V.check_row(_row("Basophils", "-0.1", "x10^9/L")) == "value is negative"


def test_nan_and_infinity_from_json_are_dropped():
    import json
    rows = json.loads('[{"name": "Glucose", "value": NaN, "unit": "mmol/L"},'
                      ' {"name": "Glucose", "value": Infinity, "unit": "mmol/L"},'
                      ' {"name": "Glucose", "value": "-Infinity", "unit": "mmol/L"}]')
    for r in rows:
        assert V.check_row(r) == "value is not a number", r


def test_non_finite_ranges_become_none():
    r = dict(_row("Glucose", 5.0, "mmol/L"), range_low=float("nan"), range_high=float("inf"))
    assert V.check_row(r) is None
    assert r["range_low"] is None and r["range_high"] is None
    r = dict(_row("Glucose", 5.0, "mmol/L"), range_low=3.9, range_high="5.5")
    assert V.check_row(r) is None and (r["range_low"], r["range_high"]) == (3.9, 5.5)


def test_nameless_row_is_dropped():
    assert V.check_row({"name": "", "value": 1.0, "unit": None}) == "no name"
    assert V.check_row({"name": "\x00\x1b‮ ", "value": 1.0, "unit": None}) == "no name"


def test_long_name_is_dropped_and_control_characters_stripped():
    assert V.check_row(_row("x" * 81, 1.0, None)) == "name too long"
    r = _row("Gluc\x00ose‮", 5.0, "mmol/\x07L")
    assert V.check_row(r) is None
    assert "\x00" not in r["name"] and "‮" not in r["name"] and "\x07" not in r["unit"]


def test_more_rows_than_a_panel_is_refused():
    v = V.validate_ai_rows([_row("Glucose", 5.0, "mmol/L") for _ in range(V.MAX_ROWS + 1)])
    assert v.too_many_rows and v.refused and not v.kept
    assert not V.validate_ai_rows([_row("Glucose", 5.0, "mmol/L") for _ in range(V.MAX_ROWS)]).refused


def test_clean_text():
    assert V.clean_text("  Quest\x00 Diagnostics\n‮evil ", 120) == "Quest Diagnostics evil"
    assert V.clean_text("a" * 500, 120) == "a" * 120
    assert V.clean_text("\x00\x01", 120) is None and V.clean_text(None, 10) is None


def test_test_date():
    from datetime import date, datetime
    today = date(2026, 10, 10)
    assert V.valid_test_date("2026-09-30", today) == "2026-09-30"
    assert V.valid_test_date("2026-10-11", today) == "2026-10-11"      # tomorrow: time zones
    assert V.valid_test_date("2026-10-12", today) is None
    assert V.valid_test_date("2099-01-01", today) is None
    assert V.valid_test_date("1989-12-31", today) is None
    assert V.valid_test_date("2026-02-30", today) is None
    assert V.valid_test_date("30/09/2026", today) is None
    assert V.valid_test_date("Sept 30", today) is None
    assert V.valid_test_date("2026-09-30T08:00:00", today) == "2026-09-30"
    assert V.valid_test_date(datetime(2026, 9, 30, 8), today) == "2026-09-30"
    assert V.valid_test_date(date(2026, 9, 30), today) == "2026-09-30"
    assert V.valid_test_date(None, today) is None


def test_a_few_bad_rows_are_dropped_and_counted():
    rows = _good_panel() + [_row("Potassium", 42, "mmol/L")]
    v = V.validate_ai_rows(rows)
    assert len(v.kept) == 8 and v.dropped_count == 1 and v.total == 9
    assert not v.refused


def test_a_mostly_bad_read_is_refused():
    rows = _good_panel()[:3] + [
        _row("Potassium", 42, "mmol/L"),
        _row("TSH", 2.1, "g/L"),
        _row("Glucose", "n/a", "mmol/L"),
        _row("Sodium", 14, "mmol/L"),
    ]
    v = V.validate_ai_rows(rows)
    # The TSH row's unit is unrecognized: unresolved, not a failure. Three of
    # seven dropped is still more than a quarter.
    assert v.dropped_count == 3 and len(v.unresolved) == 1 and v.refused
    assert v.dropped_names == ["Potassium", "Glucose", "Sodium"], v.dropped_names


def test_all_bad_is_refused_and_empty_is_not():
    assert V.validate_ai_rows([_row("Glucose", "high", None)]).refused
    assert not V.validate_ai_rows([]).refused


def test_threshold_edge():
    # Exactly a quarter failing is kept; more than that is refused.
    good = _good_panel()[:6]
    assert not V.validate_ai_rows(good + [_row("Glucose", "x", None)] * 2).refused
    assert V.validate_ai_rows(good + [_row("Glucose", "x", None)] * 3).refused


# --- HUD-28 review round -----------------------------------------------------

US_NO_UNIT = [  # (name, value as printed on a US report, no unit)
    ("Vitamin D", 30), ("BUN", 15), ("CRP", 0.3), ("Triglycerides", 120), ("Free T4", 1.2),
]


def test_missing_unit_on_a_multi_unit_analyte_is_unresolved():
    for name, value in US_NO_UNIT:
        r = _row(name, value, None)
        assert V.check_row(r) is None, name
        assert r["unresolved"] == V.UNRESOLVED_NO_UNIT, (name, r)
        assert r["unit"] is None and r["value"] == float(value), r
    v = V.validate_ai_rows([_row(n, x, None) for n, x in US_NO_UNIT])
    assert not v.kept and len(v.unresolved) == 5 and not v.dropped and not v.refused
    assert v.total == 5


def test_missing_unit_is_inferred_from_the_reference_range():
    cases = [  # (row, inferred unit)
        (dict(_row("Vitamin D", 30, None), range_low=30, range_high=100), "ng/mL"),
        (dict(_row("BUN", 15, None), range_low=7, range_high=20), "mg/dL"),
        (dict(_row("Triglycerides", 120, None), range_low=40, range_high=150), "mg/dL"),
        (dict(_row("Free T4", 1.2, None), range_low=0.8, range_high=1.8), "ng/dL"),
        (dict(_row("Glucose", 95, None), range_low=70, range_high=99), "mg/dL"),
        (dict(_row("HbA1c", 5.4, None), range_low=4.0, range_high=5.6), "%"),
        (dict(_row("HDL", 55, None), range_low=40, range_high=80), "mg/dL"),
        # SI ranges read as SI.
        (dict(_row("Vitamin D", 75, None), range_low=50, range_high=125), "nmol/L"),
        (dict(_row("Urea", 5.0, None), range_low=2.5, range_high=7.8), "mmol/L"),
        (dict(_row("Free T4", 15, None), range_low=12, range_high=22), "pmol/L"),
    ]
    for r, unit in cases:
        assert V.check_row(r) is None, r
        assert not r.get("unresolved") and r["unit"] == unit and r.get("unit_inferred"), (r, unit)
        assert r["printed_unit"] is None, r
        assert V.breg.can_convert(V.breg.canonical_of(r["name"]), r["unit"]), r


def test_an_unclear_range_leaves_the_row_unresolved():
    # A range that fits neither scale, and one with no positive bound.
    for r in (dict(_row("Vitamin D", 30, None), range_low=1000, range_high=5000),
              dict(_row("CRP", 0.3, None), range_low=0, range_high=0)):
        assert V.check_row(r) is None and r["unresolved"] == V.UNRESOLVED_NO_UNIT, r


def test_an_inferred_unit_still_meets_the_bounds():
    r = dict(_row("BUN", 15000, None), range_low=7, range_high=20)
    assert V.check_row(r) == "value outside plausible range"


def test_single_unit_analytes_keep_a_missing_unit_as_canonical():
    for r in (_row("TSH", 2.1, None), _row("Ferritin", 120, None), _row("Sodium", 140, None),
              _row("Platelets", 250, None)):
        assert V.check_row(r) is None and not r.get("unresolved"), r
    assert "tsh" not in V.MULTI_UNIT and "ferritin" not in V.MULTI_UNIT
    assert {"vitamin_d", "urea", "c_reactive_protein", "triglycerides", "free_t4"} <= V.MULTI_UNIT


def test_widened_bounds_pass_real_extremes():
    for r in (_row("Triglycerides", 10000, "mg/dL"),      # 112.9 mmol/L
              _row("Triglycerides", 300, "mmol/L"),
              _row("Total Cholesterol", 45, "mmol/L"),
              _row("Non-HDL", 40, "mmol/L"), _row("LDL", 28, "mmol/L"), _row("HDL", 7.5, "mmol/L"),
              _row("Ferritin", 500000, "ug/L"),
              _row("White blood cells", 1200, "x10^9/L"), _row("White blood cells", 0.02, "x10^9/L"),
              _row("Platelets", 4000, "x10^9/L"),
              _row("Creatinine", 3200, "umol/L"), _row("Bilirubin", 1300, "umol/L"),
              _row("Total Protein", 180, "g/L"),
              _row("Sodium", 85, "mmol/L"), _row("Sodium", 210, "mmol/L"),
              _row("Potassium", 0.9, "mmol/L"), _row("Potassium", 14, "mmol/L"),
              _row("Vitamin D", 1800, "nmol/L"), _row("Albumin", 7, "g/L")):
        assert V.check_row(r) is None, r


def test_widened_bounds_still_catch_unit_errors():
    for r in (_row("Triglycerides", 12000, "mmol/L"),     # mg/dL labeled mmol/L
              _row("Total Cholesterol", 190, "mmol/L"),
              _row("Ferritin", 2000000, "ug/L"),
              _row("White blood cells", 4500, "x10^9/L"),  # per uL read as x10^9/L
              _row("Platelets", 250000, "x10^9/L"),
              _row("Creatinine", 1.0, "umol/L"),           # mg/dL labeled umol/L
              _row("Sodium", 14, "mmol/L"), _row("Potassium", 42, "mmol/L"),
              _row("Vitamin D", 3000, "nmol/L"), _row("Albumin", 4.2, "g/L"),
              _row("Glucose", 95, "mmol/L"), _row("HbA1c", 5.4, "mmol/mol"),
              _row("Haemoglobin", 14.5, "g/L"), _row("Testosterone", 600, "nmol/L")):
        assert V.check_row(r) == "value outside plausible range", r


def test_unresolved_rows_do_not_count_toward_refusal():
    good = _good_panel()[:2]
    odd = [_row("TSH", 2.1, "g/L"), _row("Vitamin D", 30, None), _row("BUN", 15, None),
           _row("Ferritin", 120, "mmol/L"), _row("CRP", 0.3, None)]
    v = V.validate_ai_rows(good + odd)
    assert len(v.kept) == 2 and len(v.unresolved) == 5 and v.dropped_count == 0 and not v.refused
    # A read that is entirely unresolved is still stored as printed.
    assert not V.validate_ai_rows(odd).refused


def test_quarter_policy_counts_only_suspicious_failures():
    good = _good_panel()[:4]
    unresolved = [_row("Vitamin D", 30, None)] * 4
    bad = [_row("Potassium", 42, "mmol/L"), _row("Glucose", "n/a", "mmol/L"), _row("Sodium", 1e9, "mmol/L")]
    # 3 of 11 (27%) dropped: refused.
    v = V.validate_ai_rows(good + unresolved + bad)
    assert v.dropped_count == 3 and v.total == 11 and v.refused
    # 2 of 10 (20%) dropped: stored.
    v = V.validate_ai_rows(good + unresolved + bad[:2])
    assert v.dropped_count == 2 and v.total == 10 and not v.refused


def test_dropped_names_and_count_are_returned():
    rows = _good_panel() + [_row("Potassium", 42, "mmol/L"),
                            _row("Glu​cose", "high", None), _row("", 1.0, None)]
    v = V.validate_ai_rows(rows)
    assert v.dropped_count == 3
    assert v.dropped_names == ["Potassium", "Glucose"], v.dropped_names
    big = V.validate_ai_rows([_row("Glucose", 5.0, "mmol/L")] * (V.MAX_ROWS + 1))
    assert big.dropped_names == [] and big.dropped_count == V.MAX_ROWS + 1


def test_cap_still_200_rows():
    assert V.MAX_ROWS == 200


def test_invisible_characters_are_removed_before_the_checks():
    for name in ("Glu​cose", "Glu‍cose", "﻿Glucose", "Glu⁠cose", "Glu­cose",
                 "Glu‮cose", "Ｇｌｕｃｏｓｅ"):
        r = _row(name, 5000, "mmol/L")
        assert V.check_row(r) == "value outside plausible range", name
        r = _row(name, 5.0, "mmol/L")
        assert V.check_row(r) is None and r["name"] == "Glucose", (name, r["name"])
    assert V.clean_name("Glu​cose") == "Glucose"
    assert V.clean_name("Vitamin D") == "Vitamin D"
    assert V.clean_name(None) is None


def test_clean_text_keeps_unit_superscripts_meaningful():
    assert V.clean_text("×10⁹/L", 40) == "×10^9/L"
    assert V.clean_text("mL/min/1.73m²", 40) == "mL/min/1.73m^2"
    assert V.check_row(_row("Platelets", 250, "×10⁹/L")) is None
    r = _row("eGFR", 90, "mL/min/1.73m²")
    assert V.check_row(r) is None and not r.get("unresolved"), r


def test_magnitude_cap():
    assert V.check_row(_row("Some new marker", 1e308, None)) == "value outside magnitude cap"
    assert V.check_row(_row("Some new marker", "1e30", None)) == "value outside magnitude cap"
    assert V.check_row(_row("Some new marker", 1e-9, None)) == "value outside magnitude cap"
    assert V.check_row(_row("Some new marker", 1e7, None)) is None
    assert V.check_row(_row("Some new marker", 1e-6, None)) is None
    r = dict(_row("Glucose", 5.0, "mmol/L"), range_low=1e-300, range_high=1e308)
    assert V.check_row(r) is None and r["range_low"] is None and r["range_high"] is None
    r = dict(_row("CRP", 1.0, "mg/L"), range_low=0, range_high=5)
    assert V.check_row(r) is None and (r["range_low"], r["range_high"]) == (0.0, 5.0)
    # Before the per-analyte bound: an unknown analyte has none.
    assert V.check_row(_row("Heart age", 1e8, "years")) == "value outside magnitude cap"


def test_overflow_is_not_a_crash():
    assert V.parse_value(10 ** 400) is None
    assert V.check_row(_row("Glucose", 10 ** 400, "mmol/L")) == "value is not a number"
    assert V.check_row(dict(_row("Glucose", 5.0, "mmol/L"), range_high=10 ** 400)) is None
    assert V.parse_value("1e999") is None


def test_number_formats():
    good = {"5": 5.0, "5.25": 5.25, ".5": 0.5, "1e3": 1000.0, "2.5E-2": 0.025, "<0.3": 0.3,
            ">= 90": 90.0, "<=5": 5.0, "1,250": 1250.0, "12,345,678.9": 12345678.9, " 42 ": 42.0}
    for s, v in good.items():
        assert V.parse_value(s) == v, (s, V.parse_value(s))
    for s in ("1,5", "1,50", "12,34", "1,2345", "1_000", "١٢", "１２", "5٣", "1e1000x",
              "1e1234", "0x10", "5 mg", "~5", "5.", "1.2.3", "", " ", "+-5", "<", "<<5", "1,000,00"):
        assert V.parse_value(s) is None, s


def test_resolver_argument_is_used():
    seen = []

    def resolver(name, unit=None):
        seen.append(name)
        return "glucose" if name == "Blood Sugar Fasting" else None
    # The seed map doesn't know the name, so without the resolver it is an
    # unknown analyte and nothing checks its scale.
    assert V.check_row(_row("Blood Sugar Fasting", 95, "mmol/L")) is None
    v = V.validate_ai_rows([_row("Blood Sugar Fasting", 95, "mmol/L"),
                            _row("Blood Sugar Fasting", 95, "mg/dL")], resolver=resolver)
    assert v.dropped_count == 1 and len(v.kept) == 1 and seen == ["Blood Sugar Fasting"] * 2
    # Default is the seed-only map.
    assert V.validate_ai_rows([_row("Blood Sugar Fasting", 95, "mmol/L")]).dropped_count == 0


class _AliasConn:
    """The alias table, read-only; any write is an error."""
    def __init__(self, aliases):
        self.aliases = aliases
        self.selects = 0

    def execute(self, sql, params=()):
        assert sql.lstrip().upper().startswith("SELECT"), sql
        self.selects += 1
        rows = [{"raw_name": k, "canonical_id": v} for k, v in self.aliases.items()]

        class R:
            def fetchall(_):
                return rows
        return R()


def test_db_resolver_reads_aliases_without_writing():
    conn = _AliasConn({"bsf": "glucose", "vit d 25 oh": "vitamin_d"})
    resolve = V.db_resolver(conn)
    assert resolve("BSF") == "glucose"                     # exact, case-insensitive
    assert resolve("Vit D, 25-OH") == "vitamin_d"          # normalized
    assert resolve("Glucose") == "glucose"                 # seed map
    assert resolve("Totally unknown") is None and resolve("") is None
    assert conn.selects == 1                               # loaded once
    v = V.validate_ai_rows([_row("BSF", 95, "mmol/L"), _row("Vit D, 25-OH", 30, None)],
                           resolver=V.db_resolver(_AliasConn({"bsf": "glucose", "vit d 25 oh": "vitamin_d"})))
    assert v.dropped_names == ["BSF"] and len(v.unresolved) == 1


def test_resolution_is_unit_aware():
    """A differential printed as a percentage is the percent analyte, as
    storage files it, whichever resolver validation uses."""
    for resolver in (None, V.db_resolver(_AliasConn({"immature granulocytes": "immature_granulocytes_absolute",
                                                      "neutrophils": "neutrophils_absolute"}))):
        rows = [_row("Immature Granulocytes", 0, "%"), _row("Neutrophils", 57, "%"),
                _row("Neutrophils", 3.5, "x10^9/L")]
        v = V.validate_ai_rows(rows, resolver=resolver)
        assert v.dropped == [] and not v.unresolved and len(v.kept) == 3, (resolver, v)
    resolve = V.db_resolver(_AliasConn({"immature granulocytes": "immature_granulocytes_absolute"}))
    assert resolve("Immature Granulocytes", "%") == "immature_granulocyte_percent"
    assert resolve("Immature Granulocytes", "x10^9/L") == "immature_granulocytes_absolute"
    assert resolve("Immature Granulocytes") == "immature_granulocytes_absolute"
    # Seed-map fallback is unit-aware too.
    assert V.db_resolver(_AliasConn({}))("Neutrophils", "%") == "neutrophil_percent"


def test_resolver_receives_the_unit():
    seen = []

    def resolver(name, unit=None):
        seen.append((name, unit))
        return None
    V.validate_ai_rows([_row("Whatever", 1, "%"), _row("Other", 2, None)], resolver=resolver)
    assert seen == [("Whatever", "%"), ("Other", None)], seen


def test_non_dict_rows_are_dropped():
    v = V.validate_ai_rows(["Glucose 5.0", None, _row("Glucose", 5.0, "mmol/L")])
    assert v.dropped_count == 2 and len(v.kept) == 1


# --- HUD-28 physician review: unit inference -----------------------------------

def _unresolved(name, value, lo, hi):
    r = dict(_row(name, value, None), range_low=lo, range_high=hi)
    assert V.check_row(r) is None, r
    return r


def test_single_bounds_are_never_read():
    # One printed bound fits too many scales: UK vitamin D ">=25 nmol/L" was
    # read as ng/mL; Quest RBC folate ">280 ng/mL" and serum folate ">5.9
    # ng/mL" as nmol/L; and CRP 0-0.5 has only the one positive bound.
    for name, value, lo, hi in (("Vitamin D", 60, 25, None), ("Red Cell Folate", 600, 280, None),
                                ("Folate", 12, 5.9, None), ("Triglycerides", 120, None, 150),
                                ("HDL", 55, 40, None), ("CRP", 0.3, 0, 0.5)):
        r = _unresolved(name, value, lo, hi)
        assert r["unresolved"] == V.UNRESOLVED_NO_UNIT and r["unit"] is None, r
        assert not r["unit_inferred"], r


def test_female_testosterone_is_not_inferred():
    r = _unresolved("Testosterone", 20, 2, 45)
    assert r["unresolved"] == V.UNRESOLVED_NO_UNIT, r
    assert V.infer_unit("testosterone", 2, 45) is None
    assert V.infer_unit("testosterone", 264, 916) is None   # male ng/dL: dropped too


def test_folate_is_not_inferred():
    # Labcorp RBC folate 498-1590 ng/mL fit nmol/L.
    assert _unresolved("Red Cell Folate", 900, 498, 1590)["unresolved"] == V.UNRESOLVED_NO_UNIT
    assert _unresolved("Folate", 12, 5.9, 24.8)["unresolved"] == V.UNRESOLVED_NO_UNIT
    assert V.infer_unit("red_cell_folate", 340, 1500) is None


def test_dutch_hemoglobin_and_mchc_in_mmol_are_not_read_as_g_dl():
    r = _unresolved("Hemoglobin", 9.2, 8.5, 11.0)
    assert r["unresolved"] == V.UNRESOLVED_NO_UNIT, r
    r = _unresolved("MCHC", 21.0, 19.5, 22.5)
    assert r["unresolved"] == V.UNRESOLVED_NO_UNIT, r


def test_both_bounds_must_fit():
    # The high bound fits ng/mL (100 -> 250 nmol/L, typical 175) but the low
    # (3 -> 7.5, typical 62) fits nothing.
    assert V.infer_unit("vitamin_d", 3, 100) is None
    assert V.infer_unit("vitamin_d", 30, 100) == "ng/mL"
    assert V.infer_unit("vitamin_d", 50, 125) == "nmol/L"


def test_one_factor_is_one_fit():
    # ug/L and ng/mL convert at the same factor: they must not count as two
    # candidates (which made every folate range "ambiguous" by accident), and
    # two units with different factors that both fit are still ambiguous.
    saved = dict(V.TYPICAL_SI_RANGES)
    try:
        V.TYPICAL_SI_RANGES["folate_serum"] = (7.0, 45.0)
        assert V.infer_unit("folate_serum", 3.0, 20.0) in ("ug/L", "ng/mL")
    finally:
        V.TYPICAL_SI_RANGES.clear(); V.TYPICAL_SI_RANGES.update(saved)
    # Magnesium in mg/dL (x0.4114) and mEq/L (x0.5) both fit 1.6-2.3.
    assert V.infer_unit("magnesium", 1.6, 2.3) is None


def test_insulin_with_no_unit_is_unresolved():
    assert "insulin" in V.ALWAYS_AMBIGUOUS
    for lo, hi in ((None, None), (2.6, 24.9), (18, 173)):
        r = _unresolved("Insulin", 8, lo, hi)
        assert r["unresolved"] == V.UNRESOLVED_NO_UNIT and not r["unit_inferred"], r
    r = _row("Insulin", 55, "pmol/L")
    assert V.check_row(r) is None and r["unresolved"] == V.UNRESOLVED_UNIT, r
    r = _row("Insulin", 8, "uIU/mL")
    assert V.check_row(r) is None and not r.get("unresolved"), r


def test_urea_in_mg_dl_is_read_by_name():
    # "Urea" in mg/dL is urea (x0.1665); BUN in mg/dL is nitrogen (x0.357).
    r = dict(_row("Urea", 30, None), range_low=15, range_high=45)
    assert V.check_row(r) is None and r["unit"] == "mg/dL" and r["unit_inferred"], r
    r = dict(_row("BUN", 15, None), range_low=7, range_high=20)
    assert V.check_row(r) is None and r["unit"] == "mg/dL" and r["unit_inferred"], r
    # A urea in mg/dL of 250 is 41.6 mmol/L as urea: plausible. As BUN it
    # would be 89 and still pass, so the bound is checked with the name.
    assert V.check_row(_row("Urea", 250, "mg/dL")) is None
    assert V.check_row(_row("Urea Nitrogen (BUN)", 400, "mg/dL")) == "value outside plausible range"
    assert V.check_row(_row("Urea", 400, "mg/dL")) is None   # 66.6 mmol/L


def test_tpo_units_and_percent_spelled_out():
    for unit in ("kIU/L", "kU/L", "IU/mL"):
        r = _row("TPO Antibodies", 12, unit)
        assert V.check_row(r) is None and not r.get("unresolved"), (unit, r)
    r = _row("Lymphocytes", 31, "percent")
    assert V.check_row(r) is None and not r.get("unresolved"), r
    assert V.breg.canonical_of("Lymphocytes", "percent") == "lymphocyte_percent"


def test_differential_bounds():
    # A count printed as cells/uL under a x10^9/L label: 3477 is not a count.
    assert V.check_row(_row("Neutrophils", 3477, "x10^9/L")) == "value outside plausible range"
    assert V.check_row(_row("Neutrophils", 3477, "cells/uL")) is None
    # A "Lymphocyte %" printed with a count unit is the count, and meets the
    # count's bounds, not the percentage's.
    r = _row("Lymphocyte %", 1.9, "x10^9/L")
    assert V.check_row(r) is None and not r.get("unresolved"), r
    assert V.breg.canonical_of("Lymphocyte %", "x10^9/L") == "lymphocytes_absolute"
    assert V.check_row(_row("Lymphocyte %", 3477, "x10^9/L")) == "value outside plausible range"
    # Percent analytes: 0 to 100.
    for name in ("Neutrophils", "Lymphocytes", "Monocytes", "Eosinophils", "Basophils", "RDW",
                 "Transferrin Saturation", "Immature Granulocytes"):
        assert V.check_row(_row(name, 140, "%")) == "value outside plausible range", name
        assert V.check_row(_row(name, 12, "%")) is None, name
    for cid, entry in V.breg.REGISTRY.items():
        if entry[2] == "%":
            lo, hi = V.PLAUSIBLE_RANGES[cid]
            assert lo >= 0 and hi <= 100, cid


def test_immature_granulocyte_loinc():
    assert V.breg.REGISTRY["immature_granulocytes_absolute"][1] == "51584-1"
    assert V.breg.REGISTRY["immature_granulocyte_percent"][1] == "71695-1"


# --- comparators, unit_inferred and stored_fields -------------------------------

def test_comparator_is_kept():
    cases = {"<0.30": (0.3, "<"), "< 5": (5.0, "<"), ">90": (90.0, ">"), ">=90": (90.0, ">="),
             "<=1": (1.0, "<="), "\u22645": (5.0, "<="), "\u2265 60": (60.0, ">="),
             "< or = 5": (5.0, "<="), "4.2": (4.2, None), 4.2: (4.2, None), "x": (None, None)}
    for raw, want in cases.items():
        assert V.parse_value_with_comparator(raw) == want, (raw, V.parse_value_with_comparator(raw))
    r = _row("CRP", "<5", "mg/L")
    assert V.check_row(r) is None and r["value"] == 5.0 and r["value_comparator"] == "<", r
    assert V.stored_fields(r) == {"original_unit": "mg/L", "unit_inferred": False, "value_comparator": "<",
                                "flag_critical": False}
    v = V.validate_ai_rows([_row("hs-CRP", "<0.30", "mg/L"), _row("Glucose", 5.0, "mmol/L")])
    assert [k["value_comparator"] for k in v.kept] == ["<", None]


def test_inferred_unit_keeps_the_printed_unit_as_none():
    r = dict(_row("Vitamin D", 30, None), range_low=30, range_high=100)
    assert V.check_row(r) is None
    assert r["unit"] == "ng/mL" and r["printed_unit"] is None
    assert V.stored_fields(r) == {"original_unit": None, "unit_inferred": True, "value_comparator": None,
                                "flag_critical": False}


def test_critical_is_a_json_true_only():
    """HUD-95: the AI read's critical marker is stored only as a real True."""
    for given, want in ((True, True), (False, False), ("true", False), (1, False), (None, False)):
        r = dict(_row("Potassium", 6.8, "mmol/L"), critical=given)
        assert V.check_row(r) is None and r["critical"] is want, (given, r)
        assert V.stored_fields(r)["flag_critical"] is want, given
    rows = V.resolve_rule_rows([dict(_row("Potassium", 6.8, "mmol/L"), critical=True),
                                _row("Sodium", 140, "mmol/L")]).rows
    assert [V.stored_fields(r)["flag_critical"] for r in rows] == [True, False], rows


def test_comparator_of_text():
    for text, want in (("<0.30", "<"), ("> 2000", ">"), ("< or = 5", "<="), ("\u22655", ">="),
                       ("5.0 H", None), ("Non Reactive", None), (None, None), ("<", None)):
        assert V.comparator_of_text(text) == want, (text, V.comparator_of_text(text))


# --- rule rows -----------------------------------------------------------------

def test_resolve_rule_rows():
    rows = [
        {"name": "Glucose", "value": 5.0, "unit": "mmol/L", "range_low": 3.9, "range_high": 5.6},
        # No unit, a US range: read as mg/dL, never as SI.
        {"name": "Vitamin D", "value": 30.0, "unit": None, "range_low": 30.0, "range_high": 100.0},
        # No unit and no range: unresolved, not stored as 30 nmol/L.
        {"name": "Vitamin D", "value": 30.0, "unit": None},
        # Units the registry can't convert: unresolved, never canonical.
        {"name": "Insulin", "value": 55.0, "unit": "pmol/L"},
        {"name": "WBC", "value": 6200.0, "unit": "/uL"},
        {"name": "Insulin", "value": 8.0, "unit": None},
        {"name": "TPO Antibodies", "value": 12.0, "unit": "kIU/L"},
        # A censored value keeps its comparator from value_text.
        {"name": "CRP", "value": 5.0, "value_text": "<5", "unit": "mg/L"},
        # Implausible: never dropped, stored as printed (HUD-81).
        {"name": "Glucose", "value": 900.0, "unit": "mmol/L"},
        # Words, not a number (HUD-401): kept as value NULL + value_text.
        {"name": "HIV", "value": None, "value_text": "Non Reactive", "unit": None},
        # No number and not a result in words: dropped.
        {"name": "Glucose", "value": None, "value_text": "INS", "unit": None},
    ]
    out = V.resolve_rule_rows(rows)
    assert out.dropped == [("Glucose", "value is not a number")], out.dropped
    assert len(out.rows) == 10
    assert out.rows[9]["value"] is None and out.rows[9]["value_text"] == "Non Reactive"
    assert not out.rows[9].get("unresolved") and out.rows[9]["value_comparator"] is None
    by = out.rows
    assert not by[0].get("unresolved") and not by[0]["unit_inferred"]
    assert by[1]["unit"] == "ng/mL" and by[1]["unit_inferred"] and not by[1].get("unresolved")
    assert V.stored_fields(by[1])["original_unit"] is None
    assert by[2]["unresolved"] == V.UNRESOLVED_NO_UNIT
    assert by[3]["unresolved"] == V.UNRESOLVED_UNIT and by[4]["unresolved"] == V.UNRESOLVED_UNIT
    assert by[5]["unresolved"] == V.UNRESOLVED_NO_UNIT
    assert not by[6].get("unresolved")
    assert by[7]["value_comparator"] == "<" and by[7]["value"] == 5.0
    assert by[8]["unresolved"] == V.UNRESOLVED_IMPLAUSIBLE and by[8]["value"] == 900.0
    assert len(out.unresolved) == 5 and len(out.inferred) == 1


def test_rule_rows_get_the_ai_caps():
    """HUD-81: a rule row past the magnitude cap is dropped, as an AI row is;
    one outside the plausible bounds is stored as printed, never dropped; a
    real extreme inside the bounds is kept as it is."""
    rows = [
        {"name": "Glucose", "value": 1e308, "unit": "mmol/L"},
        {"name": "Ferritin", "value": 2e7, "unit": "ug/L"},
        {"name": "Glucose", "value": "nan", "unit": "mmol/L"},
        {"name": "Glucose", "value": float("inf"), "unit": "mmol/L"},
        {"name": "Glucose", "value": 1e-9, "unit": "mmol/L"},
        # Real extremes: DKA glucose, a leukemic white count, hemochromatosis ferritin.
        {"name": "Glucose", "value": 55.0, "unit": "mmol/L"},
        {"name": "WBC", "value": 400.0, "unit": "x10^9/L"},
        {"name": "Ferritin", "value": 90000.0, "unit": "ug/L"},
        # mg/dL glucose 1000 converts to 55.5 mmol/L: kept.
        {"name": "Glucose", "value": 1000.0, "unit": "mg/dL"},
        # Implausible once converted: stored as printed, in its printed unit.
        {"name": "Glucose", "value": 5000.0, "unit": "mg/dL"},
        {"name": "Potassium", "value": 45.0, "unit": "mmol/L"},
        # Zero is a result.
        {"name": "CRP", "value": 0.0, "unit": "mg/L"},
    ]
    out = V.resolve_rule_rows(rows)
    reasons = [r for _, r in out.dropped]
    assert reasons == ["value outside magnitude cap", "value outside magnitude cap",
                       "value is not a number", "value is not a number",
                       "value outside magnitude cap"], out.dropped
    assert len(out.rows) == 7, out.rows
    kept = [r for r in out.rows if not r.get("unresolved")]
    assert [r["value"] for r in kept] == [55.0, 400.0, 90000.0, 1000.0, 0.0], kept
    odd = [r for r in out.rows if r.get("unresolved")]
    assert [(r["value"], r["unit"], r["unresolved"]) for r in odd] == [
        (5000.0, "mg/dL", V.UNRESOLVED_IMPLAUSIBLE), (45.0, "mmol/L", V.UNRESOLVED_IMPLAUSIBLE)], odd


def test_plain_urea_in_mg_dl_with_no_range_is_ambiguous():
    """HUD-81: "Urea" in mg/dL with no printed range is urea to a European
    lab and BUN to a US one, 2.1x apart: stored as printed. A range high or
    a name that says nitrogen settles it."""
    for row in (_row("Urea", 30, "mg/dL"), dict(_row("Urea", 30, "mg/dL"), range_low=15)):
        assert V.check_row(row) is None and row["unresolved"] == V.UNRESOLVED_AMBIGUOUS, row
    r = dict(_row("Urea", 30, "mg/dL"), range_low=15, range_high=45)
    assert V.check_row(r) is None and not r.get("unresolved"), r
    r = dict(_row("Urea", 14, "mg/dL"), range_low=6, range_high=20)
    assert V.check_row(r) is None and not r.get("unresolved"), r
    for name in ("BUN", "Urea Nitrogen", "Blood Urea Nitrogen", "Urea Nitrogen (BUN)"):
        r = _row(name, 14, "mg/dL")
        assert V.check_row(r) is None and not r.get("unresolved"), name
    # mmol/L, the canonical unit, needs no range.
    r = _row("Urea", 5.0, "mmol/L")
    assert V.check_row(r) is None and not r.get("unresolved"), r
    # The rule parser's rows get the same reading.
    out = V.resolve_rule_rows([{"name": "Urea", "value": 30.0, "unit": "mg/dL"},
                               {"name": "Urea", "value": 30.0, "unit": "mg/dL", "range_high": 45.0}])
    assert out.rows[0]["unresolved"] == V.UNRESOLVED_AMBIGUOUS and not out.rows[1].get("unresolved")


def test_resolve_rule_rows_uses_the_resolver_with_the_unit():
    seen = []

    def resolver(name, unit=None):
        seen.append((name, unit))
        return "insulin" if name == "Fasting Insulin" else None
    out = V.resolve_rule_rows([{"name": "Fasting Insulin", "value": 8.0, "unit": None},
                               {"name": "Mystery", "value": 1.0, "unit": "zz"}], resolver=resolver)
    assert seen == [("Fasting Insulin", None), ("Mystery", "zz")], seen
    assert out.rows[0]["unresolved"] == V.UNRESOLVED_NO_UNIT
    assert not out.rows[1].get("unresolved")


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
