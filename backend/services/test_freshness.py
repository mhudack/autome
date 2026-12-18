"""HUD-340: last-measured dates and out-of-date thresholds, and the Biological
Age "you have N of 9" counts. Run directly; exits non-zero on failure."""

import os
import re
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend.services import freshness, gap_engine  # noqa: E402

TODAY = date(2026, 11, 7)


def test_thresholds():
    assert freshness.THRESHOLD_DAYS == {"weight": 30, "blood_pressure": 90, "vo2_max": 90, "labs": 365}


def test_boundary_is_inclusive_of_the_limit():
    assert freshness.describe("weight", "2026-10-08", TODAY)["out_of_date"] is False  # 30 days
    assert freshness.describe("weight", "2026-10-07", TODAY)["out_of_date"] is True   # 31 days
    assert freshness.describe("blood_pressure", "2026-08-09", TODAY)["out_of_date"] is False  # 90
    assert freshness.describe("blood_pressure", "2026-08-08", TODAY)["out_of_date"] is True
    assert freshness.describe("vo2_max", "2026-08-09", TODAY)["out_of_date"] is False  # 90
    assert freshness.describe("vo2_max", "2026-08-08", TODAY)["out_of_date"] is True
    assert freshness.describe("labs", "2025-11-07", TODAY)["out_of_date"] is False  # 365
    assert freshness.describe("labs", "2025-11-06", TODAY)["out_of_date"] is True


def test_describe_shape_and_timestamps():
    d = freshness.describe("weight", "2026-03-04T07:30:00", TODAY)
    assert d["last_measured"] == "2026-03-04" and d["days_ago"] == 248
    assert d["out_of_date_after_days"] == 30


def test_unknown_age_is_out_of_date():
    for bad in (None, "", "not a date"):
        d = freshness.describe("labs", bad, TODAY)
        assert d["last_measured"] is None and d["out_of_date"] is True


def test_frontend_table_matches():
    here = os.path.dirname(os.path.abspath(__file__))
    ts = open(os.path.join(here, "..", "..", "frontend", "src", "lib", "freshness.ts")).read()
    block = re.search(r"FRESHNESS_DAYS = \{(.*?)\}", ts, re.S).group(1)
    parsed = {k: int(v) for k, v in re.findall(r"(\w+):\s*(\d+)", block)}
    assert parsed == freshness.THRESHOLD_DAYS, parsed


def test_frontend_rules_match_backend():
    """No TS runner here, so pin the two rules the backend tests prove in source:
    strictly-greater-than the limit, and unknown age counts as out of date."""
    here = os.path.dirname(os.path.abspath(__file__))
    ts = open(os.path.join(here, "..", "..", "frontend", "src", "lib", "freshness.ts")).read()
    assert "days == null || days > FRESHNESS_DAYS[metric]" in ts
    assert "Date unknown · out of date" in ts


class _Cur:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    """Answers the two queries analyze() makes: latest-by-marker, then DOB."""

    def __init__(self, have_ids, dob=True):
        self.have = have_ids
        self.dob = dob

    def execute(self, sql, params=None):
        if "blood_test_results" in sql:
            return _Cur([{"canonical_id": c, "test_date": "2026-10-01"} for c in self.have])
        return _Cur([{"date_of_birth": "1980-01-01"}] if self.dob else [])


def test_gap_engine_counts_and_names_missing():
    ids = [m["canonical_id"] for m in gap_engine.FEATURE_PANELS["biological_age"]["markers"]]
    assert len(ids) == 9
    out = gap_engine.analyze(_Conn(ids[:6]), "u1", "biological_age")
    assert out["have_count"] == 6 and out["total_count"] == 9
    assert out["missing"] == ids[6:]
    assert out["complete"] is False
    full = gap_engine.analyze(_Conn(ids), "u1", "biological_age")
    assert full["have_count"] == 9 and full["missing"] == []


def test_stale_markers_still_count_and_dob_is_named():
    ids = [m["canonical_id"] for m in gap_engine.FEATURE_PANELS["biological_age"]["markers"]]

    class Old(_Conn):
        def execute(self, sql, params=None):
            if "blood_test_results" in sql:
                return _Cur([{"canonical_id": c, "test_date": "2020-01-01"} for c in self.have])
            return super().execute(sql, params)

    out = gap_engine.analyze(Old(ids[:7], dob=False), "u1", "biological_age")
    assert out["have_count"] == 7 and set(out["stale"]) == set(ids[:7])
    assert out["dob_missing"] is True


def _run():
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {e!r}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
