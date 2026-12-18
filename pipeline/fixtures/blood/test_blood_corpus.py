#!/usr/bin/env python3
"""The US blood-test corpus is internally consistent (HUD-65).

This does not test the parser. It tests that the fixtures and their
ground truth agree, so a parser test written against them is measuring the
parser and not a typo in an expected file: every PDF has an expected file
and every expected file has a PDF; each expected result is printed in the PDF
as pdfplumber reads it; and the numeric fields follow the shape
parse_blood_test_pdf returns.

Needs pdfplumber only.

    .venv/bin/python pipeline/fixtures/blood/test_blood_corpus.py
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

import pdfplumber

HERE = Path(__file__).resolve().parent
KEYS = {"name", "value", "value_text", "unit", "range_low", "range_high", "range_text", "flag"}
_TEXT = {}


def _expected():
    return sorted(HERE.glob("*.expected.json"))


def _text(pdf: Path) -> str:
    if pdf not in _TEXT:
        with pdfplumber.open(pdf) as doc:
            _TEXT[pdf] = "\n".join(p.extract_text() or "" for p in doc.pages)
    return _TEXT[pdf]


def _num(value_text: str):
    m = re.match(r"^\s*(?:[<>]=?|≤|≥)?\s*(\d[\d,]*\.?\d*)\s*$", value_text)
    return float(m.group(1).replace(",", "")) if m else None


def test_every_pdf_has_ground_truth_and_back():
    pdfs = {p.name for p in HERE.glob("*.pdf")}
    named = {json.loads(e.read_text())["fixture"] for e in _expected()}
    assert pdfs, "no fixtures found"
    assert pdfs == named, f"unpaired: {sorted(pdfs ^ named)}"
    for e in _expected():
        assert e.name == json.loads(e.read_text())["fixture"].replace(".pdf", ".expected.json")


def test_header_fields():
    for e in _expected():
        doc = json.loads(e.read_text())
        assert doc["lab_name"], e.name
        date.fromisoformat(doc["test_date"])  # YYYY-MM-DD
        assert doc["biomarkers"], e.name


def test_rows_have_the_parser_shape():
    for e in _expected():
        for b in json.loads(e.read_text())["biomarkers"]:
            where = f"{e.name}: {b.get('name')}"
            assert set(b) == KEYS, f"{where}: keys {sorted(set(b) ^ KEYS)}"
            assert b["value"] == _num(b["value_text"]), f"{where}: value disagrees with value_text"
            assert b["flag"] in (None, "H", "L", "A"), where
            for k in ("range_low", "range_high"):
                assert b[k] is None or isinstance(b[k], (int, float)), where
            if b["range_low"] is not None and b["range_high"] is not None:
                assert b["range_low"] <= b["range_high"], where


def test_each_result_is_printed_on_one_line():
    """Name and result share a pdfplumber line, except on the MyChart
    printout, where each component is a block and the result has its own
    "Value" line under the name."""
    for e in _expected():
        doc = json.loads(e.read_text())
        text = _text(HERE / doc["fixture"])
        lines = text.split("\n")
        for b in doc["biomarkers"]:
            where = f"{doc['fixture']}: {b['name']}"
            assert b["name"] in text, f"{where}: name not in text"
            if doc["fixture"].startswith("epic_mychart"):
                assert any(ln.startswith(f"Value {b['value_text']} ") for ln in lines), where
            else:
                assert any(b["name"] in ln and re.search(
                    r"(^|\s)" + re.escape(b["value_text"]) + r"(\s|$)", ln) for ln in lines), \
                    f"{where}: no line carries both the name and {b['value_text']!r}"
            if b["range_text"]:
                assert b["range_text"] in text, f"{where}: range {b['range_text']!r} not in text"
            if b["unit"]:
                assert b["unit"] in text, f"{where}: unit {b['unit']!r} not in text"


def test_names_are_unique_per_unit():
    """A report may print one analyte twice in two unit systems; never twice
    in the same unit."""
    for e in _expected():
        seen = set()
        for b in json.loads(e.read_text())["biomarkers"]:
            k = (b["name"], b["unit"])
            assert k not in seen, f"{e.name}: duplicate {k}"
            seen.add(k)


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
