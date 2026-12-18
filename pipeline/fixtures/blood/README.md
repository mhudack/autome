# US blood-test import corpus (HUD-65)

Ten synthetic lab reports in the layouts US users will upload, each with the
ground truth a person would write down from it. They exist so the rule-based
parser (`pipeline/blood_test_parser.py`, built on UK Alderley and TDL reports)
can be taught Quest, Labcorp, Function Health and Epic MyChart.

**Every patient, specimen number, physician, address, laboratory site and
result value here is synthetic.** No real person's report and no third-party
PDF is in this directory. The real samples studied below were read only for
their structure (column order, header and footer wording, flag, range and
unit conventions); none of their values were reused.

## Files

| Fixture | Mimics | Studied from |
|---|---|---|
| `quest_lipid_cmp_cbc` | Quest standard patient report: *Test Name / In Range / Out Of Range / Reference Range / Lab*. Lipid panel, CMP, CBC with differential; 2 pages, CBC split across the break | Header and footer: Quest's own sample report, [DRPwS_sample_report.pdf](https://www.questdiagnostics.com/content/dam/corporate/unrestricted/documents/other/drpws_sample_report/DRPwS_sample_report.pdf). Result-table columns: **not verified** against a downloadable sample (see Gaps) |
| `quest_thyroid_vitd_a1c` | Quest panel report: *Test Name / Result / Reference Range/Comments*, `See Note N` under rows, notes gathered at the end. TSH, free T4/T3, vitamin D, A1c, insulin, ferritin, B12 `>2000`, hs-CRP `<0.2` | [DRPwS_sample_report.pdf](https://www.questdiagnostics.com/content/dam/corporate/unrestricted/documents/other/drpws_sample_report/DRPwS_sample_report.pdf) (verified: column heads, `65-99 mg/dL`, `> OR = 46 mg/dL`, `<5.7 % of total Hgb`, `mg/dL (calc)`, `See Note 1`) |
| `labcorp_lipid_cmp_cbc` | Labcorp Enterprise Report **Version 2.00**: *Test / Current Result and Flag / Previous Result and Date / Units / Reference Interval*, superscript lab codes, previous results filled in. Lipid, CMP (14), CBC with diff; 2 pages | Labcorp sample, [labcorp.com/assets/1724](https://www.labcorp.com/assets/1724) (verified) |
| `labcorp_thyroid_vitd_a1c` | Labcorp Enterprise Report **Version 1.00**: *TESTS / RESULT / FLAG / UNITS / REFERENCE INTERVAL / LAB*. Thyroid panel, A1c, vitamin D, cardiac CRP `<0.30`, iron, B12, folate `>20.0`, with comment blocks | Labcorp samples [assets/1725](https://www.labcorp.com/assets/1725), [assets/1698](https://www.labcorp.com/assets/1698) (verified) |
| `labcorp_ondemand_consumer` | Labcorp OnDemand (consumer-ordered) result: the v2.00 report with no previous results, a qualitative `Non Reactive` row and the T. Chol/HDL risk table | v2.00 layout from [assets/1724](https://www.labcorp.com/assets/1724). OnDemand's own PDF is **approximated**: OnDemand states its downloadable report is the same official report a doctor gets ([help](https://patient.labcorp.com/help-center/q-and-a/3000/2)), but no sample is public |
| `labcorp_legacy_doc1` | Older Labcorp "DOC1" report: boxed label-over-value header, two-digit years, U+2212 minus signs in ranges and IDs | Labcorp samples [assets/1727](https://www.labcorp.com/assets/1727), [assets/1731](https://www.labcorp.com/assets/1731) (verified: the minus signs are real) |
| `function_health_export` | Function Health results PDF: grouped Out of Range / In Range / Other, then by category; status words; `≥`/`≤` and `µ` | **Approximated.** No public sample; built from descriptions of the dashboard and export ([Empirical Health help](https://help.empirical.health/article/18-how-to-export-function-health-results), [review](https://healnourishgrow.com/function-health-review/)) |
| `epic_mychart_printout` | Epic MyChart "Test Details" page printed from a browser: one block per component, `Normal range:` line, range-bar end labels, `Value` line, provider comment, browser header and URL footer | MyChart help ([UCSF](https://ucsfmychart.ucsfmedicalcenter.org/UCSFMyChart/es-US/docs/HelpCenter/TestResults.pdf), [mychart.org](https://www.mychart.org/l/en-us/help/test-results/)). Block layout is **approximated** from screenshots; exact print markup varies by health system and MyChart version |
| `unknown_two_column_screening` | A layout no rule will know: two tables side by side, result before name, `^`/`v` flags, `12-AUG-2025` | Invented, for the vision fallback |
| `mixed_si_conventional_units` | One report mixing SI and conventional units, the same analyte printed in both, `* HIGH` flags, `µ` | Invented (international-patient style report) |

Regenerate with `make_fixtures.py` (instructions in its docstring; needs
reportlab, which only the generating venv has). Output is byte-for-byte
reproducible. `test_blood_corpus.py` checks the PDFs and expected files agree;
it does not test the parser.

## Expected files

`<name>.expected.json` follows the shape `parse_blood_test_pdf` returns:

```json
{"fixture": "...pdf", "lab_name": "Quest Diagnostics", "test_date": "2025-08-12",
 "lab_no": "ZX123456Q",
 "biomarkers": [{"name": "HDL CHOLESTEROL", "value": 38.0, "value_text": "38",
                 "unit": "mg/dL", "range_low": 40, "range_high": null,
                 "range_text": "> OR = 40", "flag": "L"}]}
```

- `name` is exactly as printed, not normalized. `category` is left out: it is
  derived by the parser, not read from the page.
- `value_text` is the result as printed. `value` is its number the way
  `parse_value` reads it: `<0.5` → 0.5, `>2000` → 2000, `NEGATIVE`,
  `Non Reactive`, `SEE NOTE:` → null.
- `range_text` is the range as printed **without** the unit; the bounds are
  what a person reads off it. Strictness is not encoded: `>39` gives
  `range_low: 39`. "Not Estab." is a range text with no bounds.
- `flag` is `H`, `L`, `A` (abnormal or critical with no direction: MyChart's
  `Critical`), or null. `High`, `Above Range`, `* HIGH`, `^`, `HH`, `(H)`,
  `*H`, `Critical High` all become `H`. The parser also returns `critical`
  (HUD-95), true for `HH`, `LL`, `AA`, `CH`, `CL` and `Critical`/`Panic`
  in any direction; the expected files leave it out, and
  `pipeline/test_blood_parse_coverage.py` checks it.
- `test_date` is the collection date. `lab_no` is the specimen/accession
  number, or null when the page has none.
- Rows are every printed result, including percentage differentials and
  qualitative results. Not rows: previous results, comments, risk tables,
  "Personal factors", range-bar labels.
- `notes`, where present, names the fixture's trap.

## Layout notes for the parser engineer

These describe what `pdfplumber`'s `extract_text()` produces, which is what
the parser sees.

### Dates are US: MM/DD/YYYY

The single change that matters for every US layout: `parse_date` tries
`%d/%m/%Y` first, so today `08/12/2025` is read as **December 8**. Every
Quest, Labcorp and MyChart date is month-first. Labcorp DOC1 and MyChart use
two-digit years (`06/10/25`); MyChart's header also writes `Aug 12, 2025`.

### Quest Diagnostics

Identify by: `Report Status: Final`, `Patient Information Specimen Information
Client Information`, footer `CLIENT SERVICES: 866.697.8378 SPECIMEN: … PAGE 1 OF 2`
and the trademark line `Quest, Quest Diagnostics, the associated logo …`,
`PERFORMING SITE:`.

Header: three columns share baselines, so lines mix fields from different
columns: `Gender: M Fasting: Y Collected: 08/12/2025 / 08:41 EDT 100 SAMPLE ROAD`.
Take the date from `Collected: MM/DD/YYYY`. The header repeats on every page.

Standard layout (`quest_lipid_cmp_cbc`) rows:

```
LIPID PANEL, STANDARD
CHOLESTEROL, TOTAL 212 H <200 mg/dL Z4M
HDL CHOLESTEROL 38 L > OR = 40 mg/dL Z4M
TRIGLYCERIDES 148 <150 mg/dL Z4M
LDL-CHOLESTEROL 145 H mg/dL (calc) Z4M
Reference range: <100
```

- Names are upper case and contain commas and parentheses
  (`UREA NITROGEN (BUN)`, `PROTEIN, TOTAL`). Panel headings are rows with no value.
- In Range vs Out Of Range is only an x position; in the text, an
  out-of-range result is the value followed by ` H` or ` L`. Abnormal rows are bold.
- **The unit lives in the reference-range column**, after the range:
  `65-99 mg/dL`, `> OR = 60 mL/min/1.73m2`, `<5.0 (calc)` (ratio, no unit),
  `1.9-3.7 g/dL (calc)`. `(calc)` is not a unit.
- Range forms: `65-99`, `<200`, `> OR = 40`, `< OR = 18.4`, and none at all
  (`mg/dL (calc)`), in which case the range may be in the note:
  `Reference range: <100` on the next line (LDL).
- The trailing `Z4M` is the performing-site code. Not every code has a digit:
  letters-only codes (`EN`, `EZ`, `TP`, `AMD`) are common, and a report whose
  panels ran at two sites prints two codes. `quest_lipid_cmp_cbc` runs its CBC
  at `EN` and lists both under `PERFORMING SITE:`.
- Flags: `H`, `L`, and for critical values `HH`, `LL` (the fixture's
  `POTASSIUM 6.8 HH`). Other labs and EHRs print `CH`/`CL`, `(H)`, `*H`,
  `Critical High`, `Panic Low`, `Alert`; the parser maps all of them to `H`,
  `L`, or `A` when no direction is given.
- Comments are interleaved under their row in Courier, unindented in text:
  `Fasting reference interval`, the LDL Martin-Hopkins paragraph, the
  non-HDL paragraph. Several start with or contain `<70 mg/dL`, `<100 mg/dL`,
  which look like ranges.
- `BUN/CREATININE RATIO SEE NOTE: 6-22 (calc) Z4M` — a result that is text.
- CBC: counts in `Thousand/uL`, `Million/uL`, differential absolutes in
  `cells/uL` (`3477`), differential percentages as `NEUTROPHILS 57 % Z4M` with
  no range. The same analyte appears as both `ABSOLUTE NEUTROPHILS` and
  `NEUTROPHILS`; they are different measurements.
- Panels split across pages; the column header repeats, the panel title does not.

Panel layout (`quest_thyroid_vitd_a1c`):

```
Vitamins and metabolic Lab: Z4M
Test Name Result Reference Range/Comments
VITAMIN D,25-OH,TOTAL,IA 24 L 30-100 ng/mL
See Note 1
VITAMIN B12 >2000 H 200-1100 pg/mL
HS CRP <0.2 mg/L
```

- `See Note N` lines follow flagged rows; the notes come after all results as
  `Note 1 Vitamin D status …` followed by tier tables (`Deficiency: <20 ng/mL`,
  `<5.7% Consistent with …`, `1.0-3.0 Average relative …`). Every one of those
  lines looks like a result to a loose regex.
- `% of total Hgb` is a multi-word unit.

### Labcorp

Three generations are in circulation; all say `Laboratory Corporation of
America` in the footer and `Specimen ID`/`Specimen Number` in the header.

**Version 2.00** (2025+, `labcorp_lipid_cmp_cbc`, `labcorp_ondemand_consumer`).
Identify by `Patient Report` on line 1, `Enterprise Report Version 2.00`,
`Current Result and Flag`.

```
Test Current Result and Flag Previous Result and Date Units Reference Interval
Cholesterol, Total 01 231 High 219 02/10/2025 mg/dL 100-199
HDL Cholesterol 01 44 41 02/10/2025 mg/dL >39
BUN/Creatinine Ratio 01 16 15 02/10/2025 9-20
Neutrophils 02 58 % Not Estab.
```

- **`01`/`02` after the name is a superscript performing-lab code** (5.2 pt,
  raised), not the value. Its baseline sits a point or two off the row's,
  close enough that `extract_text` folds it into the row with a space.
  Not every row has one.
- **The previous result and its date follow the current result.** In
  `231 High 219 02/10/2025`, the current value is `231`; `219` is from
  February. A parser that takes the last number before the unit gets the
  old value. Rows without a previous result have one number fewer.
- Flags are words (`High`, `Low`; Labcorp also uses `Abnormal`, `Alert`,
  `Critical`, `Critical Low`) between the current and previous result.
  `labcorp_lipid_cmp_cbc` prints `Calcium 01 6.4 Critical Low 9.4 …`.
- Units: `x10E3/uL`, `x10E6/uL`, `IU/L`, `mL/min/1.73` (truncated, no `m2`),
  `ratio`. Ratios may have no unit at all, so the range follows the value(s)
  directly.
- Range forms: `100-199`, `>39`, `0-99`, `Not Estab.`.
- Date: the header line `Date Collected: 08/12/2025 Date Received: …`; also
  repeated above each panel as `Date Collected: 08/12/2025`.
- Footer on page 1 carries `Disclaimer` and `Icon Legend` text; every page
  ends with `Performing Labs` (`01: XA - Labcorp …`), `Date Created and Stored
  08/13/25 0612 ET Final Report Page 1 of 2`.
- OnDemand: the `T. Chol/HDL Ratio` row is followed by a risk table
  (`1/2 Avg.Risk 3.4 3.3`, `2X Avg.Risk 9.6 7.1`); qualitative results print
  as text (`HIV Screen 4th Generation wRfx 01 Non Reactive Non Reactive`, result
  then reference). The A1c row carries `Prediabetes: 5.7 - 6.4`, which today's
  parser reads as a biomarker named Prediabetes.

**Version 1.00** (`labcorp_thyroid_vitd_a1c`). Identify by
`Enterprise Report Version: 1 . 0 0` (spaced digits) and the header
`TESTS RESULT FLAG UNITS REFERENCE INTERVAL LAB`.

```
Hemoglobin A1c 5.9 High % 4.8 - 5.6 01
C-Reactive Protein, Cardiac <0.30 mg/L 0.00 - 3.00 01
Folate (Folic Acid), Serum >20.0 ng/mL >3.0 01
```

- The lab code is the **last** token, not after the name.
- Ranges have spaces around the hyphen (`4.8 - 5.6`).
- Comment blocks follow rows: `Please Note:` / `Prediabetes: 5.7 - 6.4`, the
  vitamin D deficiency paragraph (contains `20 ng/mL`), and the cardiac CRP
  risk table `Low <1.00 / Average 1.00 - 3.00 / High >3.00`. `High >3.00`
  looks like a flagged row.
- Real v1 reports have a barcode in a symbol font that pdfplumber emits as a
  long run of `(cid:1)(cid:4)…`, and some print `Patient Report(cid:1)(cid:1)`.
  The fixture does not reproduce it (it needs the font); expect and strip it.
- Real v1 sample reports also print age-banded reference tables under a row
  when age or sex is missing (`>16 years 1 month 12 - 645 12 - 645`).
- Page 2+ header: `Patient: … Specimen ID: …` and `DOB: … Date collected: …`.

**DOC1 legacy** (`labcorp_legacy_doc1`). Identify by `DOC1 Ver:` and the label
row `Specimen Number Patient ID Control Number Account Number …`.

- Labels sit on one line and values on the next:
  `Date and Time Collected Date Entered Date and Time Reported …` then
  `06/10/25 08:30 06/10/25 06/11/25 06:02ET EXAMPLE, P`.
- **Hyphens in ranges, phone numbers and the specimen number are U+2212
  MINUS SIGN** (`65−99`, `456−789−0123−0`). `[\d.]+\s*-\s*[\d.]+` does not
  match them.
- Rows: `BUN 21 High mg/dL 6−20 01`.

### Function Health (approximated)

Identify by `Function` heading, `Results processed by Quest Diagnostics`,
`Above Range` / `Below Range` / `In Range`.

```
Out of Range 8
Heart
Biomarker Result Unit Range Status
Apolipoprotein B (ApoB) 104 mg/dL <90 Above Range
Omega-3 Total 3.9 % by wt ≥ 5.5 Below Range
```

- Grouping headings (`Out of Range 8`, `In Range 27`, `Other 3`) end in a
  count that is not a result. Category headings (`Heart`, `Kidney`) have none.
- The status word is the flag; there is no H/L.
- `≥ 40`, `≤ 18.4` (Unicode), `µmol/L`, `µIU/mL`, `Thousand/µL` (micro sign).
- Multi-word units (`% by wt`). Results like `<1` and `<1.0`.
- "Other" rows have text results and no range (`ABO Group A`, `Rh Type Positive`).
- The column header is not repeated after a page break.
- Date: `Collected Aug 12, 2025`.

### Epic MyChart printout (approximated)

Identify by `Test Details - MyChart` in the browser header and a
`…/MyChart/…` URL footer.

```
Glucose
Normal range: 70 - 99 mg/dL
Value 104 mg/dL High
70 99
```

- One block per component: name line, `Normal range:` line (range then unit),
  `Value` line (value, unit, optional flag: `High`, `Low`, `(H)`, `Critical`;
  the fixture has `(H)` on Glucose and `Critical` on Potassium), then a line of loose
  numbers that are the range bar's end labels (`70 99`), not results.
- `>60` as a value with `>=60` as a range (eGFR).
- Noise: browser header `8/14/25, 9:02 AM Test Details - MyChart`, URL footer
  with `1/3`, a provider comment paragraph containing a number
  (`Glucose was 104`), and a `Lab Information` block (`Specimen Collected:
  08/12/25 8:14 AM`, `Performing lab: …`). Use `Collected on Aug 12, 2025` or
  `Specimen Collected:` for the date and `Performing lab:` for the lab name.

### Unknown two-column layout

Two tables share baselines, so each text line holds a row from each:
`103 ^ Glucose (fasting) mg/dL 70-99 0.9 PSA, total ng/mL 0-4.0`. Result comes
before name. It should fail the rules and reach the vision fallback; a rule
that "succeeds" on it is worse than one that fails. Splitting by x position
(`extract_words`) would recover it.

### Mixed SI and conventional units

`Glucose, fasting 5.3 mmol/L 3.9 - 5.5` and `Glucose, fasting 95 mg/dL 70 - 99`
are both results; so are the two vitamin D rows and `Hemoglobin A1c` (%) with
`Hemoglobin A1c (IFCC)` (mmol/mol). Keep both rows; deduplicating by name
loses one. Flags print as `* HIGH` / `* LOW` in their own column, and as `*H`
and the critical `LL` on Potassium and Sodium. Units include
`µmol/L`, `µg/L`, `10^3/µL`, `x10^9/L`, `g/L`.

## Parse coverage (`unparsed_rows`)

Every layout parser returns `unparsed_rows`: the lines inside its results
section that look like a result (a test-like name, then a numeric token, then
at most a row's worth of unit, range, flag and code) that it could not read,
and `unparsed_samples`, up to three of those lines as shapes (letters and
digits replaced; never a name or a value). The upload treats more than
`max(2, 10% of parsed rows)` as a wrong parse and sends the report to the AI
reader. Not counted: header and footer fields (`Label: value`), comment and
note sentences, Quest's `See Note N` and note tier tables, Labcorp's
`Prediabetes:` block, cardiac CRP risk table (`Low <1.00`, `High >3.00`) and
`Avg.Risk` table, Function's grouping headings (`Out of Range 8`), and text
results (`01 Non Reactive`).

Every fixture parses with `unparsed_rows` 0. With QA's two-site Quest report
read by the old letter-digit site-code rule, it was 20 (the whole CBC).

## What the parser did before HUD-28

Run on Oct 10, 2026: every fixture is detected as Alderley (the fallback) and
labeled `Alderley Lighthouse Labs`. Quest and Labcorp yield 0–5 rows, most of
them header or comment text (`Requisition 91827`, `Prediabetes 5.7`,
`Deficiency 20`); MyChart yields 15 rows all named `Normal range`. Dates come
back day-first (`2025-12-08` for Aug 12) or not at all.

## Gaps

- **Quest's standard In Range / Out Of Range table** could not be checked
  against a downloadable sample. The only Quest-published sample found is the
  DRPwS panel report (used for the header, footer and the second fixture). The
  public Walk-In Lab sample reports that show the standard table sit behind a
  bot challenge. The columns, `H`/`L` placement and `Z4M`-style lab codes
  follow widely seen Quest reports but are unverified.
- **Function Health** and **Labcorp OnDemand** publish no sample PDF.
- **MyChart** printouts differ by health system and MyChart version; this is
  the 2023+ block layout.
- Labcorp's barcode `(cid:N)` runs are described above, not reproduced.
- Walk-In Lab's published sample reports are Quest's own report (titled
  `Report Status: Final Patient Information Specimen Information`), so
  resellers are covered by the Quest and Labcorp layouts. Ulta Lab Tests was
  not checked.
