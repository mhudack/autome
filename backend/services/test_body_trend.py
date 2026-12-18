#!/usr/bin/env python3
"""Parity tests for backend/services/body_trend.py vs frontend/src/lib/bodyTrend.ts.

`python backend/services/test_body_trend.py`.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.services.body_trend import body_composition_trend, clean_daily, ewma_latest  # noqa: E402

FRONTEND = ROOT / "frontend"
ESBUILD = FRONTEND / "node_modules/.bin/esbuild"


def test_matches_typescript_body_trend():
    rows = [
        {"measured_on": "2026-01-01", "weight": 84.2, "fat_ratio": 16.4, "fat_free_mass": 70.4},
        {"measured_on": "2026-01-01", "weight": 84.0, "fat_ratio": 16.2, "fat_free_mass": 70.4},
        {"measured_on": "2026-01-05", "weight": 83.6, "fat_ratio": 15.8, "fat_free_mass": 70.4},
        # 12-day gap -> EWMA restarts on 2026-01-17
        {"measured_on": "2026-01-17", "weight": 83.0, "fat_ratio": 15.4, "fat_free_mass": 70.2},
        {"measured_on": "2026-01-20", "weight": 82.8, "fat_ratio": 15.1, "fat_free_mass": 70.3},
        {"measured_on": "2026-01-23", "weight": 82.4, "fat_ratio": 14.7, "fat_free_mass": 70.3},
        {"measured_on": "2026-01-24", "weight": 82.5, "fat_ratio": 14.8, "fat_free_mass": 70.3},
        {"measured_on": "2026-01-25", "weight": 82.3, "fat_ratio": 14.7, "fat_free_mass": 70.2},
        {"measured_on": "2026-01-26", "weight": 82.2, "fat_ratio": 14.6, "fat_free_mass": 70.2},
        # Guest on the scale (55 kg) followed by a 9-day gap back to normal
        {"measured_on": "2026-01-27", "weight": 55.0, "fat_ratio": 25.0, "fat_free_mass": 41.0},
        {"measured_on": "2026-02-05", "weight": 82.0, "fat_ratio": 14.5, "fat_free_mass": 70.1},
    ]
    py = body_composition_trend(rows)
    assert py["measured_on"] == "2026-02-05"
    assert py["weight_kg"] is not None and py["fat_ratio"] is not None and py["lean_mass_kg"] is not None

    if ESBUILD.exists():
        w = [{"date": r["measured_on"], "value": r["weight"]} for r in rows]
        f = [{"date": r["measured_on"], "value": r["fat_ratio"]} for r in rows]
        with tempfile.TemporaryDirectory() as d:
            mod = Path(d) / "bt.mjs"
            subprocess.run(
                [str(ESBUILD), str(FRONTEND / "src/lib/bodyTrend.ts"), "--bundle", "--format=esm",
                 "--platform=node", "--log-level=error", f"--outfile={mod}"],
                check=True,
            )
            runner = Path(d) / "run.mjs"
            runner.write_text(
                f"import * as m from {json.dumps(str(mod))};\n"
                f"const p = m.bodyPanels({json.dumps(w)}, {json.dumps(f)}, '2026-02-05', 90, 'kg');\n"
                "console.log(JSON.stringify({\n"
                "  weight: m.trendDelta(p.weight.all, p.weight.sd).value,\n"
                "  pct: m.trendDelta(p.pct.all, p.pct.sd).value,\n"
                "  lean: m.trendDelta(p.lean.all, p.lean.sd).value,\n"
                "}));\n"
            )
            ts = json.loads(subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout)
        assert abs(py["weight_kg"] - ts["weight"]) < 1e-9, (py["weight_kg"], ts["weight"])
        assert abs(py["fat_ratio"] - ts["pct"]) < 1e-9, (py["fat_ratio"], ts["pct"])
        assert abs(py["lean_mass_kg"] - ts["lean"]) < 1e-9, (py["lean_mass_kg"], ts["lean"])


def test_ffm_fallback_when_no_fat_ratio():
    rows = [
        {"measured_on": "2026-01-01", "weight": 80.0, "fat_ratio": None, "fat_free_mass": 68.0},
        {"measured_on": "2026-01-06", "weight": 80.0, "fat_ratio": None, "fat_free_mass": 66.0},
    ]
    res = body_composition_trend(rows)
    assert res["measured_on"] == "2026-01-06"
    assert res["fat_ratio"] is None
    assert abs(res["lean_mass_kg"] - 67.0) < 1e-9, res


def test_empty_returns_nones():
    assert body_composition_trend([]) == {
        "measured_on": None,
        "weight_kg": None,
        "fat_ratio": None,
        "lean_mass_kg": None,
    }


def test_post_gap_cap_and_guest_hiatus():
    # 9-day and 10-day gaps cap alpha at 0.5; 11-day gap restarts.
    assert abs(ewma_latest([("2026-01-01", 100.0), ("2026-01-10", 90.0)]) - 95.0) < 1e-9
    assert abs(ewma_latest([("2026-01-01", 100.0), ("2026-01-11", 90.0)]) - 95.0) < 1e-9
    assert abs(ewma_latest([("2026-01-01", 100.0), ("2026-01-12", 90.0)]) - 90.0) < 1e-9
    # Guest mid-vacation does not suppress the >10-day restart.
    pts = [(f"2026-01-{d:02d}", 95.0) for d in range(1, 9)] + [
        ("2026-01-14", 60.0),
        ("2026-01-20", 92.0),
    ]
    assert abs(ewma_latest(pts) - 92.0) < 1e-9


def main() -> int:
    for fn in (
        test_matches_typescript_body_trend,
        test_ffm_fallback_when_no_fat_ratio,
        test_empty_returns_nones,
        test_post_gap_cap_and_guest_hiatus,
    ):
        fn()
        print(f"  ok   {fn.__name__}")
    print("all passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
