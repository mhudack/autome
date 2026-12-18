#!/usr/bin/env python3
"""The depth file parser and the sites BED.

    .venv/bin/python pipeline/test_depth.py
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import depth as D  # noqa: E402


def test_samtools_depth_rows():
    rows = list(D.parse_depth(["chr19\t44908684\t41\n", "19\t44908822\t37\n", "\n", "#c\n"]))
    assert rows == [("chr19", 44908684, 41), ("chr19", 44908822, 37)]


def test_mosdepth_regions_are_expanded_per_base():
    rows = list(D.parse_depth(["chr1\t99\t100\t31.4\n", "chr1\t100\t102\t20\n"]))
    assert rows == [("chr1", 100, 31), ("chr1", 101, 20), ("chr1", 102, 20)]
    try:
        list(D.parse_depth(["chr1\t0\t1000000\t30\n"]))
        assert False, "a whole-chromosome interval must be refused"
    except ValueError as e:
        assert "per-site" in str(e)


def test_bed_is_zero_based():
    out = io.StringIO()
    n = D.write_bed([("chr19", 44908684, "APOE rs429358")], out)
    assert n == 1 and out.getvalue() == "chr19\t44908683\t44908684\tAPOE rs429358\n"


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
