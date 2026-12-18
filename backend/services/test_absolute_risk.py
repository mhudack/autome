#!/usr/bin/env python3
"""Absolute risk: the pure parts — family-history multipliers with their
sources, referral criteria, the PRS overlay, the inverse normal, and the
rule that nothing is estimated without vendored coefficients.

    .venv/bin/python backend/services/test_absolute_risk.py
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import absolute_risk as R  # noqa: E402


def test_family_multipliers():
    hist = [{"relation": "father", "condition": "heart attack", "onset": 52, "degree": 1, "sex": "male"}]
    m, src = R.family_multiplier("coronary artery disease", hist)
    assert m == 1.7 and "Premature" in src
    hist = [{"relation": "father", "condition": "heart attack", "onset": 70, "degree": 1, "sex": "male"}]
    assert R.family_multiplier("coronary artery disease", hist)[0] == 1.4, "late onset: the any-age rule"
    hist = [{"relation": "mother", "condition": "colon cancer", "onset": 48, "degree": 1, "sex": "female"},
            {"relation": "brother", "condition": "colorectal cancer", "onset": 60, "degree": 1, "sex": "male"}]
    assert R.family_multiplier("colorectal cancer", hist)[0] == 3.9, "two first-degree relatives"
    hist = [{"relation": "father", "condition": "alzheimer's disease", "onset": 65, "degree": 1, "sex": "male"}]
    assert R.family_multiplier("alzheimer's disease", hist)[0] == 2.5, "AD at 65 counts as early onset (<= 65)"
    assert R.family_multiplier("prostate cancer", [])[0] is None
    assert R.family_multiplier("prostate cancer", [{"relation": "uncle", "condition": "prostate cancer", "onset": 70, "degree": 2, "sex": "male"}])[0] is None, "second degree does not match a first-degree rule"


def test_referral_flags():
    hist = [{"relation": "father", "condition": "heart attack", "onset": 52, "degree": 1, "sex": "male"}]
    flags = R.referral_flags(hist, {"ldl": {"value": 5.2}})
    keys = {f["key"] for f in flags}
    assert "early_onset_cad" in keys and "nice_fh_like" in keys and all(f["evidence_tier"] == "T1" for f in flags)
    assert not any(f["key"] == "nice_fh_like" for f in R.referral_flags(hist, {"ldl": {"value": 3.0}}))
    lynch = [{"relation": "mother", "condition": "colon cancer", "onset": 45, "degree": 1, "sex": "female"},
             {"relation": "maternal_grandmother", "condition": "endometrial cancer", "onset": 60, "degree": 2, "sex": "female"},
             {"relation": "brother", "condition": "colorectal cancer", "onset": 55, "degree": 1, "sex": "male"}]
    assert any(f["key"] == "amsterdam_ii_like" for f in R.referral_flags(lynch, {}))


def test_overlay_and_inverse_normal():
    assert abs(R.z_from_percentile(50)) < 1e-6
    assert abs(R.z_from_percentile(97.7) - 2.0) < 0.02
    assert abs(R.z_from_percentile(2.3) + 2.0) < 0.02
    assert R.prs_overlay(0.10, None, 1.5) is None, "no z, no overlay"
    assert abs(R.prs_overlay(0.10, 0.0, 1.5) - 0.10) < 1e-9
    assert R.prs_overlay(0.10, 1.0, 1.5) > 0.10 and R.prs_overlay(0.10, -1.0, 1.5) < 0.10


def test_nothing_is_estimated_without_coefficients():
    assert R.calculator("PREVENT-2023") is None and R.calculator("QRISK3-2017") is None, \
        "coefficient files are not vendored; the stage must store coefficients_not_vendored, not a number"
    model = {"inputs": ["age", "sbp"], "sex": {"male": {"baseline_survival": 0.9, "terms": {"log_age": 1.0, "sbp": 0.01}, "means": {"log_age": 4.0, "sbp": 120}}}}
    risk, missing = R.cox_risk(model, "male", {"age": {"value": 55}, "sbp": {"value": 130}})
    assert risk is not None and 0 < risk < 1 and missing == []
    risk, missing = R.cox_risk(model, "male", {"age": {"value": 55}})
    assert risk is None and missing == ["sbp"], "a missing input is named, never defaulted"
    assert R._baseline_from_table({"male": {"10y": [[40, 50, 0.02], [50, 60, 0.05]]}}, "male", 55, 10) == 0.05
    assert R._baseline_from_table({"male": {"10y": [[40, 50, 0.02]]}}, "male", 55, 10) is None


class _Rows:
    def __init__(self, rows): self.rows = rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows


class _LabsOnly:
    """A connection that has blood results and nothing else."""
    def __init__(self, labs): self.labs = labs
    def execute(self, sql, params=None):
        return _Rows(self.labs if "blood_test_results" in sql else [])
    def rollback(self): pass


def _lab(value, unit, when, cid="ldl_cholesterol", name="LDL Cholesterol"):
    return {"biomarker_name": name, "value": value, "unit": unit, "test_date": when, "canonical_id": cid}


def test_an_unconvertible_lab_is_skipped_not_used_raw():
    # HUD-129: a raw mg/dL LDL read as mmol/L cleared the FH threshold.
    assert R._lab_in_canonical_units("ldl_cholesterol", 130, "mg/100ml") is None, "no written-down conversion"
    assert R._lab_in_canonical_units("ldl_cholesterol", 130, None) is None, "no unit, no guess"
    assert R._lab_in_canonical_units("ldl_cholesterol", 130, "  ") is None
    assert R._lab_in_canonical_units("ldl_cholesterol", "n/a", "mg/dL") is None, "a conversion error is a skip"
    v, u = R._lab_in_canonical_units("ldl_cholesterol", 130, "mg/dL")
    assert u == "mmol/L" and abs(v - 3.3618) < 1e-3, (v, u)
    assert R._lab_in_canonical_units("ldl_cholesterol", 5.2, "mmol/l") == (5.2, "mmol/L")
    assert R._lab_in_canonical_units("egfr", 88, "ml/min/1.7") == (88.0, "mL/min/1.73m^2"), "a spelling of the unit"

    father = [{"relation": "father", "condition": "heart attack", "onset": 50, "degree": 1, "sex": "male"}]
    inputs = R.gather_inputs(_LabsOnly([_lab(130, "mg/100ml", "2026-09-01")]), "u1")
    assert inputs["ldl"]["value"] is None, inputs
    assert not any(f["key"] == "nice_fh_like" for f in R.referral_flags(father, inputs)), "no false FH referral"
    # A newer unconvertible row doesn't block an older one that converts.
    inputs = R.gather_inputs(_LabsOnly([_lab(130, "mg/100ml", "2026-09-01"), _lab(3.1, "mmol/L", "2026-03-01")]), "u1")
    assert inputs["ldl"]["value"] == 3.1 and inputs["ldl"]["date"] == "2026-03-01", inputs
    # A convertible mg/dL value is converted, and judged in mmol/L.
    inputs = R.gather_inputs(_LabsOnly([_lab(130, "mg/dL", "2026-09-01")]), "u1")
    assert inputs["ldl"]["unit"] == "mmol/L" and inputs["ldl"]["value"] < 4.9
    assert not any(f["key"] == "nice_fh_like" for f in R.referral_flags(father, inputs))
    inputs = R.gather_inputs(_LabsOnly([_lab(200, "mg/dL", "2026-09-01")]), "u1")   # 5.17 mmol/L
    assert any(f["key"] == "nice_fh_like" for f in R.referral_flags(father, inputs))


def test_calculators_refuse_ages_outside_their_validated_range():
    model = {"inputs": ["age", "sbp"], "sex": {"male": {"baseline_survival": 0.9, "terms": {"log_age": 1.0, "sbp": 0.01},
                                                         "means": {"log_age": 4.0, "sbp": 120}}}}
    for name, lo, hi in (("PREVENT-2023", 30, 79), ("QRISK3-2017", 25, 84)):
        for age in (lo, lo + 0.1, 55, hi, hi + 0.9):
            assert R.age_outside_validated_range(name, age) is None, (name, age)
            risk, missing = R.cox_risk(model, "male", {"age": {"value": age}, "sbp": {"value": 130}}, name)
            assert risk is not None and missing == [], (name, age, missing)
        for age in (lo - 0.1, lo - 5, hi + 1, 95):
            reason = R.age_outside_validated_range(name, age)
            assert reason and name in reason and f"{lo}-{hi}" in reason, (name, age, reason)
            risk, missing = R.cox_risk(model, "male", {"age": {"value": age}, "sbp": {"value": 130}}, name)
            assert risk is None and missing == [reason], (name, age, missing)
        risk, missing = R.cox_risk(model, "male", {"sbp": {"value": 130}}, name)
        assert risk is None and missing == ["age"], "no age, no number for a ranged model"
    assert R.VALIDATED_AGE_RANGES.keys() >= {m for spec in R.CONDITIONS.values() for m in spec["calculators"]}, \
        "every calculator the stage runs has a validated age range"


def _stage_statuses(age, labs=None, panel_hr=None, prs_rows=None):
    """run_stage against a fake connection with vendored-looking
    coefficients; what it stores per (condition, model, horizon, apoe_excluded):
    (status, missing inputs, referral flags, HR per SD). The version is part of
    the key: both versions are written, and one keyed without it would have the
    excluded rows overwrite the full ones. `panel_hr` is the HR per SD the
    panel reports for every score; `prs_rows` the stored prs_scores rows."""
    stored = {}

    class Conn:
        def execute(self, sql, params=None):
            if "INSERT INTO absolute_risk" in sql:
                key = (params[1], params[2], params[4], bool(params[-1]))
                assert key not in stored, f"{key} written twice in one run"
                stored[key] = (params[6], json.loads(params[23]), json.loads(params[24]), params[17])
                return _Rows([])
            if "FROM prs_scores" in sql:
                return _Rows(prs_rows or [])
            if "FROM user_profile" in sql:
                dob = date.today().replace(year=date.today().year - age) - timedelta(days=30)
                return _Rows([{"date_of_birth": dob, "height_cm": 180}])
            if "sex_profile" in sql:
                return _Rows([{"sex_profile": "male", "sex_inferred": None}])
            if "FROM family_medical_history" in sql:
                return _Rows([{"relation": "father", "condition": "heart attack", "age_of_onset": 50, "degree": 1,
                               "condition_code": None, "confirmed": True, "notes": None},
                              {"relation": "mother", "condition": "colon cancer", "age_of_onset": 45, "degree": 1,
                               "condition_code": None, "confirmed": True, "notes": None},
                              {"relation": "brother", "condition": "colorectal cancer", "age_of_onset": 55, "degree": 1,
                               "condition_code": None, "confirmed": True, "notes": None},
                              {"relation": "maternal_grandmother", "condition": "endometrial cancer", "age_of_onset": 60,
                               "degree": 2, "condition_code": None, "confirmed": True, "notes": None}])
            if "blood_test_results" in sql:
                return _Rows(labs or [_lab(5.4, "mmol/L", "2026-09-01")])
            return _Rows([])
        def rollback(self): pass
        def commit(self): pass

    model = {"version": "test", "horizon_years": 10, "inputs": ["age"],
             "sex": {"male": {"baseline_survival": 0.95, "terms": {"log_age": 1.0}, "means": {"log_age": 4.0}}}}
    real_calc, real_panel = R.calculator, None
    import backend.services.prs_scoring as P
    real_panel = P.panel_entry
    R.calculator = lambda name: model
    P.panel_entry = lambda pgs_id: ({"hr_per_sd": panel_hr, "publication": {"first_author": "Test", "year": 2020}}
                                    if panel_hr else {})
    try:
        result = R.run_stage(Conn(), "u1")
    finally:
        R.calculator, P.panel_entry = real_calc, real_panel
    return stored, result


def test_the_stage_stores_out_of_range_and_files_each_flag_under_its_condition():
    stored, result = _stage_statuses(27)
    assert stored[("cardiovascular disease", "PREVENT-2023", 10, False)][0] == "out_of_range"
    assert "30-79" in stored[("cardiovascular disease", "PREVENT-2023", 10, False)][1][0]
    assert stored[("cardiovascular disease", "QRISK3-2017", 10, False)][0] == "estimated", "27 is inside QRISK3's 25-84"
    stored, _ = _stage_statuses(60)
    assert stored[("cardiovascular disease", "PREVENT-2023", 10, False)][0] == "estimated"
    # Both versions are stored for a condition whose score has an excluded one,
    # side by side; a condition whose score has none stores only the full one.
    for model in ("PREVENT-2023", "QRISK3-2017"):
        assert stored[("cardiovascular disease", model, 10, True)][0] == "estimated", model
    for c in ("coronary artery disease", "type 2 diabetes"):
        assert (c, "incidence-x-PRS", 10, False) in stored, c
    assert ("coronary artery disease", "incidence-x-PRS", 10, True) in stored
    assert ("type 2 diabetes", "incidence-x-PRS", 10, True) not in stored, "PGS000125 has no APOE region"
    assert {k[3] for k in stored} == {False, True}
    keys = {f["key"] for f in result["referral_flags"]}
    assert keys == {"amsterdam_ii_like", "nice_fh_like", "early_onset_cad"}, keys
    flags_on = lambda c: {f["key"] for f in stored[(c, "incidence-x-PRS", 10, False)][2]}  # noqa: E731
    assert flags_on("colorectal cancer") == {"amsterdam_ii_like"}
    assert flags_on("coronary artery disease") == {"early_onset_cad", "nice_fh_like"}
    assert flags_on("cardiovascular disease") == {"nice_fh_like", "early_onset_cad"}, "premature CHD is a QRISK3 input"
    for c in ("type 2 diabetes", "atrial fibrillation", "prostate cancer", "breast cancer", "alzheimer's disease"):
        assert flags_on(c) == set(), (c, flags_on(c))


def test_every_referral_criterion_lands_on_some_condition():
    for crit in R.family_rules()["referral_criteria"]:
        rows = R.REFERRAL_ROWS_BY_KEY.get(crit["key"], (crit["condition"],))
        assert rows and all(r in R.CONDITIONS for r in rows), f"{crit['key']} would attach to no row: {rows}"


def test_a_flag_with_no_resolvable_condition_stays_on_every_row():
    import logging
    seen = []
    handler = logging.Handler()
    handler.emit = lambda rec: seen.append(rec.getMessage())
    R.logger.addHandler(handler)
    try:
        orphan = {"key": "some_future_criterion", "label": "x"}             # no condition, key not in the rules
        foreign = {"key": "other", "label": "y", "condition": "not a condition we have rows for"}
        for c in R.CONDITIONS:
            got = R.flags_for_condition(c, [orphan, foreign])
            assert got == [orphan, foreign], (c, got)
    finally:
        R.logger.removeHandler(handler)
    assert any("some_future_criterion" in m and "every row" in m for m in seen), seen


def test_a_skipped_lab_is_named_and_a_stand_in_must_be_recent():
    today = date.today()
    newer, recent, stale = (str(today - timedelta(days=d)) for d in (30, 365 * 2, 365 * 6))
    inputs = R.gather_inputs(_LabsOnly([_lab(130, None, newer), _lab(3.1, "mmol/L", recent)]), "u1")
    assert inputs["ldl"]["value"] == 3.1 and inputs["ldl"]["date"] == recent, inputs
    assert R.lab_notes(inputs) == [f"LDL of {newer} has no usable unit (none recorded)"], R.lab_notes(inputs)
    inputs = R.gather_inputs(_LabsOnly([_lab(130, "mg/100ml", newer), _lab(3.1, "mmol/L", stale)]), "u1")
    assert inputs["ldl"]["value"] is None, "a stand-in older than the cutoff is not used"
    assert R.lab_notes(inputs) == [f"LDL of {newer} has no usable unit (mg/100ml)",
                                   f"LDL of {stale} is more than {R.STAND_IN_MAX_AGE_YEARS} years old; not used in its place"]
    assert R.STAND_IN_MAX_AGE_YEARS == 5
    # The cutoff is for stand-ins only: an old value nobody displaced stays.
    inputs = R.gather_inputs(_LabsOnly([_lab(3.1, "mmol/L", stale)]), "u1")
    assert inputs["ldl"]["value"] == 3.1 and R.lab_notes(inputs) == []
    # A cox model sees the gap as a missing input, and the stage stores the note.
    model = {"inputs": ["ldl"], "sex": {"male": {"baseline_survival": 0.9, "terms": {"ldl": 0.1}}}}
    inputs = R.gather_inputs(_LabsOnly([_lab(130, None, newer)]), "u1")
    assert R.cox_risk(model, "male", inputs) == (None, ["ldl"])


def test_the_stage_records_a_skipped_lab_on_its_rows():
    # The fake returns rows in the order given, newest first as the query does.
    stored, _ = _stage_statuses(60, labs=[_lab(140, "mg/100ml", str(date.today())), _lab(5.4, "mmol/L", "2026-01-01")])
    note = f"LDL of {date.today()} has no usable unit (mg/100ml)"
    assert all(note in missing for (status, missing, flags, _hr) in stored.values()), stored


def test_insight_items_carry_only_their_own_condition_flags():
    os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
    from backend.services import dna_insights as DI
    lynch = {"key": "amsterdam_ii_like", "label": "Lynch syndrome referral (Amsterdam II-style)", "rule": "r",
             "action": "a", "source": "s", "relatives": []}       # stored before flags carried a condition
    fh = {**lynch, "key": "nice_fh_like", "label": "FH assessment (NICE CG71-style)", "condition": "familial hypercholesterolaemia"}
    cad = {**lynch, "key": "early_onset_cad", "label": "Enhanced cardiovascular screening", "condition": "coronary artery disease"}
    every = [lynch, fh, cad]

    def row(condition, status="incidence_table_not_vendored"):
        return {"condition": condition, "model": "incidence-x-PRS", "horizon_years": 10, "status": status,
                "family_multiplier": None, "missing_inputs": [], "referral_flags": every}

    items = {i["condition"]: i for i in DI._absolute_risk_items(
        [row("cardiovascular disease"), row("colorectal cancer"), row("coronary artery disease"), row("type 2 diabetes")])}
    labels = lambda c: {f["label"] for f in items[c]["referral_flags"]}  # noqa: E731
    assert labels("cardiovascular disease") == {fh["label"], cad["label"]}, "no Lynch flag on the CVD item"
    assert labels("colorectal cancer") == {lynch["label"]}
    assert labels("coronary artery disease") == {fh["label"], cad["label"]}
    assert "type 2 diabetes" not in items, "a condition with no flag, estimate or multiplier has no item"
    assert "Lynch" not in items["cardiovascular disease"]["detail"]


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
