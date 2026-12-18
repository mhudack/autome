#!/usr/bin/env python3
"""Strong imports preserve weights per dumbbell."""

from __future__ import annotations

import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")

_fails: list[str] = []


def check(name, ok, detail=None):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f": {detail!r}"))
    if not ok:
        _fails.append(name)


def test_import_stores_dumbbell_weight_unchanged():
    spec = importlib.util.spec_from_file_location("merge_strong", os.path.join(ROOT, "scripts", "merge-strong-workouts.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    row = {"weight_kg": 20.0, "reps": 8, "rpe": None, "distance_meters": None,
           "duration_seconds": None, "notes": None}
    p = mod.merged_set_params(7, 1, "Bicep Curl (Dumbbell)", 1, "working", row)
    check("a Strong dumbbell set of 20 kg is stored as 20 kg", p[5] == 20.0, p)
    p = mod.merged_set_params(7, 1, "Bicep Curl (Dumbbell)", 1, "working", {**row, "weight_kg": None})
    check("no weight stays no weight", p[5] is None, p)


if __name__ == "__main__":
    test_import_stores_dumbbell_weight_unchanged()
    sys.exit(1 if _fails else 0)
