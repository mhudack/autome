#!/usr/bin/env python3
"""A Quest row ends in the code of the site that ran it, and a Quest report
can list more than one site (HUD-28 QA).

Quest's performing-site codes are not all letter-digit like "Z4M": many are
letters only ("EN", "EZ", "TP", "AMD"), and a report whose panels ran at two
sites prints two codes. A row whose code the parser doesn't recognize must
not vanish: either it parses like any other row, or the parse is reported
as wrong so the upload falls back instead of storing part of the panel
("a partial parse must still fail loudly", HUD-28).

    .venv/bin/python pipeline/test_blood_quest_site_codes.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import pipeline.blood_test_parser as P  # noqa: E402

FIXTURE = ROOT / "pipeline" / "fixtures" / "blood" / "quest_lipid_cmp_cbc.pdf"


def _rows(text):
    r = P.parse_blood_test_text(text)
    return r, {(b["name"], b["value"], b["unit"], b["range_low"], b["range_high"], b["flag"]) for b in r["biomarkers"]}


def test_letter_only_site_codes_parse_like_z4m():
    for code in ("EN", "EZ", "TP", "SJ", "AMD"):
        z4m = P._quest_row("GLUCOSE 92 65-99 mg/dL Z4M")
        other = P._quest_row(f"GLUCOSE 92 65-99 mg/dL {code}")
        assert other == z4m, f"{code}: {other} != {z4m}"
        z4m = P._quest_row("ALT 51 H 9-46 U/L Z4M")
        other = P._quest_row(f"ALT 51 H 9-46 U/L {code}")
        assert other == z4m, f"{code}: {other} != {z4m}"


def test_two_site_report_is_complete_or_refused():
    text = P.extract_text_from_pdf(FIXTURE)
    _, single = _rows(text)
    head, cbc = text.split("CBC (INCLUDES DIFF/PLT)", 1)
    two_sites = head + "CBC (INCLUDES DIFF/PLT)" + cbc.replace(" Z4M", " EN")
    r, got = _rows(two_sites)
    if got == single:
        return
    from backend.routers.upload import _text_parse_looks_wrong
    assert _text_parse_looks_wrong(r["biomarkers"], r["layout"]), (
        f"{len(got)} of {len(single)} rows parsed and the parse is accepted: "
        f"the CBC run at a second site is silently dropped")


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
