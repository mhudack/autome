"""Tests for the Levine PhenoAge formula + marker resolution (#68).
`python backend/services/test_phenoage.py`."""

import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from phenoage import compute_phenoage, resolve_markers  # noqa: E402

# A healthy-ish reference marker set for a 46-year-old.
HEALTHY = dict(albumin=47, creatinine=85, glucose=4.8, crp=0.5,
               lymphocyte_pct=33, mcv=88, rdw=12.8, alp=62, wbc=5.5)


def _row(name, value, unit, report_id, d):
    return {"name": name, "value": value, "unit": unit,
            "report_id": report_id, "date": date.fromisoformat(d)}


AS_OF = date.fromisoformat("2002-08-01")


def _base_panel(report_id=1, d="2002-08-01"):
    """A complete draw, minus the lymphocyte marker (added per-test)."""
    return [
        _row("Albumin", 45, "g/L", report_id, d),
        _row("Creatinine", 90, "umol/L", report_id, d),
        _row("Glucose", 5.0, "mmol/L", report_id, d),
        _row("hs-CRP", 1.0, "mg/L", report_id, d),
        _row("MCV", 88, "fL", report_id, d),
        _row("RDW", 12.8, "%", report_id, d),
        _row("ALP", 62, "U/L", report_id, d),
        _row("White blood cells", 6.0, "x10^9/L", report_id, d),
    ]


def test_healthy_near_chronological():
    r = compute_phenoage(HEALTHY, 46)
    # Good markers -> biological age at or below chronological.
    assert r["delta"] <= 2, r
    assert 30 < r["phenoage"] < 50, r


def test_regression_lock():
    # Locks the coefficients/transcription; value from this implementation.
    r = compute_phenoage(HEALTHY, 46)
    assert abs(r["phenoage"] - 34.8) < 0.3, r["phenoage"]


def test_worse_markers_increase_age():
    worse = dict(HEALTHY, glucose=9.0, crp=8.0, rdw=16.0, wbc=9.0, albumin=38)
    assert compute_phenoage(worse, 46)["phenoage"] > compute_phenoage(HEALTHY, 46)["phenoage"]


def test_age_term_monotonic():
    young = compute_phenoage(HEALTHY, 30)["phenoage"]
    old = compute_phenoage(HEALTHY, 60)["phenoage"]
    assert old > young


def test_lymph_count_converts_with_same_draw_wbc():
    rows = _base_panel() + [_row("Lymphocytes", 1.8, "x10^9/L", 1, "2002-08-01")]
    markers, dates, flags, missing = resolve_markers(rows, AS_OF)
    assert not missing, missing
    assert abs(markers["lymphocyte_pct"] - 30.0) < 0.1, markers["lymphocyte_pct"]
    assert markers["wbc"] == 6.0


def test_lymph_percent_passes_through():
    rows = _base_panel() + [_row("Lymphocyte %", 33.0, "%", 1, "2002-08-01")]
    markers, _, _, missing = resolve_markers(rows, AS_OF)
    assert not missing, missing
    assert markers["lymphocyte_pct"] == 33.0


def test_lymph_count_no_same_draw_wbc_is_flagged_and_excluded():
    # WBC comes from a different report than the lymphocyte count -> not convertible.
    rows = _base_panel()
    rows = [r for r in rows if r["name"] != "White blood cells"]
    rows += [_row("White blood cells", 6.0, "x10^9/L", 2, "2001-10-01"),
             _row("Lymphocytes", 1.8, "x10^9/L", 1, "2002-08-01")]
    markers, _, flags, missing = resolve_markers(rows, AS_OF)
    assert "lymphocyte_pct" in missing
    assert "lymphocyte_absolute_no_same_draw_wbc" in flags, flags
    assert "lymphocyte_pct" not in markers


def test_absolute_count_in_pct_field_blocked_by_gate():
    # 2.0 read straight as a percentage (no unit conversion) is below the 5-60
    # plausibility gate -> excluded, not fed to the model.
    rows = _base_panel() + [_row("Lymphocyte %", 2.0, "%", 1, "2002-08-01")]
    markers, _, flags, missing = resolve_markers(rows, AS_OF)
    assert "lymphocyte_pct" in missing
    assert any("lymphocyte_pct_out_of_range" in f for f in flags), flags


def test_absurd_glucose_creatinine_alp_are_gated():
    # Glucose 5000 used to overflow math.exp and break the endpoint (HUD-28).
    for name, key, bad in (("Glucose", "glucose", 5000.0), ("Creatinine", "creatinine", 1e6),
                           ("ALP", "alp", float("nan"))):
        rows = _base_panel() + [_row("Lymphocyte %", 33.0, "%", 1, "2002-08-01")]
        rows = [dict(r, value=bad) if r["name"] == name else r for r in rows]
        markers, _, flags, missing = resolve_markers(rows, AS_OF)
        assert key in missing, (name, missing)
        assert any(f.startswith(f"{key}_out_of_range") for f in flags), flags


def test_glucose_random_excluded_and_flagged():
    rows = _base_panel() + [_row("Lymphocyte %", 33.0, "%", 1, "2002-08-01")]
    rows = [r for r in rows if r["name"] != "Glucose"]
    rows += [_row("Glucose (Random)", 4.8, "mmol/L", 1, "2002-08-01")]
    markers, _, flags, missing = resolve_markers(rows, AS_OF)
    assert "glucose" in missing
    assert "glucose_random_excluded" in flags, flags


def test_wbc_name_case_insensitive():
    rows = _base_panel() + [_row("Lymphocyte %", 33.0, "%", 1, "2002-08-01")]
    markers, _, _, missing = resolve_markers(rows, AS_OF)
    assert markers.get("wbc") == 6.0, "‘White blood cells’ must resolve to wbc"


def test_synthetic_multi_panel_regression():
    # Three synthetic draws exercise recency, fasting status and WBC matching.
    rows = [
        _row("Albumin", 42.0, "g/L", 2, "2002-01-01"),
        _row("Creatinine", 75.0, "umol/L", 2, "2002-01-01"),
        _row("ALP", 70.0, "U/L", 2, "2002-01-01"),
        _row("MCV", 90.0, "fL", 4, "2001-10-01"),
        _row("RDW", 13.0, "%", 4, "2001-10-01"),
        _row("Glucose (Random)", 7.0, "mmol/L", 4, "2001-10-01"),
        _row("White Cell Count", 8.0, "x10^9/L", 4, "2001-10-01"),
        _row("Glucose", 5.0, "mmol/L", 8, "2002-08-01"),
        _row("hs-CRP", 1.0, "mg/L", 8, "2002-08-01"),
        _row("Lymphocytes", 1.8, "x10^9/L", 8, "2002-08-01"),
        _row("White blood cells", 6.0, "x10^9/L", 8, "2002-08-01"),
    ]
    markers, dates, flags, missing = resolve_markers(rows, AS_OF)
    assert not missing, missing
    assert abs(markers["lymphocyte_pct"] - 30.0) < 0.1
    assert markers["wbc"] == 6.0 and dates["wbc"] == date.fromisoformat("2002-08-01")
    assert markers["glucose"] == 5.0 and dates["glucose"] == date.fromisoformat("2002-08-01")
    assert "glucose_random_excluded" not in flags  # a valid Glucose exists
    r = compute_phenoage(markers, 50)
    assert r["phenoage"] == 42.5
    assert r["delta"] == -7.5
    assert r["mortality_risk_10yr"] == 0.0237


def test_canonical_display_names_complete_the_panel():
    """Since m139 a stored row carries the registry's display name, so a
    panel is "Mean corpuscular volume", not "MCV". PhenoAge looked only for
    the abbreviations, and no canonical panel ever completed."""
    import biomarker_registry as R
    d = "2002-08-01"
    printed = [("Albumin", 45, "g/L"), ("Creatinine", 90, "umol/L"), ("Glucose", 5.0, "mmol/L"),
               ("hs-CRP", 1.0, "mg/L"), ("MCV", 88, "fL"), ("RDW", 12.8, "%"),
               ("Alkaline Phosphatase", 62, "U/L"), ("WBC", 6.0, "x10^9/L"), ("Lymphocyte %", 30, "%")]
    rows = [_row(R.display_name_of(n, u), v, u, 1, d) for n, v, u in printed]
    assert {r["name"] for r in rows} >= {"Mean corpuscular volume", "Red cell distribution width"}
    markers, _, _, missing = resolve_markers(rows, AS_OF)
    assert not missing, missing
    assert markers["mcv"] == 88 and markers["rdw"] == 12.8


# --- HUD-28 physician review ----------------------------------------------------

def _with_lymph(rows, report_id=1, d="2002-08-01"):
    return rows + [_row("Lymphocyte %", 33, "%", report_id, d)]


def _replace(rows, name, **kw):
    out = []
    for r in rows:
        out.append({**r, **kw} if r["name"] == name else r)
    return out


def test_random_glucose_stored_as_glucose_is_excluded():
    # Since m139 "Glucose (Random)" is stored as "Glucose", sample_condition
    # 'random', the lab's name in original_name.
    rows = _replace(_with_lymph(_base_panel()), "Glucose", value=9.8, sample_condition="random",
                    original_name="Glucose (Random)")
    markers, _, flags, missing = resolve_markers(rows, AS_OF)
    assert "glucose" in missing and "glucose" not in markers, markers
    assert "glucose_random_excluded" in flags, flags
    # By original_name alone, too.
    rows = _replace(_with_lymph(_base_panel()), "Glucose", original_name="Random Glucose")
    assert "glucose" in resolve_markers(rows, AS_OF)[3]
    rows = _replace(_with_lymph(_base_panel()), "Glucose", sample_condition="non_fasting")
    assert "glucose" in resolve_markers(rows, AS_OF)[3]
    # Any spelling of the state, read the way storage reads it (HUD-28).
    for printed in ("Glucose, Non Fasting", "Glucose Non-Fasting", "Glucose Random",
                    "Non-fasting glucose", "GLUCOSE, RANDOM"):
        rows = _replace(_with_lymph(_base_panel()), "Glucose", original_name=printed)
        assert "glucose" in resolve_markers(rows, AS_OF)[3], printed
    rows = _replace(_with_lymph(_base_panel()), "Glucose", original_name="Glucose, Fasting")
    assert "glucose" not in resolve_markers(rows, AS_OF)[3]


def test_post_load_glucose_is_excluded():
    """HUD-81: an OGTT's 2-hour glucose is not a fasting one, by its stored
    tag or, for rows tagged 'fasting' before HUD-81, by the printed name."""
    rows = _replace(_with_lymph(_base_panel()), "Glucose", value=7.8, sample_condition="post_load",
                    original_name="Glucose 2hr Post Fasting")
    assert "glucose" in resolve_markers(rows, AS_OF)[3]
    rows = _replace(_with_lymph(_base_panel()), "Glucose", value=7.8, sample_condition="fasting",
                    original_name="Glucose 2hr Post Fasting")
    assert "glucose" in resolve_markers(rows, AS_OF)[3]
    for printed in ("Glucose, 2 Hour Postprandial", "OGTT 120 min", "Glucose PP"):
        rows = _replace(_with_lymph(_base_panel()), "Glucose", original_name=printed)
        assert "glucose" in resolve_markers(rows, AS_OF)[3], printed
    # The OGTT's fasting draw is used.
    rows = _replace(_with_lymph(_base_panel()), "Glucose", original_name="Glucose, Fasting (OGTT)",
                    sample_condition="fasting")
    assert "glucose" not in resolve_markers(rows, AS_OF)[3]


def test_older_fasting_glucose_wins_over_newer_random():
    rows = _replace(_with_lymph(_base_panel()), "Glucose", date=date.fromisoformat("2002-05-01"))
    rows.append({**_row("Glucose", 9.8, "mmol/L", 2, "2002-08-01"), "sample_condition": "random"})
    markers, dates, flags, missing = resolve_markers(rows, AS_OF)
    assert markers["glucose"] == 5.0 and str(dates["glucose"]) == "2002-05-01", (markers, dates)
    assert "glucose_random_excluded" not in flags


def test_fasting_and_unstated_glucose_are_used():
    for cond in (None, "fasting"):
        rows = _replace(_with_lymph(_base_panel()), "Glucose", sample_condition=cond)
        markers, _, _, missing = resolve_markers(rows, AS_OF)
        assert not missing and markers["glucose"] == 5.0, (cond, missing)


def _crp_panel(*crps):
    rows = [r for r in _with_lymph(_base_panel()) if r["name"] != "hs-CRP"]
    return rows + list(crps)


def test_censored_standard_crp_is_excluded():
    rows = _crp_panel({**_row("CRP", 5.0, "mg/L", 1, "2002-08-01"), "value_comparator": "<"})
    markers, _, flags, missing = resolve_markers(rows, AS_OF)
    assert "crp" in missing, markers
    assert any(f.startswith("crp_censored_excluded") for f in flags), flags


def test_censored_crp_falls_back_to_an_older_measured_one():
    rows = _crp_panel({**_row("CRP", 5.0, "mg/L", 2, "2002-08-01"), "value_comparator": "<"},
                      _row("CRP", 1.2, "mg/L", 1, "2002-03-01"))
    markers, _, flags, missing = resolve_markers(rows, AS_OF)
    assert markers["crp"] == 1.2, markers
    assert any(f.startswith("crp_censored_excluded") for f in flags), flags


def test_low_censored_crp_is_used_at_the_limit_and_flagged():
    rows = _crp_panel({**_row("hs-CRP", 0.3, "mg/L", 1, "2002-08-01"), "value_comparator": "<"})
    markers, _, flags, missing = resolve_markers(rows, AS_OF)
    assert not missing and markers["crp"] == 0.3
    assert "crp_censored_at_limit(<0.3)" in flags, flags
    rows = _crp_panel({**_row("CRP", 0.5, "mg/L", 1, "2002-08-01"), "value_comparator": "<"})
    markers, _, flags, _ = resolve_markers(rows, AS_OF)
    assert markers["crp"] == 0.5 and "crp_censored_at_limit(<0.5)" in flags


def test_hs_crp_is_preferred_on_the_same_draw():
    rows = _crp_panel(_row("CRP", 4.0, "mg/L", 1, "2002-08-01"),
                      _row("hs-CRP", 0.7, "mg/L", 1, "2002-08-01"))
    markers, _, flags, _ = resolve_markers(rows, AS_OF)
    assert markers["crp"] == 0.7, markers
    assert not any(f.startswith("crp_censored") for f in flags), flags
    # A measured standard CRP from a later draw is newer data and is used.
    rows = _crp_panel(_row("CRP", 2.0, "mg/L", 2, "2002-08-01"),
                      _row("hs-CRP", 0.7, "mg/L", 1, "2002-02-01"))
    assert resolve_markers(rows, AS_OF)[0]["crp"] == 2.0


def test_censored_crp_lowers_nothing_else():
    # A complete panel with a censored CRP excluded still computes when an
    # hs-CRP exists; the censored one never reaches the formula.
    rows = _crp_panel({**_row("CRP", 5.0, "mg/L", 2, "2002-08-01"), "value_comparator": "<"},
                      _row("hs-CRP", 0.4, "mg/L", 1, "2002-08-01"))
    markers, _, _, missing = resolve_markers(rows, AS_OF)
    assert not missing and markers["crp"] == 0.4


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t(); print(f"  ok   {t.__name__}")
        except AssertionError as e:
            failed += 1; print(f"  FAIL {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
