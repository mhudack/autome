#!/usr/bin/env python3
"""HUD-330: the pure parts of the high-percentile explanation — absolute
risk beside the percentile (or an honest absence), the "doesn't mean" line,
and the modifiable factors with unknown / out-of-date states.

    .venv/bin/python backend/services/test_percentile_context.py
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import percentile_context as P  # noqa: E402
from backend.services.absolute_risk import CONDITIONS  # noqa: E402

TODAY = date(2026, 11, 7)


def _row(**kw):
    base = {"prs_pgs_id": "PGS000035", "status": "estimated", "model": "incidence-x-PRS", "horizon_years": 10,
            "risk_with_prs": 0.123, "baseline_mid": 0.031, "risk_without_prs": 0.031, "prs_percentile": 99.0,
            "family_multiplier": None}
    return {**base, **kw}


def test_absolute_available_and_missing():
    a = P.absolute_block([_row()], "PGS000035", 99.0)
    assert a["available"] and a["with_score_per_100"] == 12.0 and a["average_per_100"] == 3.0
    assert "note" not in a
    for bad in ([], [_row(status="incidence_table_not_vendored")], [_row(risk_with_prs=None)],
                [_row(baseline_mid=None)], [_row(prs_pgs_id="PGS000019")]):
        b = P.absolute_block(bad, "PGS000035", 99.0)
        assert not b["available"] and "No calibrated baseline" in b["reason"] and "with_score_per_100" not in b


def test_a_calculator_row_is_never_the_average():
    # PREVENT/QRISK3 rows: no baseline, and risk_without_prs is the person's own risk.
    calc = _row(model="PREVENT-2023", baseline_mid=None, risk_without_prs=0.2, risk_with_prs=0.4)
    assert not P.absolute_block([calc], "PGS000035", 99.0)["available"]
    both = P.absolute_block([calc, _row()], "PGS000035", 99.0)
    assert both["available"] and both["model"] == "incidence-x-PRS" and both["average_per_100"] == 3.0


def test_stale_row_and_family_note_and_rounding():
    assert not P.absolute_block([_row(prs_percentile=95.0)], "PGS000035", 99.0)["available"], "row from another percentile"
    assert P.absolute_block([_row(family_multiplier=1.7)], "PGS000035", 99.0)["note"] == "This doesn't include your family history."
    assert P.absolute_block([_row(risk_with_prs=0.1349, baseline_mid=0.0312)], "PGS000035", 99.0)["with_score_per_100"] == 13.0
    assert P._round_per_100(3.1) == 3.0 and P._round_per_100(3.3) == 3.5 and P._round_per_100(12.4) == 12.0


def test_doesnt_mean_wording():
    none = {"available": False}
    assert P.doesnt_mean(99.2, none) == "This is not a diagnosis. Many people in the top 1% never develop it."
    life = {"available": True, "with_score_per_100": 12.0, "horizon_years": None}
    assert P.doesnt_mean(92.3, life) == "Most people in the top 8% never develop it."
    assert P.doesnt_mean(90.0, life).startswith("Most people in the top 10%")
    assert P.doesnt_mean(99.5, {**life, "with_score_per_100": 60.0}).startswith("This is not a diagnosis")
    ten = {"available": True, "with_score_per_100": 12.0, "horizon_years": 10}
    assert P.doesnt_mean(99.5, ten).startswith("This is not a diagnosis"), "a 10-year figure can't carry 'never'"


def test_factor_states():
    inputs = {"sbp": {"value": 128.0, "date": "2026-09-01", "unit": "mmHg"},
              "bmi": {"value": 27.4, "date": "2024-01-01", "unit": "kg/m2"},
              "smoking": {"value": "never", "date": None, "unit": None}}
    rows = {r["key"]: r for r in P.factor_rows(["sbp", "bmi", "ldl", "smoking", "sleep_apnea", "alcohol"], inputs, None, TODAY)}
    assert rows["sbp"]["status"] == "known" and rows["sbp"]["value"] == "128 mmHg"
    assert rows["bmi"]["status"] == "out_of_date" and rows["bmi"]["date"] == "2024-01-01"
    assert rows["ldl"]["status"] == "unknown" and rows["ldl"]["value"] is None
    assert rows["smoking"]["status"] == "known" and rows["smoking"]["value"] == "Never"
    assert rows["sleep_apnea"]["status"] == "unknown" and rows["alcohol"]["status"] == "unknown"
    boundary = P.factor_rows(["sbp"], {"sbp": {"value": 120.0, "date": "2025-11-07", "unit": "mmHg"}}, None, TODAY)
    assert boundary[0]["status"] == "known", "exactly 12 months is still current"


def test_map_is_covered_and_excludes_alzheimers():
    assert set(P.CONTEXT) <= {s["pgs_id"] for s in CONDITIONS.values()}
    assert not any(v["condition"].startswith("alzheimer") for v in P.CONTEXT.values())
    for spec in P.CONTEXT.values():
        assert spec["action"] and all(k in P.FACTORS for k in spec["factors"])


class _Cur:
    def __init__(self, row): self._row = row
    def fetchone(self): return self._row


class _Conn:
    """Answers the two alcohol queries in order."""
    def __init__(self, *rows): self.rows = list(rows); self.rolled = False
    def execute(self, sql, params=None): return _Cur(self.rows.pop(0))
    def rollback(self): self.rolled = True


def test_alcohol_needs_logged_days_and_is_dated():
    ok = P._alcohol(_Conn({"last_day": date(2026, 11, 1)}, {"days": 20, "n": 14.0}), 1)
    assert ok == {"value": "14 drinks over 20 logged days", "date": date(2026, 11, 1)}
    assert P._alcohol(_Conn({"last_day": date(2026, 11, 1)}, {"days": 3, "n": 0}), 1) is None, "sparse logging is not zero drinks"
    assert P._alcohol(_Conn({"last_day": None}), 1) is None
    stale = P.factor_rows(["alcohol"], {}, ok, TODAY)  # logged Nov 1 -> current
    assert stale[0]["status"] == "known"
    old = P.factor_rows(["alcohol"], {}, {**ok, "date": date(2025, 6, 1)}, TODAY)
    assert old[0]["status"] == "out_of_date"


def test_build_threshold_calibration_and_alzheimers():
    from backend.services import absolute_risk, prs_stage
    scores = [
        {"pgs_id": "PGS000035", "calibrated": True, "percentile": 99.2},   # AF, qualifies
        {"pgs_id": "PGS000019", "calibrated": True, "percentile": 89.9},   # below the line
        {"pgs_id": "PGS000125", "calibrated": True, "percentile": 90.0},   # on the line, qualifies
        {"pgs_id": "PGS000055", "calibrated": False, "percentile": 97.0},  # uncalibrated
        {"pgs_id": "PGS000050", "calibrated": True, "percentile": None},   # withheld / no percentile
        {"pgs_id": "PGS000334", "calibrated": True, "percentile": 99.9},   # Alzheimer's: never
    ]
    saved = (prs_stage.load_scores, absolute_risk.load_risk, absolute_risk.gather_inputs, P._alcohol)
    try:
        prs_stage.load_scores = lambda conn, uid: {"scores": scores}
        absolute_risk.load_risk = lambda conn, uid, cond=None: [_row(prs_percentile=99.2)] if cond == "atrial fibrillation" else []
        absolute_risk.gather_inputs = lambda conn, uid: {"age": {"value": 52.0}, "sbp": {"value": 128.0, "date": "2026-09-01", "unit": "mmHg"}}
        P._alcohol = lambda conn, uid: None
        out = P.build(None, 7, today=TODAY)
    finally:
        prs_stage.load_scores, absolute_risk.load_risk, absolute_risk.gather_inputs, P._alcohol = saved
    assert set(out["items"]) == {"PGS000035", "PGS000125"}
    af = out["items"]["PGS000035"]
    assert af["absolute"]["available"] and af["absolute"]["by_age"] == 62 and af["absolute"]["with_score_per_100"] == 12.0
    assert {f["key"]: f["status"] for f in af["factors"]} == {"sbp": "known", "alcohol": "unknown", "sleep_apnea": "unknown", "bmi": "unknown"}
    assert not out["items"]["PGS000125"]["absolute"]["available"]
    nothing = None
    try:
        prs_stage.load_scores = lambda conn, uid: None
        nothing = P.build(None, 7)
    finally:
        prs_stage.load_scores = saved[0]
    assert nothing == {"threshold": 90.0, "items": {}}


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
