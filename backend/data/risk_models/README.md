# Absolute-risk models

`backend/services/absolute_risk.py` runs the calculators whose coefficients
are vendored here. **A calculator with no coefficient file is not run and its
row says so** (`status: coefficients_not_vendored`); nothing is estimated from
remembered numbers.

| model | file | status |
|-------|------|--------|
| AHA PREVENT (2023), 10-year total CVD, base model | `prevent_2023.json` | not vendored — transcribe from Khan et al., Circulation 2024, supplement (sex-specific coefficients on log-age, non-HDL, HDL, SBP, diabetes, smoking, eGFR, BMI, statin, antihypertensive) |
| QRISK3 (2017), 10-year CVD | `qrisk3_2017.json` | not vendored — transcribe from the published open-source implementation (Hippisley-Cox 2017, BMJ; qrisk.org) |
| Population 10-year / lifetime incidence by age and sex (T2D, AF, CRC, prostate, breast) | `incidence_<region>.json` | not vendored — SEER (US) / ONS and UK Biobank (UK) tables |
| PRS hazard ratio per SD, per score | `panel.json` → `hr_per_sd` | not filled — from each score's publication |
| Family-history multipliers | `family_history_multipliers.json` | vendored, sources named per rule |

File shape for a Cox-type model:

```
{ "model": "PREVENT-2023-base", "version": "…", "source": "…",
  "horizon_years": 10,
  "sex": { "male": { "baseline_survival": 0.9…, "terms": { "log_age": …, … } },
           "female": { … } },
  "inputs": ["age", "sex", "sbp", "total_cholesterol", "hdl", "smoking", "diabetes", "bmi", "egfr", "statin", "bp_treatment"] }
```
