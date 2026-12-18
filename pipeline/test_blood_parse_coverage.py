#!/usr/bin/env python3
"""Critical flags, Quest site codes and the parse-coverage signal (HUD-28).

* A critical or panic flag (HH, LL, CH, CL, "Critical Low", "(H)", "*H",
  "Panic High", "Alert") maps to H, L or A, in every US layout. A token in
  the flag slot that nobody anticipated costs the flag, never the row.
* A Quest row ending in a letters-only site code ("EN", "AMD") parses like
  one ending in "Z4M", and the code slot never takes a unit or a flag.
* Every layout parser reports `unparsed_rows`: lines in its results section
  that look like a result and that it could not read. It is 0 on every
  corpus fixture, and a parse that loses a third of a report says so, which
  is what sends the upload to the AI reader instead of storing part of it.

    .venv/bin/python pipeline/test_blood_parse_coverage.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pipeline.blood_test_parser as P  # noqa: E402

FIXTURES = ROOT / "pipeline" / "fixtures" / "blood"
UNKNOWN = "unknown_two_column_screening"

QUEST_HEAD = "Report Status: Final\nQuest Diagnostics\nTest Name In Range Out Of Range Reference Range Lab\n"
V2_HEAD = ("Laboratory Corporation of America\nCurrent Result and Flag\n"
           "Test Current Result and Flag Previous Result and Date Units Reference Interval\n")
V1_HEAD = "Labcorp\nTESTS RESULT FLAG UNITS REFERENCE INTERVAL LAB\n"
MYCHART_HEAD = "Test Details - MyChart\n"
COLUMNAR_HEAD = "Test Result Flag Units Reference Interval\n"


def _one(text):
    r = P.parse_blood_test_text(text)
    assert len(r["biomarkers"]) == 1, (text, r["biomarkers"], r["unparsed_samples"])
    return r["biomarkers"][0]


# --- Critical flags ------------------------------------------------------------

def test_quest_critical_flags():
    for printed, want in (("HH", "H"), ("LL", "L"), ("CH", "H"), ("CL", "L"), ("AA", "A"),
                          ("(H)", "H"), ("(L)", "L"), ("*H", "H"), ("*L", "L"),
                          ("Critical High", "H"), ("CRITICAL LOW", "L"), ("Critical", "A"),
                          ("Panic High", "H"), ("PANIC LOW", "L"), ("Alert", "A"),
                          ("H", "H"), ("L", "L"), ("A", "A")):
        b = _one(QUEST_HEAD + f"POTASSIUM 6.8 {printed} 3.5-5.3 mmol/L Z4M\n")
        assert (b["value"], b["unit"], b["range_low"], b["range_high"], b["flag"]) == \
            (6.8, "mmol/L", 3.5, 5.3, want), (printed, b)


def test_labcorp_v2_critical_flags():
    for printed, want in (("Critical Low", "L"), ("Critical High", "H"), ("Critical", "A"),
                          ("Alert", "A"), ("LL", "L"), ("Panic Low", "L")):
        b = _one(V2_HEAD + f"Calcium 01 6.4 {printed} 9.4 02/10/2025 mg/dL 8.7-10.2\n")
        assert (b["name"], b["value"], b["unit"], b["flag"]) == ("Calcium", 6.4, "mg/dL", want), (printed, b)
        # and without a previous result
        b = _one(V2_HEAD + f"Calcium 01 6.4 {printed} mg/dL 8.7-10.2\n")
        assert (b["value"], b["unit"], b["flag"]) == (6.4, "mg/dL", want), (printed, b)


def test_labcorp_v1_critical_flags():
    for printed, want in (("Critical High", "H"), ("Critical Low", "L"), ("HH", "H"),
                          ("Critical", "A"), ("Alert", "A")):
        b = _one(V1_HEAD + f"Potassium, Serum 6.9 {printed} mmol/L 3.5 - 5.2 01\n")
        assert (b["value"], b["unit"], b["flag"]) == (6.9, "mmol/L", want), (printed, b)


def test_mychart_critical_flags():
    for printed, want in (("(H)", "H"), ("(L)", "L"), ("Critical", "A"), ("Critical High", "H"),
                          ("Panic Low", "L"), ("HH", "H"), ("H", "H"), ("High", "H")):
        b = _one(MYCHART_HEAD + "Potassium\nNormal range: 3.5 - 5.1 mmol/L\n"
                 f"Value 6.9 mmol/L {printed}\n3.5 5.1\n")
        assert (b["name"], b["value"], b["unit"], b["flag"]) == ("Potassium", 6.9, "mmol/L", want), (printed, b)


def test_columnar_critical_flags():
    for printed, want in (("LL", "L"), ("HH", "H"), ("* HIGH", "H"), ("*L", "L"),
                          ("CL", "L"), ("Critical Low", "L"), ("(H)", "H")):
        b = _one(COLUMNAR_HEAD + f"Sodium 121 {printed} mmol/L 135 - 145\n")
        assert (b["value"], b["unit"], b["flag"]) == (121, "mmol/L", want), (printed, b)


def test_critical_is_kept_beside_the_direction():
    """HUD-95: HH, LL, CH, CL, AA and Critical/Panic keep their direction in
    flag and set critical; a plain or asterisked H, Abnormal and Alert don't."""
    for printed, flag, critical in (
            ("HH", "H", True), ("LL", "L", True), ("CH", "H", True), ("CL", "L", True),
            ("AA", "A", True), ("Critical High", "H", True), ("CRITICAL LOW", "L", True),
            ("Critical", "A", True), ("Panic High", "H", True), ("PANIC LOW", "L", True),
            ("H", "H", False), ("L", "L", False), ("A", "A", False), ("*H", "H", False),
            ("(H)", "H", False), ("Alert", "A", False)):
        b = _one(QUEST_HEAD + f"POTASSIUM 6.8 {printed} 3.5-5.3 mmol/L Z4M\n")
        assert (b["flag"], b["critical"]) == (flag, critical), (printed, b)
        assert type(b["flag"]) is str, printed  # a plain string, not the parser's _Flag
    for text, critical in (
            (V2_HEAD + "Calcium 01 6.4 Critical Low 9.4 02/10/2025 mg/dL 8.7-10.2\n", True),
            (V2_HEAD + "Calcium 01 6.4 L 9.4 02/10/2025 mg/dL 8.7-10.2\n", False),
            (V1_HEAD + "Potassium, Serum 6.9 HH mmol/L 3.5 - 5.2 01\n", True),
            (MYCHART_HEAD + "Potassium\nNormal range: 3.5 - 5.1 mmol/L\nValue 6.9 mmol/L Panic Low\n3.5 5.1\n", True),
            (MYCHART_HEAD + "Potassium\nNormal range: 3.5 - 5.1 mmol/L\nValue 6.9 mmol/L High\n3.5 5.1\n", False),
            (COLUMNAR_HEAD + "Sodium 121 * LL mmol/L 135 - 145\n", True),
            (COLUMNAR_HEAD + "Sodium 121 mmol/L 135 - 145\n", False)):
        assert _one(text)["critical"] is critical, text
    # "Cl" (chloride) is a name, never the CL flag: a flag sits after the value.
    for text in (COLUMNAR_HEAD + "Cl 101 mmol/L 98 - 107\n",
                 QUEST_HEAD + "CL 101 98-110 mmol/L Z4M\n"):
        b = _one(text)
        assert (b["value"], b["flag"], b["critical"]) == (101, None, False), (text, b)
    # The previous result's critical flag on a Labcorp row is not this one's.
    b = _one(V2_HEAD + "Calcium 01 9.4 6.4 Critical Low 02/10/2025 mg/dL 8.7-10.2\n")
    assert (b["value"], b["flag"], b["critical"]) == (9.4, None, False), b


def test_corpus_fixtures_carry_critical_markers():
    want = {
        "quest_lipid_cmp_cbc": ("POTASSIUM", True),
        "labcorp_lipid_cmp_cbc": ("Calcium", True),
        "epic_mychart_printout": ("Potassium", True),
        "mixed_si_conventional_units": ("Sodium", True),
    }
    for fixture, (name, critical) in want.items():
        rows = P.parse_blood_test_pdf(FIXTURES / f"{fixture}.pdf")["biomarkers"]
        assert [b["critical"] for b in rows if b["name"] == name] == [critical], fixture
        assert sum(1 for b in rows if b["critical"]) >= 1, fixture


def test_unknown_flag_costs_the_flag_not_the_row():
    cases = (
        QUEST_HEAD + "POTASSIUM 6.8 CRX 3.5-5.3 mmol/L Z4M\n",
        V1_HEAD + "Potassium, Serum 6.9 Crx mmol/L 3.5 - 5.2 01\n",
        V2_HEAD + "Calcium 01 6.4 Crx 9.4 02/10/2025 mg/dL 8.7-10.2\n",
        V2_HEAD + "Calcium 01 6.4 Crx mg/dL 8.7-10.2\n",
        MYCHART_HEAD + "Potassium\nNormal range: 3.5 - 5.1 mmol/L\nValue 6.9 mmol/L Crx\n",
        COLUMNAR_HEAD + "Sodium 121 Crx mmol/L 135 - 145\n",
    )
    for text in cases:
        b = _one(text)
        assert b["flag"] is None and b["unit"] in ("mmol/L", "mg/dL") and b["value"] in (6.8, 6.9, 6.4, 121), b


def test_corpus_fixtures_carry_critical_flags():
    """The corpus prints a critical flag in each US layout, and it parses."""
    want = {
        "quest_lipid_cmp_cbc": ("POTASSIUM", 6.8, "H"),
        "labcorp_lipid_cmp_cbc": ("Calcium", 6.4, "L"),
        "epic_mychart_printout": ("Potassium", 6.9, "A"),
        "mixed_si_conventional_units": ("Sodium", 121, "L"),
    }
    for fixture, (name, value, flag) in want.items():
        rows = P.parse_blood_test_pdf(FIXTURES / f"{fixture}.pdf")["biomarkers"]
        got = [(b["value"], b["flag"]) for b in rows if b["name"] == name]
        assert got == [(value, flag)], (fixture, got)


# --- Quest site codes -----------------------------------------------------------

def test_site_code_slot_never_takes_a_unit_or_flag():
    # A unit in capitals at the end of a row without a site code is the unit.
    assert P._quest_row("TSH 2.1 0.4-4.5 MIU") == (["TSH"], "2.1", "MIU", "0.4-4.5", None)
    assert P._quest_row("INSULIN 6 2-20 UIU") == (["INSULIN"], "6", "UIU", "2-20", None)
    # A flag is a flag, wherever the code would be.
    assert P._quest_row("POTASSIUM 6.8 HH") == (["POTASSIUM"], "6.8", None, None, "H")
    # Letters-only and letter-digit codes both go.
    for code in ("EN", "EZ", "TP", "AMD", "Z4M", "SJC"):
        assert P._quest_row(f"NEUTROPHILS 57 % {code}") == (["NEUTROPHILS"], "57", "%", None, None), code
        assert P._quest_row(f"LDL-CHOLESTEROL 145 H mg/dL (calc) {code}") == \
            (["LDL-CHOLESTEROL"], "145", "mg/dL", None, "H"), code


def test_corpus_has_mixed_site_codes():
    text = P.extract_text_from_pdf(FIXTURES / "quest_lipid_cmp_cbc.pdf")
    assert re.search(r" Z4M$", text, re.M) and re.search(r" EN$", text, re.M)
    r = P.parse_blood_test_text(text)
    assert len(r["biomarkers"]) == 43 and r["unparsed_rows"] == 0, (len(r["biomarkers"]), r["unparsed_rows"])


# --- Coverage -------------------------------------------------------------------

def _expected_files():
    return sorted(FIXTURES.glob("*.expected.json"))


def test_every_fixture_reports_zero_unparsed_rows():
    for e in _expected_files():
        doc = json.loads(e.read_text())
        r = P.parse_blood_test_pdf(FIXTURES / doc["fixture"])
        assert isinstance(r["unparsed_rows"], int) and r["unparsed_rows"] == 0, \
            (doc["fixture"], r["unparsed_rows"], r["unparsed_samples"])
        assert r["unparsed_samples"] == []


def test_every_layout_reports_unparsed_rows():
    from pipeline.test_blood_us_layouts import ALDERLEY, DR_MARTIN
    texts = [QUEST_HEAD, V2_HEAD, V1_HEAD, MYCHART_HEAD, COLUMNAR_HEAD, ALDERLEY, DR_MARTIN,
             "Function\nResults processed by Quest\nA 1 mg/dL <2 In Range\n",
             "Labcorp\nDOC1 Ver: 1\nTESTS RESULT FLAG UNITS REFERENCE INTERVAL LAB\n", ""]
    layouts = set()
    for t in texts:
        r = P.parse_blood_test_text(t)
        layouts.add(r["layout"])
        assert r["unparsed_rows"] == 0 and r["unparsed_samples"] == [], (r["layout"], r)
    assert layouts == set(P._PARSERS), set(P._PARSERS) - layouts


def _corrupt_every_third(fixture_doc, text):
    """Break every third numeric row of a report the way a layout change
    would: a token the row parser has never seen, right after the value."""
    lines = text.split("\n")
    rows = [b for b in fixture_doc["biomarkers"] if b["value"] is not None]
    broken = 0
    used = set()
    for b in rows[::3]:
        vt = b["value_text"]
        for i, ln in enumerate(lines):
            if i in used:
                continue
            mychart = ln.startswith(f"Value {vt} ") and i >= 2 and b["name"] in (lines[i - 1], lines[i - 2])
            if mychart or (ln.startswith(b["name"] + " ") and f" {vt} " in ln[len(b["name"]):]):
                at = ln.index(f" {vt} ", len(b["name"]) - 1 if not mychart else 0) + len(vt) + 1
                lines[i] = ln[:at] + " ~~" + ln[at:]
                used.add(i)
                broken += 1
                break
        else:
            raise AssertionError(f"{fixture_doc['fixture']}: no line for {b['name']} {vt}")
    return "\n".join(lines), broken


def test_a_parse_that_drops_a_third_of_the_rows_says_so():
    for e in _expected_files():
        if e.name.startswith(UNKNOWN):
            continue
        doc = json.loads(e.read_text())
        text = P.extract_text_from_pdf(FIXTURES / doc["fixture"])
        whole = len(P.parse_blood_test_text(text)["biomarkers"])
        bad, broken = _corrupt_every_third(doc, text)
        r = P.parse_blood_test_text(bad)
        parsed = len(r["biomarkers"])
        assert parsed == whole - broken, (doc["fixture"], parsed, whole, broken)
        assert r["unparsed_rows"] == broken, (doc["fixture"], r["unparsed_rows"], broken, r["unparsed_samples"])
        # The upload's threshold: more than max(2, 10% of parsed rows).
        if broken >= 3:
            assert r["unparsed_rows"] > max(2, 0.1 * parsed), (doc["fixture"], r["unparsed_rows"], parsed)


def test_unrecognized_site_codes_are_reported_not_silent():
    """QA's case, with a site code the parser does not accept: the CBC is
    lost, and the parse says so."""
    text = P.extract_text_from_pdf(FIXTURES / "quest_lipid_cmp_cbc.pdf")
    head, cbc = text.split("CBC (INCLUDES DIFF/PLT)", 1)
    r = P.parse_blood_test_text(head + "CBC (INCLUDES DIFF/PLT)" + re.sub(r" (Z4M|EN)$", r" \1~", cbc, flags=re.M))
    assert len(r["biomarkers"]) == 23, len(r["biomarkers"])
    assert r["unparsed_rows"] == 20, r["unparsed_rows"]
    assert r["unparsed_rows"] > max(2, 0.1 * len(r["biomarkers"]))


def test_unparsed_samples_hold_shapes_not_values():
    text = QUEST_HEAD + "\n".join(f"ANALYTE{c} 12{i}.5 ~~ 3.5-5.3 mmol/L Z4M" for i, c in enumerate("ABCDE"))
    r = P.parse_blood_test_text(text)
    assert r["unparsed_rows"] == 5 and len(r["unparsed_samples"]) == 3, r
    for s in r["unparsed_samples"]:
        assert not re.search(r"[0-8B-Zb-z]", s), s  # only A, a, 9 and punctuation
        assert len(s) <= 60


def test_comments_notes_and_tables_are_not_counted():
    lines = [
        "Desirable range <100 mg/dL for primary prevention;",
        "factor, treating to a non-HDL-C goal of <100 mg/dL",
        "High >3.00", "Average 1.00 - 3.00", "Low <1.00",
        "Avg.Risk 5.0 4.4", "Out of Range 8", "Other 3", "See Note 1",
        "Prediabetes: 5.7 - 6.4", "Date Created and Stored 08/13/25 0612 ET Final Report Page 1 of 2",
        "HIV Screen 4th Generation wRfx 01 Non Reactive Non Reactive",
    ]
    for ln in lines:
        assert not P._looks_like_result(ln, code_after_name=True), ln
    for ln in ("GLUCOSE 92 ~~ 65-99 mg/dL Z4M", "Calcium 01 6.4 ~~ mg/dL 8.7-10.2", "Value 6.9 ~~ mmol/L"):
        assert P._looks_like_result(ln, code_after_name=True), ln


# --- Units --------------------------------------------------------------------

def test_percent_is_normalized():
    b = _one(COLUMNAR_HEAD + "Hematocrit 45.0 percent 38.5 - 50.0\n")
    assert b["unit"] == "%", b
    b = _one(QUEST_HEAD + "HEMATOCRIT 45.0 38.5-50.0 Percent Z4M\n")
    assert b["unit"] == "%", b
    assert P.clean_unit("percent", "RDW") == "%"
    assert P.clean_unit("% of total Hgb", "X") == "% of total Hgb"


def test_missing_unit_is_never_filled_outside_uk_layouts():
    """A missing unit stays None so the registry can see it is missing; only
    the UK layouts, known to be SI, fill it from CANONICAL_UNITS (#67)."""
    assert P.clean_unit(None, "Creatinine") is None
    assert P.clean_unit("11.5", "RDW") is None
    assert P.clean_unit("11.5", "RDW", si_report=True) == "%"
    # US rows: no printed unit, none recoverable -> None.
    b = _one(QUEST_HEAD + "UREA NITROGEN (BUN) 15 7-25 Z4M\n")
    assert b["unit"] is None, b
    b = _one(V1_HEAD + "Creatinine, Serum 0.92 0.57 - 1.00 01\n")
    assert b["unit"] is None, b
    # The unknown layout's unit system is unknown: no fill.
    r = P.parse_blood_test_text("Some Clinic\nRDW: 13.1 11.5 11.5 - 14.5\n")
    assert r["layout"] == "unknown" and r["biomarkers"][0]["unit"] is None, r["biomarkers"]
    # UK layouts keep the fill for a range bound leaked into the unit.
    r = P.parse_blood_test_text("Alderley Lighthouse Labs\nRDW: 13.1 11.5 11.5 - 14.5\n")
    assert r["biomarkers"][0]["unit"] == "%", r["biomarkers"]
    r = P.parse_blood_test_text("DR MARTIN\nRDW 13.1 11.5 - 14.5\n")
    assert r["biomarkers"][0]["unit"] == "%", r["biomarkers"]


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
