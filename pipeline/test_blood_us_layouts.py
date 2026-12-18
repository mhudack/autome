#!/usr/bin/env python3
"""The rule-based blood-test parser reads US lab reports (HUD-28).

Each fixture in pipeline/fixtures/blood/ has a `.expected.json` written by
hand from the PDF. For every fixture but the deliberately unknown one,
parse_blood_test_pdf must produce exactly those rows (name as printed,
value, unit, range, flag), the lab, the collection date and the specimen
number. The one exception is deliberate: rows whose result is text
("Non Reactive", "SEE NOTE:", "ABO Group A") are not produced, because the
results table stores numbers and has nowhere to put a word. The expected
files list them (they are printed results), so they are filtered out here.

Also covered: the unknown layout falls through to the AI reader, UK layouts
still parse as before, dates are month-first only on US layouts, junk never
raises, and a pathological line can't stall the parser.

    .venv/bin/python pipeline/test_blood_us_layouts.py
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pipeline.blood_test_parser as P  # noqa: E402

FIXTURES = ROOT / "pipeline" / "fixtures" / "blood"
FIELDS = ("name", "value", "value_text", "unit", "range_low", "range_high", "range_text", "flag")
UNKNOWN = "unknown_two_column_screening"
_PARSED = {}


def _expected_files():
    return sorted(p for p in FIXTURES.glob("*.expected.json") if not p.name.startswith(UNKNOWN))


def _parsed(fixture: str) -> dict:
    if fixture not in _PARSED:
        _PARSED[fixture] = P.parse_blood_test_pdf(FIXTURES / fixture)
    return _PARSED[fixture]


def _norm(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v


def _key(b):
    return tuple(_norm(b.get(f)) for f in FIELDS)


def _diff(fixture, want, got) -> str:
    want_k, got_k = [_key(b) for b in want], [_key(b) for b in got]
    lines = [f"{fixture}: {len(got)} rows parsed, {len(want)} expected"]
    for w in want_k:
        if w not in got_k:
            near = next((g for g in got_k if g[0] == w[0] and g not in want_k), None)
            if near:
                fields = [f"{f}: want {a!r} got {b!r}" for f, a, b in zip(FIELDS, w, near) if a != b]
                lines.append(f"  ~ {w[0]!r}: " + "; ".join(fields))
            else:
                lines.append(f"  - missing {dict(zip(FIELDS, w))}")
    for g in got_k:
        if g not in want_k and not any(w[0] == g[0] and w not in got_k for w in want_k):
            lines.append(f"  + extra   {dict(zip(FIELDS, g))}")
    if want_k != got_k and sorted(map(repr, want_k)) == sorted(map(repr, got_k)):
        lines.append("  (same rows, different order)")
    return "\n".join(lines)


def test_every_us_fixture_parses_exactly():
    failures = []
    for e in _expected_files():
        doc = json.loads(e.read_text())
        want = [b for b in doc["biomarkers"] if b["value"] is not None]
        got = _parsed(doc["fixture"])["biomarkers"]
        if [_key(b) for b in want] != [_key(b) for b in got]:
            failures.append(_diff(doc["fixture"], want, got))
    assert not failures, "\n" + "\n".join(failures)


def test_lab_date_and_specimen():
    failures = []
    for e in _expected_files():
        doc = json.loads(e.read_text())
        r = _parsed(doc["fixture"])
        got_date = r["test_date"].strftime("%Y-%m-%d") if r["test_date"] else None
        for field, want, got in (("lab_name", doc["lab_name"], r["lab_name"]),
                                 ("test_date", doc["test_date"], got_date),
                                 ("lab_no", doc["lab_no"], r["lab_no"])):
            if want != got:
                failures.append(f"{doc['fixture']}: {field} want {want!r} got {got!r}")
    assert not failures, "\n" + "\n".join(failures)


def test_no_us_fixture_is_called_alderley():
    for e in _expected_files() + [FIXTURES / f"{UNKNOWN}.expected.json"]:
        fixture = json.loads(e.read_text())["fixture"]
        assert "Alderley" not in (_parsed(fixture)["lab_name"] or ""), fixture


def test_every_numeric_row_has_a_unit_where_one_is_printed():
    """A row with no unit is stored as already canonical, so a US value with
    its unit lost lands at the wrong scale (30 ng/mL of vitamin D as 30
    nmol/L). The only unitless rows allowed are ratios and indices, which
    print none."""
    unitless = re.compile(r"ratio|index", re.I)
    for e in _expected_files():
        fixture = json.loads(e.read_text())["fixture"]
        for b in _parsed(fixture)["biomarkers"]:
            assert b["unit"] or unitless.search(b["name"]), f"{fixture}: {b['name']} has no unit"


def test_previous_result_is_never_taken():
    rows = {b["name"]: b for b in _parsed("labcorp_lipid_cmp_cbc.pdf")["biomarkers"]}
    assert rows["Cholesterol, Total"]["value"] == 231  # not February's 219
    assert rows["ALT (SGPT)"]["value"] == 48 and rows["ALT (SGPT)"]["flag"] == "H"


def test_unknown_layout_goes_to_the_ai_reader():
    import os
    os.environ.setdefault("DATABASE_URL", "postgresql://localhost/unused")
    r = _parsed(f"{UNKNOWN}.pdf")
    assert r["lab_name"] is None, r["lab_name"]
    assert r["layout"] == "unknown"
    from backend.routers.upload import _text_parse_looks_wrong
    assert _text_parse_looks_wrong(r["biomarkers"]), r["biomarkers"]


def test_us_dates_are_month_first_and_uk_dates_day_first():
    assert P.parse_date("08/12/2025", month_first=True).strftime("%Y-%m-%d") == "2025-08-12"
    assert P.parse_date("06/10/25", month_first=True).strftime("%Y-%m-%d") == "2025-06-10"
    assert P.parse_date("Aug 12, 2025", month_first=True).strftime("%Y-%m-%d") == "2025-08-12"
    assert P.parse_date("08/12/2025").strftime("%Y-%m-%d") == "2025-12-08"
    assert P.parse_date("not a date", month_first=True) is None


def test_unknown_layout_never_guesses_a_date():
    ambiguous = "Some Clinic\nCollected: 04/06/2026\n"
    assert P.parse_blood_test_text(ambiguous)["test_date"] is None
    us = "Some Clinic\nDOB: 04/22/1969\nCollected: 04/06/2026\n"
    assert P.parse_blood_test_text(us)["test_date"].strftime("%Y-%m-%d") == "2026-04-06"
    uk = "Some Clinic\nDOB: 22/04/1969\nCollected: 04/06/2026\n"
    assert P.parse_blood_test_text(uk)["test_date"].strftime("%Y-%m-%d") == "2026-06-04"


# --- UK layouts: synthetic text, since no UK fixture is in the repo ----------

ALDERLEY = """Alderley Lighthouse Labs
Blood Science Report
Lab No: 7654321
Collected: 11/08/2026
BioMarker Value Units Range
Ferritin: 85 ug/L 30 - 400
Vitamin D: 72 nmol/L
HDL Cholesterol 1.91 mmol/L > 1.1 Optimal
Creatine Kinase 310 U/L 39 – 308 High
Free T4 15.2 pmol/L 12 - 22 Normal
Apo B 0.82 g/L < 1.0 Supra-Optimal
"""

DR_MARTIN = """DR MARTIN
Sample taken: 03/01/2026
Patient ID: AB12345
Name Value Units Std. range
HAEMATOLOGY
HAEMOGLOBIN 150 g/L 130 - 170
25 OH VITAMIN D 45 nmol/L 50 - 200 L
FERRITIN 420 ug/L 30 - 400 H
"""


def test_alderley_still_parses():
    r = P.parse_blood_test_text(ALDERLEY)
    assert r["lab_name"] == "Alderley Lighthouse Labs" and r["lab_no"] == "7654321"
    assert r["test_date"].strftime("%Y-%m-%d") == "2026-08-11"  # day-first
    got = {b["name"]: b for b in r["biomarkers"]}
    assert set(got) == {"Ferritin", "Vitamin D", "HDL Cholesterol", "Creatine Kinase",
                        "Free T4", "Apolipoprotein B"}, sorted(got)
    assert (got["Ferritin"]["value"], got["Ferritin"]["range_low"], got["Ferritin"]["range_high"]) == (85, 30, 400)
    assert got["Vitamin D"]["unit"] == "nmol/L" and got["Vitamin D"]["range_text"] is None
    assert got["HDL Cholesterol"]["range_low"] == 1.1 and got["HDL Cholesterol"]["flag"] is None
    ck = got["Creatine Kinase"]
    assert (ck["value"], ck["unit"], ck["flag"]) == (310, "U/L", "H")
    # The en dash range now has bounds; it used to be text only.
    assert (ck["range_low"], ck["range_high"]) == (39, 308)
    assert got["Apolipoprotein B"]["flag"] == "H"


def test_dr_martin_still_parses():
    r = P.parse_blood_test_text(DR_MARTIN)
    assert r["lab_name"] == "Dr Martin" and r["lab_no"] == "AB12345"
    assert r["test_date"].strftime("%Y-%m-%d") == "2026-01-03"
    got = {b["name"]: b for b in r["biomarkers"]}
    assert set(got) == {"Haemoglobin", "Vitamin D", "Ferritin"}, sorted(got)
    assert got["Ferritin"]["flag"] == "H" and got["Ferritin"]["range_high"] == 400
    assert got["Vitamin D"]["flag"] == "L"
    assert got["Haemoglobin"]["flag"] is None and got["Haemoglobin"]["unit"] == "g/L"


# --- Robustness --------------------------------------------------------------

def test_junk_values_and_ranges_never_raise():
    for junk in ("<.", ".", ">.", "..", "1.2.3", "<", "-", "≤", "Not Estab.", "", "<=.", "60.% .", "."):
        P.parse_value(junk)
        P.parse_range(junk)
    assert P.parse_value("<.")[0] is None
    assert P.parse_range("<.")[:2] == (None, None)
    assert P.parse_value("1.2.3")[0] == 1.2
    assert P.parse_value(">2000")[0] == 2000
    assert P.parse_range("> OR = 40")[:2] == (40, None)
    assert P.parse_range("< OR = 18.4")[:2] == (None, 18.4)
    assert P.parse_range("≥ 5.5")[:2] == (5.5, None)
    assert P.parse_range("65−99")[:2] == (65, 99)


def test_junk_rows_in_every_layout_never_raise():
    junk_lines = ["Name: <. x .", "A <. <. .", "Ferritin . ug/L <. Optimal", "X 01 . . 02/10/2025 mg/dL <.",
                  "Value . mg/dL High", "HDL . H . Z4M", ". . . . 01", "A . % by wt ≥ . Below Range"]
    headers = {
        "alderley": "Alderley Lighthouse Labs\n",
        "dr_martin": "DR MARTIN\n",
        "quest": "Report Status: Final\nQuest Diagnostics\nTest Name In Range\n",
        "labcorp_v2": "Laboratory Corporation of America\nCurrent Result and Flag\nTest Current Result and Flag\n",
        "labcorp_v1": "Labcorp\nTESTS RESULT FLAG UNITS REFERENCE INTERVAL LAB\n",
        "function_health": "Function\nResults processed by Quest\nA 1 mg/dL <2 In Range\n",
        "mychart": "Test Details - MyChart\nNormal range: <.\n",
        "columnar": "Test Result Flag Units Reference Interval\n",
        "unknown": "",
    }
    for layout, head in headers.items():
        r = P.parse_blood_test_text(head + "\n".join(junk_lines))
        assert r["layout"] == layout, (layout, r["layout"])


def test_long_lines_are_fast():
    """Quadratic regexes once took 11 s on one 32 KB line. Every layout gets
    hostile long lines and must finish quickly."""
    hostile = [
        "A" + " 1" * 16000,
        "Creatine Kinase " + "1 " * 16000 + "Optimal",
        "HAEMOGLOBIN " + "1 - " * 8000 + "H",
        "a" * 32000 + ":",
        "1" * 32000,
        "<" + "1" * 32000,
        "(cid:1)" * 5000,
    ]
    heads = ["Alderley Lighthouse Labs\n", "DR MARTIN\n", "", "Test Result Flag Units Reference Interval\n",
             "Report Status: Final\nQuest Diagnostics\nTest Name\n",
             "Labcorp\nCurrent Result and Flag\nTest Current Result\n"]
    for head in heads:
        for line in hostile:
            t = time.perf_counter()
            P.parse_blood_test_text(head + line + "\n")
            took = time.perf_counter() - t
            assert took < 0.5, f"{took:.2f}s on {head.splitlines()[0] if head else 'unknown'!r}"
    # Lines just under the cap go through the row parsers; they must be fast too.
    for line in ("Creatine Kinase " + "1 " * 140 + "Optimal", "HAEMOGLOBIN " + "1 - " * 70 + "H",
                 "A" + " 1" * 149, "N 01 " + "1 " * 140):
        t = time.perf_counter()
        for head in heads:
            P.parse_blood_test_text(head + line + "\n")
        assert time.perf_counter() - t < 0.5, line[:40]


def test_token_row_matchers_agree_with_the_regexes_they_replaced():
    """The Alderley interpretation row and the Dr Martin row were regexes
    with overlapping quantifiers. Their token-based replacements must accept
    the same lines and capture the same fields; checked on random short
    lines, where the old regexes are still fast."""
    import random
    old_p3 = re.compile(
        r'^([A-Za-z][A-Za-z0-9\s\(\):/-]+?)\s+([\d.<>INS]+)\s+(\S+)\s+'
        r'([\d.<>\s‐-―-]+)\s+' + '(?i:(' + '|'.join(
            re.escape(k) for k in P._INTERPRETATION_KEYS) + '))$')
    old_dm = re.compile(r'^([A-Z0-9][A-Za-z0-9\s\(\)/-]+?)\s+([\d.<>]+)\s+(\S+)\s+([\d.<>\s-]+)\s*([HL])?$')
    vocab = ["Free", "T4", "HDL", "Ck", "25", "OH", "(fl)", "a/b", "x:y", "5.2", "<0.5", "INS", "1.2.3",
             "mmol/L", "U/L", "%", "39", "-", "–", "308", "<", ">", "1.1", "5.0H", "H", "L", "HL",
             "Optimal", "High", "out", "of", "range", "Above", "optimal", "Normal", "N", "I", "S", "K"]
    rng = random.Random(28)
    checked = 0
    for _ in range(20000):
        line = " ".join(rng.choice(vocab) for _ in range(rng.randint(2, 9)))
        m = old_p3.match(line.strip())
        new = P._match_interpretation_row(line)
        old = None if not m else (m.group(1).strip(), m.group(2), m.group(3), m.group(4).strip(), m.group(5))
        new = None if not new else (new[0].strip(), new[1], new[2], new[3].strip(), new[4])
        assert old == new, f"P3 {line!r}: old {old} new {new}"
        m = old_dm.match(line.strip())
        new = P._match_dr_martin_row(line)
        old = None if not m else (m.group(1).strip(), m.group(2), m.group(3), m.group(4).strip(), m.group(5))
        new = None if not new else (new[0].strip(), new[1], new[2], new[3].strip(), new[4])
        assert old == new, f"DM {line!r}: old {old} new {new}"
        checked += bool(old)
    assert checked > 100, f"only {checked} matching lines generated"


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn(); print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1; print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
