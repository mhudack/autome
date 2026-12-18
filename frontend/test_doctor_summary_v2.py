#!/usr/bin/env python3
"""Doctor Summary v2 frontend & nav checks.

Verifies:
  * Layout.tsx includes Doctor Summary in Body nav (`bodyItems`) with a matching
    icon in NavIcons.tsx.
  * DoctorSummary.tsx renders the new v2 sections, print:hidden section filter
    toggles, and Copy text button.
  * lib/doctorSummary.ts formatDoctorSummaryMarkdown and isEmpty behave
    correctly (compiled via esbuild and executed in Node).

    .venv/bin/python frontend/test_doctor_summary_v2.py
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SRC = HERE / "src"
ESBUILD = HERE / "node_modules" / ".bin" / "esbuild"
failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def test_nav_and_page_wiring() -> None:
    layout = (SRC / "components" / "layout" / "Layout.tsx").read_text(encoding="utf-8")
    body_start = layout.index("const bodyItems: NavItem[] = [")
    body_end = layout.index("\n]", body_start)
    body_block = layout[body_start:body_end]
    check(
        "Doctor Summary is in Body nav (bodyItems)",
        "'/summary/doctor'" in body_block and "'Doctor Summary'" in body_block and "'doctor-summary'" in body_block,
        body_block,
    )

    icons = (SRC / "components" / "layout" / "NavIcons.tsx").read_text(encoding="utf-8")
    check(
        "NavIcons defines doctor-summary icon",
        "| 'doctor-summary'" in icons and "case 'doctor-summary':" in icons,
    )

    page = (SRC / "pages" / "DoctorSummary.tsx").read_text(encoding="utf-8")
    check(
        "DoctorSummary renders v2 sections, print:hidden section toggles, and copy control",
        "BaselineLabs" in page
        and "BloodPressure" in page
        and "Imaging" in page
        and "Genetics" in page
        and "formatDoctorSummaryMarkdown" in page
        and "COPY.copyMarkdown" in page
        and "COPY.includeLabel" in page
        and 'aria-pressed={active}' in page
        and 'print:hidden" role="group"' in page
        and "prior.flag" in page
        and "COPY.geneticsFootnote" in page,
    )


def test_markdown_and_is_empty() -> None:
    if not ESBUILD.exists():
        raise AssertionError("needs frontend/node_modules (npm ci)")
    with tempfile.TemporaryDirectory() as tmp:
        entry = pathlib.Path(tmp) / "driver.ts"
        out_js = pathlib.Path(tmp) / "driver.js"
        entry.write_text(
            f"""
import {{ formatDoctorSummaryMarkdown, isEmpty, type DoctorSummary, type SummarySectionId }} from {json.dumps(str(SRC / 'lib' / 'doctorSummary.ts'))}

const baseEmpty: DoctorSummary = {{
  generated_on: '2026-10-11',
  person: {{ date_of_birth: null }},
  labs: {{ latest_report: null, flagged: [], flagged_total: 0, baseline: [] }},
  blood_pressure: {{ start: '2026-09-12', end: '2026-10-11', days: 30, sessions: 0, readings: 0, avg_systolic: null, avg_diastolic: null, avg_heart_rate: null, latest: null, recent: [], source: 'Withings' }},
  imaging: [],
  medications: {{ notes: [], questionnaire: null }},
  allergies: [],
  supplements: [],
  pgx: {{ genes: [], not_called: [], generated_at: null, guidance_unlisted: 0 }},
  genetics: [],
  activity: {{ start: '2026-09-11', end: '2026-10-10', days: 30, sleep_seconds: null, resting_heart_rate: null, hrv: null, steps: null }},
  glp1: null,
  questions: [],
  errors: {{}},
}}

const full: DoctorSummary = {{
  ...baseEmpty,
  person: {{ date_of_birth: '1982-03-01' }},
  labs: {{
    latest_report: {{ date: '2026-08-14', lab_name: 'Lab A', markers: 10, flagged: 1 }},
    flagged: [{{ name: 'Ferritin', unit: 'ug/L', category: 'Iron', measurements: 1, values: [{{ date: '2026-08-14', value: 22, comparator: null, flag: 'L', critical: false, range_low: 30, range_high: 400, unit: 'ug/L' }}] }}],
    flagged_total: 1,
    baseline: [{{ name: 'Apolipoprotein B', unit: 'mg/dL', category: 'Lipids', measurements: 2, values: [{{ date: '2026-08-14', value: 72, comparator: null, flag: null, critical: false, range_low: null, range_high: 90, unit: 'mg/dL' }}] }}],
  }},
  blood_pressure: {{
    start: '2026-09-12', end: '2026-10-11', days: 30, sessions: 2, readings: 4,
    avg_systolic: 122, avg_diastolic: 76, avg_heart_rate: 58,
    latest: {{ date: '2026-10-08', systolic: 119, diastolic: 75, heart_rate: 57, n_readings: 3 }},
    recent: [], source: 'Withings',
  }},
  imaging: [
    {{ study_type: 'CT', study_date: '2026-06-12', body_part: 'Coronary', facility_name: 'Heart Clinic', description: 'CAC', impression: 'Agatston score 0.' }},
    {{ study_type: 'MRI', study_date: null, body_part: 'Knee', facility_name: null, description: null, impression: 'Intact ACL.' }},
  ],
  pgx: {{
    genes: [
      {{
        gene: 'RYR1', diplotype: 'c.1840C>T/Reference', phenotype: 'Malignant Hyperthermia Susceptibility',
        status: 'called', evidence_tier: 'T2', confirmation: 'array_unconfirmed',
        confirmation_label: 'Array genotype · not clinically confirmed',
        normal_phenotype: false,
        guidance: [{{ drug: 'desflurane', source: 'CPIC', level: 'Strong', confirmation_label: 'Array genotype · not clinically confirmed' }}],
      }},
      {{
        gene: 'VKORC1', diplotype: 'rs9923231 reference (C)/rs9923231 variant (T)', phenotype: null,
        status: 'called', evidence_tier: 'T2', genotype_label: null, normal_phenotype: false, guidance: [],
      }},
    ],
    not_callable: ['CYP2D6'],
    not_determined: [{{ gene: 'UGT1A1', detected: 'rs4148323' }}],
    not_called: ['CYP2D6', 'UGT1A1'],
    generated_at: '2026-09-26',
    provenance: 'PharmCAT · Genotyping array',
    tier_key: 'T1: assayed',
    guidance_unlisted: 0,
  }},
  genetics: [{{ entry_key: 'ldl_prs', label: 'LDL cholesterol', prior: '94th percentile', note: 'Calculated without the APOE region', observed: 'LDL-C: 2.4 mmol/L', status: 'discordant-high' }}],
}}

const withError: DoctorSummary = {{
  ...baseEmpty,
  errors: {{ blood_pressure: 'unavailable' }},
}}

const mdAll = formatDoctorSummaryMarkdown(full, 'Jane Doe', new Set<SummarySectionId>())
const mdHidden = formatDoctorSummaryMarkdown(full, 'Jane Doe', new Set<SummarySectionId>(['imaging', 'genetics']))
const mdError = formatDoctorSummaryMarkdown(withError, 'Jane Doe', new Set<SummarySectionId>())

console.log(JSON.stringify({{
  emptyIsEmpty: isEmpty(baseEmpty),
  errorNotEmpty: isEmpty(withError),
  bpNotEmpty: isEmpty({{ ...baseEmpty, blood_pressure: full.blood_pressure }}),
  imagingNotEmpty: isEmpty({{ ...baseEmpty, imaging: full.imaging }}),
  geneticsNotEmpty: isEmpty({{ ...baseEmpty, genetics: full.genetics }}),
  mdAll,
  mdHidden,
  mdError,
}}))
""",
            encoding="utf-8",
        )
        b = subprocess.run(
            [str(ESBUILD), str(entry), "--bundle", "--platform=node", "--format=cjs", f"--outfile={out_js}"],
            capture_output=True, text=True,
        )
        if b.returncode != 0:
            raise AssertionError(f"esbuild failed: {b.stderr[-400:]}")
        r = subprocess.run(["node", str(out_js)], capture_output=True, text=True)
        if r.returncode != 0:
            raise AssertionError(f"node failed: {r.stderr[-400:]}")
        data = json.loads(r.stdout)

    check("empty summary reports isEmpty=true", data["emptyIsEmpty"] is True)
    check("summary with errors is not empty", data["errorNotEmpty"] is False)
    check("BP-only summary is not empty", data["bpNotEmpty"] is False)
    check("imaging-only summary is not empty", data["imagingNotEmpty"] is False)
    check("genetics-only summary is not empty", data["geneticsNotEmpty"] is False)
    md_all = data["mdAll"]
    check(
        "Markdown includes all v2 sections, PGx safety caveats, xAPOE note, and no empty parens",
        "## Key baseline labs" in md_all
        and "Apolipoprotein B" in md_all
        and "## Blood pressure" in md_all
        and "122/76 mmHg" in md_all
        and "## Imaging" in md_all
        and "Agatston score 0." in md_all
        and "()" not in md_all
        and "Array genotype · not clinically confirmed" in md_all
        and "Evidence: Unconfirmed" in md_all
        and "Not callable from this input: CYP2D6" in md_all
        and "Not determined: UGT1A1" in md_all
        and "rs9923231 reference (C)" not in md_all
        and "## Genetic–lab comparison" in md_all
        and "Calculated without the APOE region" in md_all
        and "In-range measurement" in md_all,
        md_all,
    )
    md_hidden = data["mdHidden"]
    check(
        "Markdown omits hidden sections",
        "## Imaging" not in md_hidden
        and "Agatston" not in md_hidden
        and "## Genetic–lab comparison" not in md_hidden
        and "## Blood pressure" in md_hidden,
        md_hidden,
    )
    check(
        "Markdown surfaces failed sections as unavailable",
        "## Blood pressure" in data["mdError"] and "Couldn't be read." in data["mdError"],
        data["mdError"],
    )


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
