"""Generate the US blood-test import corpus (HUD-65).

Every PDF in this directory is written by this script, and so is every
`<name>.expected.json` beside it. Both come from the same row data below, so a
fixture and its ground truth cannot drift apart.

All patients, specimen numbers, physicians, addresses and values are
synthetic. The layouts copy the structure of real lab reports (column order,
header and footer text, flag and range conventions); see README.md for which
real report each one was studied from.

Generating needs reportlab, which the project venv does not have and does not
need: the committed PDFs are what the tests read, with pdfplumber only.

    python3 -m venv /tmp/rl && /tmp/rl/bin/pip install reportlab
    /tmp/rl/bin/python pipeline/fixtures/blood/make_fixtures.py

Output is byte-for-byte reproducible (reportlab's invariant mode fixes the
creation date and document id).
"""

import json
import os
import re
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

import reportlab

OUT = Path(__file__).resolve().parent
PAGE_W, PAGE_H = letter

# Bitstream Vera ships inside reportlab under a permissive license. It is used
# where a layout needs glyphs the base-14 fonts lack (U+2212 minus, >= sign).
_FONT_DIR = os.path.join(os.path.dirname(reportlab.__file__), "fonts")
pdfmetrics.registerFont(TTFont("Vera", os.path.join(_FONT_DIR, "Vera.ttf")))
pdfmetrics.registerFont(TTFont("VeraBd", os.path.join(_FONT_DIR, "VeraBd.ttf")))


# --------------------------------------------------------------------------
# Ground truth
# --------------------------------------------------------------------------

def num(value_text):
    """The numeric part of a printed result, the way parse_blood_test_pdf
    reads it: "<0.5" -> 0.5, ">2000" -> 2000.0, "NEGATIVE" -> None."""
    m = re.match(r"^\s*(?:[<>]=?|≤|≥)?\s*(\d[\d,]*\.?\d*)\s*$", value_text)
    if not m:
        return None
    return float(m.group(1).replace(",", ""))


class R:
    """One printed result row.

    name        the analyte exactly as printed
    vt          the result exactly as printed ("212", "<0.5", "NEGATIVE")
    unit        the unit as printed, or None
    rt          the reference range as printed, without the unit, or None
    lo, hi      the numeric bounds a human would read off rt
    flag        "H", "L", "A" (abnormal, no direction) or None
    note        comment lines printed under the row (not results)
    prev        previous result text, printed in a previous-result column
    pf          the flag as printed, when it isn't the layout's usual word
                for `flag` ("HH", "Critical Low", "(H)", "LL")
    site        the performing-site code printed at the end of a Quest row
    """

    def __init__(self, name, vt, unit=None, rt=None, lo=None, hi=None,
                 flag=None, note=None, prev=None, code=None, **extra):
        self.name, self.vt, self.unit, self.rt = name, vt, unit, rt
        self.lo, self.hi, self.flag = lo, hi, flag
        self.note = note or []
        self.prev, self.code = prev, code
        self.pf = extra.pop("pf", None)
        self.extra = extra

    def printed_flag(self, words):
        """The flag as this layout prints it: `pf` when given, else the
        layout's word for H/L/A."""
        if not self.flag:
            return None
        return self.pf or words[self.flag]

    def expected(self):
        return {
            "name": self.name,
            "value": num(self.vt),
            "value_text": self.vt,
            "unit": self.unit,
            "range_low": self.lo,
            "range_high": self.hi,
            "range_text": self.rt,
            "flag": self.flag,
        }


def write_expected(name, lab_name, test_date, lab_no, rows, notes=None):
    doc = {
        "fixture": f"{name}.pdf",
        "lab_name": lab_name,
        "test_date": test_date,
        "lab_no": lab_no,
        "biomarkers": [r.expected() for r in rows],
    }
    if notes:
        doc["notes"] = notes
    (OUT / f"{name}.expected.json").write_text(json.dumps(doc, indent=2) + "\n")


# --------------------------------------------------------------------------
# Page writer. Coordinates are measured from the top of the page.
# --------------------------------------------------------------------------

class Doc:
    def __init__(self, name, header, footer, top=150, bottom=700, title=""):
        self.path = OUT / f"{name}.pdf"
        self.header, self.footer = header, footer
        self.top, self.bottom = top, bottom
        self.title = title

    def run(self, body):
        # Two passes: the first counts pages so footers can say "Page 1 of 3".
        self.total = 0
        for final in (False, True):
            self.c = canvas.Canvas(str(self.path), pagesize=letter, invariant=1,
                                   pageCompression=1)
            self.c.setTitle(self.title)
            self.c.setAuthor("")
            self.c.setCreator("FullDNA fixture generator")
            self.page = 1
            self.y = self.header(self, self.page)
            body(self)
            self.footer(self, self.page)
            self.c.showPage()
            if final:
                self.c.save()
            self.total = self.page

    # drawing ---------------------------------------------------------------
    def t(self, x, y, s, font="Helvetica", size=9):
        self.c.setFont(font, size)
        self.c.drawString(x, PAGE_H - y, s)

    def tr(self, x, y, s, font="Helvetica", size=9):
        self.c.setFont(font, size)
        self.c.drawRightString(x, PAGE_H - y, s)

    def line(self, x0, y, x1, width=0.5):
        self.c.setLineWidth(width)
        self.c.line(x0, PAGE_H - y, x1, PAGE_H - y)

    def box(self, x, y, w, h, fill=None):
        if fill is not None:
            self.c.setFillGray(fill)
        self.c.rect(x, PAGE_H - y - h, w, h, stroke=fill is None, fill=fill is not None)
        self.c.setFillGray(0)

    def width(self, s, font="Helvetica", size=9):
        return pdfmetrics.stringWidth(s, font, size)

    # flow ------------------------------------------------------------------
    def need(self, h, on_new_page=None):
        if self.y + h > self.bottom:
            self.footer(self, self.page)
            self.c.showPage()
            self.page += 1
            self.y = self.header(self, self.page)
            if on_new_page:
                on_new_page(self)


# ==========================================================================
# 1. Quest Diagnostics, standard patient report: In Range / Out Of Range
# ==========================================================================

Q_PATIENT = dict(name="DOE, ALEX", dob="03/14/1981", age="44", sex="M",
                 specimen="ZX123456Q", requisition="0091827",
                 lab_ref="ZX123456Q", client="99990001",
                 physician="EXAMPLE, PAT MD", practice="EXAMPLE PRIMARY CARE",
                 collected="08/12/2025 / 08:41 EDT",
                 received="08/12/2025 / 14:02 EDT",
                 reported="08/13/2025 / 06:18 EDT")


def quest_header(p):
    def header(d, page):
        d.t(498, 30, "Report Status: Final", "Times-Bold", 11)
        d.tr(590, 46, p["name"], "Times-Bold", 11)
        d.line(18, 60, 594)
        d.t(21, 72, "Patient Information", "Times-Bold", 9.5)
        d.t(228, 72, "Specimen Information", "Times-Bold", 9.5)
        d.t(426, 72, "Client Information", "Times-Bold", 9.5)
        # Three columns sharing baselines: pdfplumber reads each baseline as
        # one line, so a patient field and a specimen field share a line.
        d.t(21, 88, p["name"], "Times-Bold", 11)
        d.t(228, 86, f"Specimen: {p['specimen']}", "Times-Roman", 10)
        d.t(426, 86, f"Client #: {p['client']}", "Times-Roman", 10)
        d.t(228, 98, f"Requisition: {p['requisition']}", "Times-Roman", 10)
        d.t(426, 98, p["physician"], "Times-Roman", 10)
        d.t(21, 110, f"DOB: {p['dob']}    AGE: {p['age']}", "Times-Bold", 10)
        d.t(228, 110, f"Lab Ref #: {p['lab_ref']}", "Times-Roman", 10)
        d.t(426, 110, p["practice"], "Times-Roman", 10)
        d.t(21, 122, f"Gender: {p['sex']}    Fasting: Y", "Times-Roman", 10)
        d.t(228, 122, f"Collected: {p['collected']}", "Times-Roman", 10)
        d.t(426, 122, "100 SAMPLE ROAD", "Times-Roman", 10)
        d.t(21, 134, "Patient ID: 000123456", "Times-Roman", 10)
        d.t(228, 134, f"Received: {p['received']}", "Times-Roman", 10)
        d.t(426, 134, "ANYTOWN, NJ 07000-0000", "Times-Roman", 10)
        d.t(21, 146, "Phone: 555-555-0100", "Times-Roman", 10)
        d.t(228, 146, f"Reported: {p['reported']}", "Times-Roman", 10)
        d.line(18, 156, 594)
        return 172
    return header


def quest_footer(p):
    def footer(d, page):
        d.t(36, 752, f"CLIENT SERVICES: 866.697.8378        SPECIMEN: {p['specimen']}"
                     f"        PAGE {page} OF {d.total or '?'}", "Times-Roman", 8)
        d.t(36, 764, "Quest, Quest Diagnostics, the associated logo and all associated "
                     "Quest Diagnostics marks are the trademarks of Quest Diagnostics.",
            "Times-Roman", 7)
    return footer


def quest_standard():
    name = "quest_lipid_cmp_cbc"
    p = Q_PATIENT
    LDL_NOTE = [
        "Reference range: <100",
        "Desirable range <100 mg/dL for primary prevention;",
        "<70 mg/dL for patients with CHD or diabetic patients",
        "with > or = 2 CHD risk factors.",
        "LDL-C is now calculated using the Martin-Hopkins",
        "calculation, a validated method that is more accurate",
        "than the Friedewald equation for estimating LDL-C.",
    ]
    NONHDL_NOTE = [
        "For patients with diabetes plus 1 major ASCVD risk",
        "factor, treating to a non-HDL-C goal of <100 mg/dL",
        "(LDL-C of <70 mg/dL) is considered a therapeutic",
        "option.",
    ]
    panels = [
        ("LIPID PANEL, STANDARD", [
            R("CHOLESTEROL, TOTAL", "212", "mg/dL", "<200", None, 200, "H"),
            R("HDL CHOLESTEROL", "38", "mg/dL", "> OR = 40", 40, None, "L"),
            R("TRIGLYCERIDES", "148", "mg/dL", "<150", None, 150),
            R("LDL-CHOLESTEROL", "145", "mg/dL", "<100", None, 100, "H",
              note=LDL_NOTE, quest_range="mg/dL (calc)"),
            R("CHOL/HDLC RATIO", "5.6", None, "<5.0", None, 5.0, "H",
              quest_range="<5.0 (calc)"),
            R("NON HDL CHOLESTEROL", "174", "mg/dL", "<130", None, 130, "H",
              note=NONHDL_NOTE, quest_range="<130 mg/dL (calc)"),
        ]),
        ("COMPREHENSIVE METABOLIC PANEL", [
            R("GLUCOSE", "92", "mg/dL", "65-99", 65, 99,
              note=["Fasting reference interval"]),
            R("UREA NITROGEN (BUN)", "16", "mg/dL", "7-25", 7, 25),
            R("CREATININE", "1.02", "mg/dL", "0.70-1.30", 0.70, 1.30),
            R("EGFR", "92", "mL/min/1.73m2", "> OR = 60", 60, None),
            R("BUN/CREATININE RATIO", "SEE NOTE:", None, "6-22", 6, 22,
              note=["Not Reported: BUN and Creatinine are within",
                    "reference range."],
              quest_range="6-22 (calc)"),
            R("SODIUM", "139", "mmol/L", "135-146", 135, 146),
            R("POTASSIUM", "6.8", "mmol/L", "3.5-5.3", 3.5, 5.3, "H", pf="HH"),
            R("CHLORIDE", "104", "mmol/L", "98-110", 98, 110),
            R("CARBON DIOXIDE", "26", "mmol/L", "20-32", 20, 32),
            R("CALCIUM", "9.5", "mg/dL", "8.6-10.3", 8.6, 10.3),
            R("PROTEIN, TOTAL", "7.0", "g/dL", "6.1-8.1", 6.1, 8.1),
            R("ALBUMIN", "4.5", "g/dL", "3.6-5.1", 3.6, 5.1),
            R("GLOBULIN", "2.5", "g/dL", "1.9-3.7", 1.9, 3.7,
              quest_range="1.9-3.7 g/dL (calc)"),
            R("ALBUMIN/GLOBULIN RATIO", "1.8", None, "1.0-2.5", 1.0, 2.5,
              quest_range="1.0-2.5 (calc)"),
            R("BILIRUBIN, TOTAL", "0.7", "mg/dL", "0.2-1.2", 0.2, 1.2),
            R("ALKALINE PHOSPHATASE", "58", "U/L", "36-130", 36, 130),
            R("AST", "24", "U/L", "10-40", 10, 40),
            R("ALT", "51", "U/L", "9-46", 9, 46, "H"),
        ]),
        # The CBC ran at a second site whose code is letters only ("EN").
        ("CBC (INCLUDES DIFF/PLT)", [
            R("WHITE BLOOD CELL COUNT", "6.1", "Thousand/uL", "3.8-10.8", 3.8, 10.8),
            R("RED BLOOD CELL COUNT", "4.92", "Million/uL", "4.20-5.80", 4.20, 5.80),
            R("HEMOGLOBIN", "15.1", "g/dL", "13.2-17.1", 13.2, 17.1),
            R("HEMATOCRIT", "45.0", "%", "38.5-50.0", 38.5, 50.0),
            R("MCV", "91.5", "fL", "80.0-100.0", 80.0, 100.0),
            R("MCH", "30.7", "pg", "27.0-33.0", 27.0, 33.0),
            R("MCHC", "33.6", "g/dL", "32.0-36.0", 32.0, 36.0),
            R("RDW", "12.9", "%", "11.0-15.0", 11.0, 15.0),
            R("PLATELET COUNT", "228", "Thousand/uL", "140-400", 140, 400),
            R("MPV", "10.4", "fL", "7.5-12.5", 7.5, 12.5),
            R("ABSOLUTE NEUTROPHILS", "3477", "cells/uL", "1500-7800", 1500, 7800),
            R("ABSOLUTE LYMPHOCYTES", "1879", "cells/uL", "850-3900", 850, 3900),
            R("ABSOLUTE MONOCYTES", "506", "cells/uL", "200-950", 200, 950),
            R("ABSOLUTE EOSINOPHILS", "183", "cells/uL", "15-500", 15, 500),
            R("ABSOLUTE BASOPHILS", "55", "cells/uL", "0-200", 0, 200),
            R("NEUTROPHILS", "57", "%"),
            R("LYMPHOCYTES", "30.8", "%"),
            R("MONOCYTES", "8.3", "%"),
            R("EOSINOPHILS", "3.0", "%"),
            R("BASOPHILS", "0.9", "%"),
        ]),
    ]

    def colhead(d):
        d.t(36, d.y, "Test Name", "Helvetica-Bold", 9)
        d.t(250, d.y, "In Range", "Helvetica-Bold", 9)
        d.t(318, d.y, "Out Of Range", "Helvetica-Bold", 9)
        d.t(400, d.y, "Reference Range", "Helvetica-Bold", 9)
        d.t(552, d.y, "Lab", "Helvetica-Bold", 9)
        d.line(36, d.y + 4, 576)
        d.y += 16

    site_of = {title: "Z4M" for title, _ in panels}
    site_of["CBC (INCLUDES DIFF/PLT)"] = "EN"

    def body(d):
        d.t(21, d.y, "COMMENTS: FASTING:YES", "Times-Roman", 9)
        d.y += 18
        colhead(d)
        for title, rows in panels:
            d.need(30, colhead)
            d.t(36, d.y, title, "Helvetica-Bold", 9)
            d.y += 13
            for r in rows:
                d.need(13 + 10 * len(r.note), colhead)
                bold = r.flag is not None
                f = "Helvetica-Bold" if bold else "Helvetica"
                d.t(46, d.y, r.name, f, 9)
                pf = r.printed_flag({"H": "H", "L": "L", "A": "A"})
                shown = r.vt + (f" {pf}" if pf else "")
                d.t(318 if bold else 250, d.y, shown, f, 9)
                rng = r.extra.get("quest_range") or " ".join(
                    x for x in (r.rt, r.unit) if x)
                d.t(400, d.y, rng, "Helvetica", 9)
                d.t(552, d.y, site_of[title], "Helvetica", 9)
                d.y += 12
                for n in r.note:
                    d.t(66, d.y, n, "Courier", 8.5)
                    d.y += 10
                if r.note:
                    d.y += 2
        d.need(60)
        d.y += 14
        d.t(21, d.y, "PERFORMING SITE:", "Times-Bold", 9)
        d.y += 12
        d.t(21, d.y, "Z4M  QUEST DIAGNOSTICS SAMPLE LABORATORY, 1 EXAMPLE PLAZA, ANYTOWN, NJ "
                     "07000-0000  Laboratory Director: EXAMPLE DIRECTOR, MD, CLIA: 00D0000000",
            "Times-Roman", 7.5)
        d.y += 10
        d.t(21, d.y, "EN   QUEST DIAGNOSTICS SAMPLE EAST, 2 EXAMPLE WAY, ANYTOWN, NJ "
                     "07000-0000  Laboratory Director: EXAMPLE DIRECTOR, MD, CLIA: 00D0000001",
            "Times-Roman", 7.5)

    Doc(name, quest_header(p), quest_footer(p), title="Quest Diagnostics report").run(body)
    rows = [r for _, rs in panels for r in rs]
    write_expected(name, "Quest Diagnostics", "2025-08-12", p["specimen"], rows,
                   notes="POTASSIUM prints the critical flag HH, which is H. The CBC ran "
                         "at a second performing site with a letters-only code (EN).")


# ==========================================================================
# 2. Quest Diagnostics, panel report: Test Name / Result / Reference Range
#    with "See Note N" and notes collected at the end
# ==========================================================================

def quest_notes_layout():
    name = "quest_thyroid_vitd_a1c"
    p = dict(Q_PATIENT, name="ROE, SAM", dob="07/02/1975", age="50", sex="F",
             specimen="ZX765432Q", requisition="0093310", lab_ref="ZX765432Q",
             collected="02/03/2026 / 09:12 EST", received="02/03/2026 / 15:40 EST",
             reported="02/05/2026 / 04:55 EST")
    sections = [
        ("Thyroid", [
            R("TSH", "2.14", "mIU/L", "0.40-4.50", 0.40, 4.50),
            R("T4, FREE", "1.3", "ng/dL", "0.8-1.8", 0.8, 1.8),
            R("T3, FREE", "3.1", "pg/mL", "2.3-4.2", 2.3, 4.2),
        ]),
        ("Vitamins and metabolic", [
            R("VITAMIN D,25-OH,TOTAL,IA", "24", "ng/mL", "30-100", 30, 100, "L", see=1),
            R("HEMOGLOBIN A1c", "5.8", "% of total Hgb", "<5.7", None, 5.7, "H", see=2),
            R("INSULIN", "6.2", "uIU/mL", "< OR = 18.4", None, 18.4),
            R("FERRITIN", "112", "ng/mL", "16-232", 16, 232),
            R("VITAMIN B12", ">2000", "pg/mL", "200-1100", 200, 1100, "H"),
            R("HS CRP", "<0.2", "mg/L", None, None, None, see=3),
        ]),
    ]
    NOTES = {
        1: ["Vitamin D status for 25-OH vitamin D:",
            "Deficiency: <20 ng/mL",
            "Insufficiency: 20 - 29 ng/mL",
            "Optimal: > or = 30 ng/mL"],
        2: ["For the purpose of screening for the presence of",
            "diabetes:",
            "<5.7%       Consistent with the absence of diabetes",
            "5.7-6.4%    Consistent with increased risk for diabetes",
            "            (prediabetes)",
            "> or =6.5%  Consistent with diabetes"],
        3: ["For ages >17 Years:",
            "hs-CRP mg/L      Risk According to AHA/CDC Guidelines",
            "<1.0             Lower relative cardiovascular risk.",
            "1.0-3.0          Average relative cardiovascular risk.",
            "3.1-10.0         Higher relative cardiovascular risk."],
    }

    def body(d):
        for title, rows in sections:
            d.need(60)
            d.t(21, d.y, title, "Helvetica-Bold", 9)
            d.t(548, d.y, "Lab: Z4M", "Helvetica-Bold", 9)
            d.y += 17
            d.t(22, d.y, "Test Name", "Helvetica-Bold", 9)
            d.t(166, d.y, "Result", "Helvetica-Bold", 9)
            d.t(238, d.y, "Reference Range/Comments", "Helvetica-Bold", 9)
            d.line(21, d.y + 4, 590)
            d.y += 18
            for r in rows:
                d.need(30)
                f = "Helvetica-Bold" if r.flag else "Helvetica"
                d.t(22, d.y, r.name, f, 9)
                d.t(166, d.y, r.vt, f, 9)
                if r.flag:
                    d.t(166 + d.width(r.vt, f) + 6, d.y, r.flag, f, 9)
                d.t(238, d.y, " ".join(x for x in (r.rt, r.unit) if x), "Helvetica", 9)
                d.y += 11
                if r.extra.get("see"):
                    d.t(238, d.y, f"See Note {r.extra['see']}", "Helvetica", 9)
                    d.y += 11
                d.y += 8
            d.y += 10
        for n, lines in NOTES.items():
            for i, ln in enumerate(lines):
                d.need(11)
                if i == 0:
                    d.t(20, d.y, f"Note {n}", "Times-Roman", 9)
                d.t(90, d.y, ln, "Courier", 9)
                d.y += 11
            d.y += 4
        d.need(40)
        d.y += 10
        d.t(21, d.y, "PERFORMING SITE:", "Times-Bold", 9)
        d.y += 12
        d.t(21, d.y, "Z4M  QUEST DIAGNOSTICS SAMPLE LABORATORY, 1 EXAMPLE PLAZA, ANYTOWN, NJ "
                     "07000-0000  Laboratory Director: EXAMPLE DIRECTOR, MD", "Times-Roman", 7.5)

    Doc(name, quest_header(p), quest_footer(p), title="Quest Diagnostics report").run(body)
    rows = [r for _, rs in sections for r in rs]
    write_expected(name, "Quest Diagnostics", "2026-02-03", p["specimen"], rows)


# ==========================================================================
# 3. Labcorp, Enterprise Report Version 2.00 ("Current Result and Flag /
#    Previous Result and Date / Units / Reference Interval")
# ==========================================================================

def labcorp_v2_header(p):
    def header(d, page):
        d.t(18, 30, p["name"], "Helvetica", 12)
        d.t(205, 30, p["dob"], "Helvetica", 12)
        d.t(313, 30, "Patient Report", "Helvetica", 12)
        d.t(186, 40, "DOB:", "Helvetica", 8)
        d.t(18, 52, "Patient ID:", "Helvetica", 8)
        d.t(186, 52, f"Age: {p['age']}", "Helvetica", 8)
        d.t(313, 52, f"Account Number: {p['account']}", "Helvetica", 8)
        d.t(18, 64, f"Specimen ID: {p['specimen']}", "Helvetica", 8)
        d.t(186, 64, f"Sex: {p['sex']}", "Helvetica", 8)
        d.t(313, 64, f"Ordering Physician: {p['physician']}", "Helvetica", 8)
        d.line(18, 74, 594)
        if page == 1:
            d.t(21, 90, f"Date Collected: {p['collected']}", "Helvetica", 9)
            d.t(165, 90, f"Date Received: {p['received']}", "Helvetica", 9)
            d.t(300, 90, f"Date Reported: {p['reported']}", "Helvetica", 9)
            d.t(505, 90, f"Fasting: {p['fasting']}", "Helvetica", 9)
            d.t(21, 112, f"Ordered Items: {p['ordered']}", "Helvetica", 10)
            return 140
        return 96
    return header


def labcorp_v2_footer(p, labs):
    def footer(d, page):
        y = 660
        if page == 1:
            d.t(18, y - 40, "Disclaimer", "Helvetica-Bold", 8)
            d.t(18, y - 30, "The Previous Result is listed for the most recent test performed by "
                            "Labcorp in the past 5 years where there is sufficient", "Helvetica", 6.5)
            d.t(18, y - 22, "patient demographic data to match the result to the patient.",
                "Helvetica", 6.5)
            d.t(18, y - 10, "Icon Legend      Out of Reference Range      Critical or Alert",
                "Helvetica", 7)
        d.t(18, y + 4, "Performing Labs", "Helvetica-Bold", 8)
        for i, lab in enumerate(labs):
            d.t(18, y + 14 + 9 * i, lab, "Helvetica", 7)
        d.t(18, y + 18 + 9 * len(labs), "For inquiries, the physician may contact "
            "Branch: 800-000-0000 Lab: 800-000-0001", "Helvetica", 7)
        d.t(18, 752, f"Date Created and Stored {p['stored']}", "Helvetica", 7)
        d.tr(594, 752, f"Final Report Page {page} of {d.total or '?'}", "Helvetica", 7)
        d.t(18, 762, "©2025 Laboratory Corporation of America® Holdings", "Helvetica", 6.5)
        d.t(250, 762, "This document contains private and confidential health information "
                      "protected by state and federal law.", "Helvetica", 6.5)
        d.t(18, 771, "All Rights Reserved - Enterprise Report Version 2.00", "Helvetica", 6.5)
        d.t(250, 771, "If you have received this document in error please call 800-000-0002",
            "Helvetica", 6.5)
    return footer


def labcorp_v2_body(panels, collected):
    """Lab codes are superscripts (5.2 pt, raised) set just after the name,
    which pdfplumber merges into the row: "Hemoglobin 02 14.9 g/dL"."""

    def colhead(d):
        d.t(36, d.y, "Test", "Helvetica", 8)
        d.t(191, d.y, "Current Result and Flag", "Helvetica", 8)
        d.t(325, d.y, "Previous Result and Date", "Helvetica", 8)
        d.t(463, d.y, "Units", "Helvetica", 8)
        d.t(521, d.y, "Reference Interval", "Helvetica", 8)
        d.line(36, d.y + 4, 590)
        d.y += 15

    def body(d):
        for title, rows in panels:
            d.need(70)
            d.tr(590, d.y, f"Date Collected: {collected}", "Helvetica", 9)
            d.y += 19
            d.t(18, d.y, title, "Helvetica-Bold", 12)
            d.y += 22
            colhead(d)
            for r in rows:
                d.need(14 + 9 * len(r.note), colhead)
                d.t(36, d.y, r.name, "Helvetica", 9)
                if r.code:
                    d.t(36 + d.width(r.name) + 4.5, d.y - 2.5, r.code, "Helvetica", 5.2)
                # Numbers right-align on the column; text results start at it.
                if num(r.vt) is None:
                    d.t(191, d.y, r.vt, "Helvetica", 9)
                else:
                    d.tr(212, d.y, r.vt, "Helvetica", 9)
                if r.flag:
                    word = r.printed_flag({"H": "High", "L": "Low", "A": "Abnormal"})
                    d.t(261, d.y, word, "Helvetica-Bold", 9)
                if r.prev:
                    d.t(325, d.y, r.prev, "Helvetica", 9)
                if r.unit:
                    d.t(463, d.y, r.unit, "Helvetica", 9)
                if r.rt:
                    d.t(535, d.y, r.rt, "Helvetica", 9)
                d.y += 13.5
                for n in r.note:
                    d.t(46, d.y, n, "Helvetica", 8)
                    d.y += 9
            d.y += 8
    return body


def labcorp_v2():
    name = "labcorp_lipid_cmp_cbc"
    p = dict(name="Example, Jordan", dob="05/09/1978", age="47", sex="Male",
             account="99990002", specimen="123-456-7890-0",
             physician="P SAMPLE", collected="08/12/2025", received="08/12/2025",
             reported="08/13/2025", fasting="Yes",
             ordered="Lipid Panel; Comp. Metabolic Panel (14); CBC With Differential/Platelet",
             stored="08/13/25 0612 ET")
    pd = "02/10/2025"
    panels = [
        ("Lipid Panel", [
            R("Cholesterol, Total", "231", "mg/dL", "100-199", 100, 199, "H",
              prev=f"219  {pd}", code="01"),
            R("Triglycerides", "162", "mg/dL", "0-149", 0, 149, "H",
              prev=f"140  {pd}", code="01"),
            R("HDL Cholesterol", "44", "mg/dL", ">39", 39, None,
              prev=f"41  {pd}", code="01"),
            R("VLDL Cholesterol Cal", "29", "mg/dL", "5-40", 5, 40,
              prev=f"26  {pd}", code="01"),
            R("LDL Chol Calc (NIH)", "158", "mg/dL", "0-99", 0, 99, "H",
              prev=f"152  {pd}", code="01"),
        ]),
        ("Comp. Metabolic Panel (14)", [
            R("Glucose", "94", "mg/dL", "70-99", 70, 99, prev=f"101  {pd}", code="01"),
            R("BUN", "17", "mg/dL", "6-24", 6, 24, prev=f"15  {pd}", code="01"),
            R("Creatinine", "1.08", "mg/dL", "0.76-1.27", 0.76, 1.27,
              prev=f"1.02  {pd}", code="01"),
            R("eGFR", "85", "mL/min/1.73", ">59", 59, None, prev=f"91  {pd}", code="01"),
            R("BUN/Creatinine Ratio", "16", None, "9-20", 9, 20, prev=f"15  {pd}", code="01"),
            R("Sodium", "140", "mmol/L", "134-144", 134, 144, prev=f"139  {pd}", code="01"),
            R("Potassium", "4.6", "mmol/L", "3.5-5.2", 3.5, 5.2, prev=f"4.3  {pd}", code="01"),
            R("Chloride", "102", "mmol/L", "96-106", 96, 106, prev=f"101  {pd}", code="01"),
            R("Carbon Dioxide, Total", "23", "mmol/L", "20-29", 20, 29,
              prev=f"24  {pd}", code="01"),
            R("Calcium", "6.4", "mg/dL", "8.7-10.2", 8.7, 10.2, "L", pf="Critical Low",
              prev=f"9.4  {pd}", code="01"),
            R("Protein, Total", "7.1", "g/dL", "6.0-8.5", 6.0, 8.5, prev=f"7.0  {pd}", code="01"),
            R("Albumin", "4.7", "g/dL", "3.8-4.9", 3.8, 4.9, prev=f"4.6  {pd}", code="01"),
            R("Globulin, Total", "2.4", "g/dL", "1.5-4.5", 1.5, 4.5, prev=f"2.4  {pd}", code="01"),
            R("Bilirubin, Total", "0.5", "mg/dL", "0.0-1.2", 0.0, 1.2, prev=f"0.6  {pd}", code="01"),
            R("Alkaline Phosphatase", "71", "IU/L", "44-121", 44, 121, prev=f"68  {pd}", code="01"),
            R("AST (SGOT)", "22", "IU/L", "0-40", 0, 40, prev=f"25  {pd}", code="01"),
            R("ALT (SGPT)", "48", "IU/L", "0-44", 0, 44, "H", prev=f"39  {pd}", code="01"),
        ]),
        ("CBC With Differential/Platelet", [
            R("WBC", "6.8", "x10E3/uL", "3.4-10.8", 3.4, 10.8, prev=f"7.1  {pd}", code="02"),
            R("RBC", "5.02", "x10E6/uL", "4.14-5.80", 4.14, 5.80, prev=f"4.97  {pd}", code="02"),
            R("Hemoglobin", "15.4", "g/dL", "13.0-17.7", 13.0, 17.7, prev=f"15.1  {pd}", code="02"),
            R("Hematocrit", "46.1", "%", "37.5-51.0", 37.5, 51.0, prev=f"45.2  {pd}", code="02"),
            R("MCV", "92", "fL", "79-97", 79, 97, prev=f"91  {pd}", code="02"),
            R("MCH", "30.7", "pg", "26.6-33.0", 26.6, 33.0, prev=f"30.4  {pd}", code="02"),
            R("MCHC", "33.4", "g/dL", "31.5-35.7", 31.5, 35.7, prev=f"33.4  {pd}", code="02"),
            R("RDW", "12.6", "%", "11.6-15.4", 11.6, 15.4, prev=f"12.8  {pd}", code="02"),
            R("Platelets", "241", "x10E3/uL", "150-450", 150, 450, prev=f"236  {pd}", code="02"),
            R("Neutrophils", "58", "%", "Not Estab.", code="02"),
            R("Lymphs", "31", "%", "Not Estab.", code="02"),
            R("Monocytes", "8", "%", "Not Estab.", code="02"),
            R("Eos", "2", "%", "Not Estab.", code="02"),
            R("Basos", "1", "%", "Not Estab.", code="02"),
            R("Neutrophils (Absolute)", "3.9", "x10E3/uL", "1.4-7.0", 1.4, 7.0, code="02"),
            R("Lymphs (Absolute)", "2.1", "x10E3/uL", "0.7-3.1", 0.7, 3.1, code="02"),
            R("Monocytes(Absolute)", "0.5", "x10E3/uL", "0.1-0.9", 0.1, 0.9, code="02"),
            R("Eos (Absolute)", "0.1", "x10E3/uL", "0.0-0.4", 0.0, 0.4, code="02"),
            R("Baso (Absolute)", "0.1", "x10E3/uL", "0.0-0.2", 0.0, 0.2, code="02"),
            R("Immature Granulocytes", "0", "%", "Not Estab.", code="02"),
            R("Immature Grans (Abs)", "0.0", "x10E3/uL", "0.0-0.1", 0.0, 0.1, code="02"),
        ]),
    ]
    labs = ["01: XA - Labcorp Example City, 100 Sample Court, Example City, NC 27000-0000 "
            "Dir: Example Director, MD",
            "02: XB - Labcorp Example Town, 200 Sample Street, Example Town, NC 27000-0001 "
            "Dir: Example Director, PhD"]
    Doc(name, labcorp_v2_header(p), labcorp_v2_footer(p, labs), bottom=612,
        title="Labcorp patient report").run(labcorp_v2_body(panels, p["collected"]))
    rows = [r for _, rs in panels for r in rs]
    write_expected(name, "Labcorp", "2025-08-12", p["specimen"], rows,
                   notes="Every row carries a Previous Result and Date; none of those "
                         "values is the current result.")


# ==========================================================================
# 4. Labcorp, Enterprise Report Version 1.00 ("TESTS RESULT FLAG UNITS
#    REFERENCE INTERVAL LAB")
# ==========================================================================

def labcorp_v1():
    name = "labcorp_thyroid_vitd_a1c"
    p = dict(name="EXAMPLE, RILEY", specimen="234-567-8901-0", account="99990003",
             dob="11/30/1984", age="041/02/11", sex="F", collected="01/27/2026 0815 Local",
             received="01/27/2026", entered="01/27/2026", reported="01/29/2026 0644 ET")
    panels = [
        ("Thyroid Panel With TSH", [
            R("TSH", "3.950", "uIU/mL", "0.450 - 4.500", 0.450, 4.500, code="01"),
            R("Thyroxine (T4)", "7.8", "ug/dL", "4.5 - 12.0", 4.5, 12.0, code="01"),
            R("T3 Uptake", "29", "%", "24 - 39", 24, 39, code="01"),
            R("Free Thyroxine Index", "2.3", None, "1.2 - 4.9", 1.2, 4.9, code="01"),
        ]),
        ("T4,Free(Direct)", [
            R("T4,Free(Direct)", "1.31", "ng/dL", "0.82 - 1.77", 0.82, 1.77, code="01"),
        ]),
        ("Hemoglobin A1c", [
            R("Hemoglobin A1c", "5.9", "%", "4.8 - 5.6", 4.8, 5.6, "H", code="01",
              note=["Please Note:",
                    "      Prediabetes: 5.7 - 6.4",
                    "         Diabetes: >6.4",
                    "      Glycemic control for adults with diabetes: <7.0"]),
        ]),
        ("Vitamin D, 25-Hydroxy", [
            R("Vitamin D, 25-Hydroxy", "18.7", "ng/mL", "30.0 - 100.0", 30.0, 100.0, "L",
              code="01",
              note=["Vitamin D deficiency has been defined by the Institute of",
                    "Medicine and an Endocrine Society practice guideline as a",
                    "level of serum 25-OH vitamin D less than 20 ng/mL (1,2).",
                    "The Endocrine Society went on to further define vitamin D",
                    "insufficiency as a level between 21 and 29 ng/mL (2)."]),
        ]),
        ("C-Reactive Protein, Cardiac", [
            R("C-Reactive Protein, Cardiac", "<0.30", "mg/L", "0.00 - 3.00", 0.00, 3.00,
              code="01",
              note=["Relative Risk for Future Cardiovascular Event",
                    "                  Low  <1.00",
                    "              Average  1.00 - 3.00",
                    "                 High  >3.00"]),
        ]),
        ("Iron and B12", [
            R("Ferritin", "145", "ng/mL", "15 - 150", 15, 150, code="01"),
            R("Iron", "41", "ug/dL", "27 - 159", 27, 159, code="01"),
            R("Vitamin B12", "812", "pg/mL", "232 - 1245", 232, 1245, code="01"),
            R("Folate (Folic Acid), Serum", ">20.0", "ng/mL", ">3.0", 3.0, None, code="01",
              note=["Note:",
                    "A serum folate concentration of less than 3.1 ng/mL is",
                    "considered to represent clinical deficiency."]),
        ]),
    ]

    def header(d, page):
        d.t(18, 24, "1", "Helvetica", 8)
        d.t(18, 38, "Patient Report", "Helvetica-Bold", 14)
        if page > 1:
            d.t(18, 56, f"Patient: {p['name']}", "Helvetica", 8)
            d.t(300, 56, f"Specimen ID: {p['specimen']}", "Helvetica", 8)
            d.t(18, 66, f"DOB: {p['dob']}  Patient ID:  Control ID:", "Helvetica", 8)
            d.t(300, 66, f"Date collected: {p['collected']}", "Helvetica", 8)
            d.t(18, 86, "TESTS", "Helvetica-Bold", 8)
            d.t(230, 86, "RESULT", "Helvetica-Bold", 8)
            d.t(300, 86, "FLAG", "Helvetica-Bold", 8)
            d.t(350, 86, "UNITS", "Helvetica-Bold", 8)
            d.t(420, 86, "REFERENCE INTERVAL", "Helvetica-Bold", 8)
            d.t(560, 86, "LAB", "Helvetica-Bold", 8)
            d.line(18, 90, 594)
            return 104
        d.t(18, 56, f"Specimen ID: {p['specimen']}", "Helvetica", 9)
        d.t(160, 56, f"Acct #: {p['account']}", "Helvetica", 9)
        d.t(260, 56, "Phone: (555) 555-0100", "Helvetica", 9)
        d.t(380, 56, "Rte: 00", "Helvetica", 9)
        d.t(18, 68, "Control ID:", "Helvetica", 9)
        d.t(330, 68, "Example Family Medicine", "Helvetica", 9)
        d.t(18, 84, p["name"], "Helvetica-Bold", 10)
        d.t(330, 84, "300 Sample Avenue", "Helvetica", 9)
        d.t(330, 96, "ANYTOWN NC 27000", "Helvetica", 9)
        d.t(18, 116, "Patient Details", "Helvetica-Bold", 9)
        d.t(200, 116, "Specimen Details", "Helvetica-Bold", 9)
        d.t(420, 116, "Physician Details", "Helvetica-Bold", 9)
        d.t(18, 128, f"DOB: {p['dob']}", "Helvetica", 8)
        d.t(200, 128, f"Date collected: {p['collected']}", "Helvetica", 8)
        d.t(420, 128, "Ordering: P EXAMPLE", "Helvetica", 8)
        d.t(18, 138, f"Age(y/m/d): {p['age']}", "Helvetica", 8)
        d.t(200, 138, f"Date received: {p['received']}", "Helvetica", 8)
        d.t(420, 138, "Referring:", "Helvetica", 8)
        d.t(18, 148, f"Gender: {p['sex']}", "Helvetica", 8)
        d.t(200, 148, f"Date entered: {p['entered']}", "Helvetica", 8)
        d.t(420, 148, "ID:", "Helvetica", 8)
        d.t(18, 158, "Patient ID:", "Helvetica", 8)
        d.t(200, 158, f"Date reported: {p['reported']}", "Helvetica", 8)
        d.t(420, 158, "NPI: 0000000000", "Helvetica", 8)
        d.t(18, 176, "General Comments & Additional Information", "Helvetica-Bold", 9)
        d.t(18, 188, "Clinical Info: FASTING", "Helvetica", 8)
        d.t(18, 204, "Ordered Items", "Helvetica-Bold", 9)
        d.t(18, 215, "Thyroid Panel With TSH; T4,Free(Direct); Hemoglobin A1c; Vitamin D, "
                     "25-Hydroxy; C-Reactive Protein, Cardiac;", "Helvetica", 8)
        d.t(18, 225, "Ferritin; Iron; Vitamin B12; Folate (Folic Acid), Serum", "Helvetica", 8)
        d.t(18, 244, "TESTS", "Helvetica-Bold", 8)
        d.t(230, 244, "RESULT", "Helvetica-Bold", 8)
        d.t(300, 244, "FLAG", "Helvetica-Bold", 8)
        d.t(350, 244, "UNITS", "Helvetica-Bold", 8)
        d.t(420, 244, "REFERENCE INTERVAL", "Helvetica-Bold", 8)
        d.t(560, 244, "LAB", "Helvetica-Bold", 8)
        d.line(18, 248, 594)
        return 262

    def footer(d, page):
        if page == d.total:
            d.t(18, 700, "01  XA   Labcorp Example City          Dir: Example Director, MD",
                "Helvetica", 8)
            d.t(18, 710, "      100 Sample Court, Example City, NC 27000-0000", "Helvetica", 8)
            d.t(18, 720, "For inquiries, the physician may contact Branch: 800-000-0000 "
                         "Lab: 800-000-0001", "Helvetica", 8)
        d.t(18, 742, "Date Issued: 01/29/26 0650 ET", "Helvetica", 8)
        d.t(250, 742, "FINAL REPORT", "Helvetica-Bold", 8)
        d.tr(594, 742, f"Page {page} of {d.total or '?'}", "Helvetica", 8)
        d.t(18, 754, "This document contains private and confidential health information "
                     "protected by state and federal law.", "Helvetica", 6.5)
        d.tr(594, 754, "© 1995-2026 Laboratory Corporation of America® Holdings",
             "Helvetica", 6.5)
        d.t(18, 763, "If you have received this document in error, please call 800-000-0002",
            "Helvetica", 6.5)
        d.tr(594, 763, "All Rights Reserved - Enterprise Report Version: 1 . 0 0",
             "Helvetica", 6.5)

    def body(d):
        for title, rows in panels:
            d.need(40)
            if not (len(rows) == 1 and rows[0].name == title):
                d.t(18, d.y, title, "Helvetica-Bold", 9)
                d.y += 12
            for r in rows:
                d.need(12 + 10 * len(r.note))
                d.t(30, d.y, r.name, "Helvetica", 9)
                d.tr(262, d.y, r.vt, "Helvetica", 9)
                if r.flag:
                    d.t(300, d.y, {"H": "High", "L": "Low"}[r.flag], "Helvetica-Bold", 9)
                if r.unit:
                    d.t(350, d.y, r.unit, "Helvetica", 9)
                if r.rt:
                    d.t(420, d.y, r.rt, "Helvetica", 9)
                d.t(562, d.y, r.code, "Helvetica", 9)
                d.y += 12
                for n in r.note:
                    d.t(40, d.y, n, "Courier", 8.5)
                    d.y += 10
            d.y += 6

    Doc(name, header, footer, bottom=690, title="Labcorp patient report").run(body)
    rows = [r for _, rs in panels for r in rs]
    write_expected(name, "Labcorp", "2026-01-27", p["specimen"], rows)


# ==========================================================================
# 5. Labcorp OnDemand (consumer-ordered): the v2 report, OnDemand account,
#    qualitative results and the classic Chol/HDL risk table
# ==========================================================================

def labcorp_ondemand():
    name = "labcorp_ondemand_consumer"
    p = dict(name="Sample, Casey", dob="09/17/1990", age="35", sex="Female",
             account="99990004", specimen="345-678-9012-0",
             physician="INDEPENDENT PHYSICIAN", collected="03/18/2026",
             received="03/18/2026", reported="03/19/2026", fasting="No",
             ordered="Comprehensive Health Test; HIV Ab/p24 Ag Screen",
             stored="03/19/26 0815 ET")
    panels = [
        ("Lipid Panel w/ Chol/HDL Ratio", [
            R("Cholesterol, Total", "188", "mg/dL", "100-199", 100, 199, code="01"),
            R("Triglycerides", "64", "mg/dL", "0-149", 0, 149, code="01"),
            R("HDL Cholesterol", "71", "mg/dL", ">39", 39, None, code="01"),
            R("VLDL Cholesterol Cal", "12", "mg/dL", "5-40", 5, 40, code="01"),
            R("LDL Chol Calc (NIH)", "105", "mg/dL", "0-99", 0, 99, "H", code="01"),
            R("T. Chol/HDL Ratio", "2.6", "ratio", "0.0-4.4", 0.0, 4.4, code="01",
              note=["                       T. Chol/HDL Ratio",
                    "                                  Men   Women",
                    "                 1/2 Avg.Risk     3.4     3.3",
                    "                     Avg.Risk     5.0     4.4",
                    "                  2X Avg.Risk     9.6     7.1",
                    "                  3X Avg.Risk    23.4    11.0"]),
        ]),
        ("Comp. Metabolic Panel (14)", [
            R("Glucose", "88", "mg/dL", "70-99", 70, 99, code="01"),
            R("BUN", "11", "mg/dL", "6-20", 6, 20, code="01"),
            R("Creatinine", "0.81", "mg/dL", "0.57-1.00", 0.57, 1.00, code="01"),
            R("eGFR", "97", "mL/min/1.73", ">59", 59, None, code="01"),
            R("BUN/Creatinine Ratio", "14", None, "9-23", 9, 23, code="01"),
            R("Sodium", "138", "mmol/L", "134-144", 134, 144, code="01"),
            R("Potassium", "4.2", "mmol/L", "3.5-5.2", 3.5, 5.2, code="01"),
            R("Chloride", "101", "mmol/L", "96-106", 96, 106, code="01"),
            R("Carbon Dioxide, Total", "22", "mmol/L", "20-29", 20, 29, code="01"),
            R("Calcium", "9.3", "mg/dL", "8.7-10.2", 8.7, 10.2, code="01"),
            R("Protein, Total", "6.9", "g/dL", "6.0-8.5", 6.0, 8.5, code="01"),
            R("Albumin", "4.4", "g/dL", "3.9-4.9", 3.9, 4.9, code="01"),
            R("Globulin, Total", "2.5", "g/dL", "1.5-4.5", 1.5, 4.5, code="01"),
            R("Bilirubin, Total", "0.3", "mg/dL", "0.0-1.2", 0.0, 1.2, code="01"),
            R("Alkaline Phosphatase", "62", "IU/L", "44-121", 44, 121, code="01"),
            R("AST (SGOT)", "17", "IU/L", "0-40", 0, 40, code="01"),
            R("ALT (SGPT)", "13", "IU/L", "0-32", 0, 32, code="01"),
        ]),
        ("Hemoglobin A1c", [
            R("Hemoglobin A1c", "5.2", "%", "4.8-5.6", 4.8, 5.6, code="01",
              note=["Prediabetes: 5.7 - 6.4",
                    "Diabetes: >6.4",
                    "Glycemic control for adults with diabetes: <7.0"]),
        ]),
        ("HIV Ab/p24 Ag Screen", [
            R("HIV Screen 4th Generation wRfx", "Non Reactive", None, "Non Reactive",
              code="01"),
        ]),
    ]
    labs = ["01: XC - Labcorp Example Village, 400 Sample Lane, Example Village, NJ 07000-0002 "
            "Dir: Example Director, MD"]
    Doc(name, labcorp_v2_header(p), labcorp_v2_footer(p, labs), bottom=612,
        title="Labcorp patient report").run(labcorp_v2_body(panels, p["collected"]))
    rows = [r for _, rs in panels for r in rs]
    write_expected(name, "Labcorp", "2026-03-18", p["specimen"], rows,
                   notes="The T. Chol/HDL Ratio risk table under the ratio row is a "
                         "comment, not results.")


# ==========================================================================
# 6. Function Health results export (approximated: no public sample exists)
# ==========================================================================

def function_health():
    name = "function_health_export"
    F, FB = "Vera", "VeraBd"
    out_of_range = [
        ("Heart", [
            R("LDL Cholesterol", "142", "mg/dL", "<100", None, 100, "H"),
            R("Apolipoprotein B (ApoB)", "104", "mg/dL", "<90", None, 90, "H"),
            R("Lipoprotein (a)", "88", "nmol/L", "<75", None, 75, "H"),
            R("Total Cholesterol", "221", "mg/dL", "<200", None, 200, "H"),
        ]),
        ("Metabolic", [
            R("Hemoglobin A1c", "5.7", "%", "<5.7", None, 5.7, "H"),
            R("Uric Acid", "7.4", "mg/dL", "4.0-7.0", 4.0, 7.0, "H"),
        ]),
        ("Nutrients", [
            R("Vitamin D", "27", "ng/mL", "30-100", 30, 100, "L"),
            R("Omega-3 Total", "3.9", "% by wt", "≥ 5.5", 5.5, None, "L"),
        ]),
    ]
    in_range = [
        ("Heart", [
            R("HDL Cholesterol", "52", "mg/dL", "≥ 40", 40, None),
            R("Triglycerides", "96", "mg/dL", "<150", None, 150),
            R("Non-HDL Cholesterol", "169", "mg/dL", "<190", None, 190),
            R("hs-CRP", "0.6", "mg/L", "<1.0", None, 1.0),
            R("Homocysteine", "9.1", "µmol/L", "<11.4", None, 11.4),
        ]),
        ("Metabolic", [
            R("Glucose", "89", "mg/dL", "65-99", 65, 99),
            R("Insulin", "5.4", "µIU/mL", "≤ 18.4", None, 18.4),
        ]),
        ("Kidney", [
            R("Creatinine", "0.98", "mg/dL", "0.60-1.29", 0.60, 1.29),
            R("eGFR", "98", "mL/min/1.73m2", "≥ 60", 60, None),
            R("BUN", "15", "mg/dL", "7-25", 7, 25),
        ]),
        ("Liver", [
            R("ALT", "22", "U/L", "9-46", 9, 46),
            R("AST", "19", "U/L", "10-40", 10, 40),
            R("GGT", "18", "U/L", "3-70", 3, 70),
            R("Albumin", "4.6", "g/dL", "3.6-5.1", 3.6, 5.1),
        ]),
        ("Thyroid", [
            R("TSH", "1.62", "mIU/L", "0.40-4.50", 0.40, 4.50),
            R("Free T4", "1.2", "ng/dL", "0.8-1.8", 0.8, 1.8),
            R("Free T3", "3.2", "pg/mL", "2.3-4.2", 2.3, 4.2),
            R("TPO Antibodies", "<1", "IU/mL", "<9", None, 9),
        ]),
        ("Hormones", [
            R("Testosterone, Total", "612", "ng/dL", "250-827", 250, 827),
            R("SHBG", "38", "nmol/L", "10-50", 10, 50),
            R("Cortisol", "14.2", "mcg/dL", "4.0-22.0", 4.0, 22.0),
        ]),
        ("Blood", [
            R("Hemoglobin", "15.0", "g/dL", "13.2-17.1", 13.2, 17.1),
            R("White Blood Cell Count", "5.6", "Thousand/µL", "3.8-10.8", 3.8, 10.8),
            R("Platelet Count", "231", "Thousand/µL", "140-400", 140, 400),
            R("Ferritin", "118", "ng/mL", "38-380", 38, 380),
        ]),
        ("Environmental toxins", [
            R("Lead (Venous)", "<1.0", "mcg/dL", "<3.5", None, 3.5),
            R("Mercury, Blood", "2.1", "mcg/L", "≤ 10", None, 10),
        ]),
    ]
    other = [
        ("Other", [
            R("ABO Group", "A", None),
            R("Rh Type", "Positive", None),
            R("Lipoprotein Fractionation, LDL Pattern", "A", None),
        ]),
    ]
    groups = [("Out of Range", out_of_range), ("In Range", in_range), ("Other", other)]
    n_out = sum(len(r) for _, r in out_of_range)
    n_in = sum(len(r) for _, r in in_range)
    n_other = sum(len(r) for _, r in other)

    def header(d, page):
        d.t(40, 40, "Function", FB, 16)
        d.tr(572, 34, "Alex Example", F, 9)
        d.tr(572, 46, "Collected Aug 12, 2025", F, 9)
        d.line(40, 58, 572)
        return 84

    def footer(d, page):
        d.line(40, 748, 572)
        d.t(40, 762, "Results processed by Quest Diagnostics. Reviewed by a licensed "
                     "Function Health clinician.", F, 7)
        d.tr(572, 762, f"Page {page} of {d.total or '?'}", F, 7)

    def colhead(d):
        d.t(52, d.y, "Biomarker", FB, 8)
        d.t(290, d.y, "Result", FB, 8)
        d.t(350, d.y, "Unit", FB, 8)
        d.t(430, d.y, "Range", FB, 8)
        d.t(500, d.y, "Status", FB, 8)
        d.y += 14

    status = {"H": "Above Range", "L": "Below Range", None: "In Range"}

    def body(d):
        d.t(40, d.y, "Your Results", FB, 20)
        d.y += 24
        d.t(40, d.y, f"{n_out + n_in + n_other} biomarkers tested", F, 10)
        d.y += 14
        d.t(40, d.y, f"{n_in} In Range    {n_out} Out of Range    {n_other} Other", F, 10)
        d.y += 26
        for gname, cats in groups:
            d.need(60)
            d.box(40, d.y - 12, 532, 18, fill=0.92)
            d.t(46, d.y, gname, FB, 12)
            d.tr(566, d.y, str(sum(len(r) for _, r in cats)), FB, 12)
            d.y += 22
            for cname, rows in cats:
                d.need(40)
                d.t(46, d.y, cname, FB, 10)
                d.y += 15
                colhead(d)
                for r in rows:
                    d.need(14)
                    d.t(52, d.y, r.name, F, 9)
                    d.t(290, d.y, r.vt, FB if r.flag else F, 9)
                    if r.unit:
                        d.t(350, d.y, r.unit, F, 9)
                    if r.rt:
                        d.t(430, d.y, r.rt, F, 9)
                    if gname != "Other":
                        d.t(500, d.y, status[r.flag], F, 9)
                    d.y += 14
                d.y += 8
            d.y += 6

    Doc(name, header, footer, bottom=730, title="Function Health results").run(body)
    rows = [r for _, cats in groups for _, rs in cats for r in rs]
    write_expected(name, "Function Health", "2025-08-12", None, rows,
                   notes="Processing lab is Quest Diagnostics. Status words map Above Range "
                         "-> H, Below Range -> L. Ranges use the Unicode ≥ and ≤ "
                         "signs and units use the micro sign µ.")


# ==========================================================================
# 7. Epic MyChart test-details page, printed from the browser
# ==========================================================================

def epic_mychart():
    name = "epic_mychart_printout"
    rows = [
        R("Sodium", "139", "mmol/L", "135 - 145", 135, 145),
        R("Potassium", "6.9", "mmol/L", "3.5 - 5.1", 3.5, 5.1, "A", pf="Critical"),
        R("Chloride", "103", "mmol/L", "98 - 107", 98, 107),
        R("CO2", "25", "mmol/L", "21 - 31", 21, 31),
        R("Anion Gap", "11", "mmol/L", "5 - 15", 5, 15),
        R("BUN", "14", "mg/dL", "7 - 25", 7, 25),
        R("Creatinine", "0.94", "mg/dL", "0.60 - 1.30", 0.60, 1.30),
        R("eGFR", ">60", "mL/min/1.73 m2", ">=60", 60, None),
        R("Glucose", "104", "mg/dL", "70 - 99", 70, 99, "H", pf="(H)"),
        R("Calcium", "9.4", "mg/dL", "8.6 - 10.3", 8.6, 10.3),
        R("Total Protein", "7.2", "g/dL", "6.4 - 8.3", 6.4, 8.3),
        R("Albumin", "4.3", "g/dL", "3.5 - 5.2", 3.5, 5.2),
        R("AST", "26", "U/L", "0 - 40", 0, 40),
        R("ALT", "19", "U/L", "0 - 41", 0, 41),
        R("Alkaline Phosphatase", "128", "U/L", "40 - 129", 40, 129),
        R("Total Bilirubin", "1.4", "mg/dL", "0.0 - 1.2", 0.0, 1.2, "H"),
    ]
    URL = ("https://mychart.examplehealth.org/MyChart/app/test-results/"
           "details?orderId=WP-24abc0000000000000000")

    def header(d, page):
        d.t(24, 20, "8/14/25, 9:02 AM", "Helvetica", 8)
        d.t(250, 20, "Test Details - MyChart", "Helvetica", 8)
        if page == 1:
            d.t(40, 50, "MyChart", "Helvetica-Bold", 14)
            d.t(120, 50, "Example Health", "Helvetica", 10)
            d.line(40, 60, 572)
            d.t(40, 88, "Comprehensive Metabolic Panel", "Helvetica-Bold", 16)
            d.t(40, 106, "Collected on Aug 12, 2025 8:14 AM", "Helvetica", 10)
            d.t(40, 120, "Results", "Helvetica-Bold", 12)
            return 146
        return 46

    def footer(d, page):
        d.t(24, 776, URL, "Helvetica", 8)
        d.tr(588, 776, f"{page}/{d.total or '?'}", "Helvetica", 8)

    def body(d):
        d.box(40, d.y - 11, 532, 40)
        d.t(50, d.y, "Your provider's comment", "Helvetica-Bold", 9)
        d.t(50, d.y + 13, "Your kidney and liver numbers look fine. Glucose was 104, a bit "
                          "high for a fasting draw; we can recheck at your next visit.",
            "Helvetica", 8.5)
        d.t(50, d.y + 24, "- Pat Example, MD", "Helvetica", 8.5)
        d.y += 50
        for r in rows:
            d.need(64)
            d.t(40, d.y, r.name, "Helvetica-Bold", 11)
            d.y += 15
            d.t(40, d.y, f"Normal range: {r.rt} {r.unit}", "Helvetica", 9)
            d.y += 16
            # The range bar: a drawn track with its two ends labelled. The
            # labels are text, so they come out as a line of their own.
            d.box(40, d.y - 6, 200, 4, fill=0.85)
            if r.lo is not None:
                d.t(40, d.y + 8, f"{r.lo:g}", "Helvetica", 7)
            if r.hi is not None:
                d.tr(240, d.y + 8, f"{r.hi:g}", "Helvetica", 7)
            d.t(260, d.y, "Value", "Helvetica", 8)
            d.t(300, d.y, f"{r.vt} {r.unit}", "Helvetica-Bold", 11)
            if r.flag:
                d.t(300 + d.width(f"{r.vt} {r.unit}", "Helvetica-Bold", 11) + 8, d.y,
                    r.printed_flag({"H": "High", "L": "Low", "A": "Abnormal"}),
                    "Helvetica-Bold", 9)
            d.y += 22
            d.line(40, d.y, 572, 0.3)
            d.y += 16
        d.need(110)
        d.t(40, d.y, "Lab Information", "Helvetica-Bold", 11)
        d.y += 15
        d.t(40, d.y, "Specimen Collected: 08/12/25 8:14 AM", "Helvetica", 9)
        d.y += 12
        d.t(40, d.y, "Last Resulted: 08/12/25 11:47 AM", "Helvetica", 9)
        d.y += 12
        d.t(40, d.y, "Authorizing provider: Pat Example, MD", "Helvetica", 9)
        d.y += 12
        d.t(40, d.y, "Performing lab: EXAMPLE HEALTH CLINICAL LABORATORY, 500 Sample "
                     "Blvd, Anytown, CA 90000", "Helvetica", 9)
        d.y += 12
        d.t(40, d.y, "Lab Order ID: 000000000", "Helvetica", 9)

    Doc(name, header, footer, bottom=740, title="Test Details - MyChart").run(body)
    write_expected(name, "Example Health Clinical Laboratory", "2025-08-12", None, rows,
                   notes="The browser print header (date, page title) and footer (URL, "
                         "page n/m) are not report content. The range-bar end labels "
                         "repeat the range bounds as loose numbers. Potassium prints "
                         "'Critical' (no direction, so A); Glucose prints '(H)'.")


# ==========================================================================
# 8. An unknown layout: two tables side by side, result before name
# ==========================================================================

def odd_layout():
    name = "unknown_two_column_screening"
    left = [
        R("Total Cholesterol", "196", "mg/dL", "<200", None, 200),
        R("HDL", "47", "mg/dL", "40+", 40, None),
        R("LDL (calc.)", "121", "mg/dL", "<130", None, 130),
        R("Triglycerides", "141", "mg/dL", "<150", None, 150),
        R("Glucose (fasting)", "103", "mg/dL", "70-99", 70, 99, "H"),
        R("HbA1c", "5.5", "%", "<5.7", None, 5.7),
    ]
    right = [
        R("Hemoglobin", "13.1", "g/dL", "13.5-17.5", 13.5, 17.5, "L"),
        R("Hematocrit", "40.2", "%", "41-53", 41, 53, "L"),
        R("Platelets", "265", "K/uL", "150-400", 150, 400),
        R("TSH", "2.8", "uIU/mL", "0.4-4.0", 0.4, 4.0),
        R("PSA, total", "0.9", "ng/mL", "0-4.0", 0, 4.0),
        R("Vit. D (25-OH)", "41", "ng/mL", "30-100", 30, 100),
    ]

    def header(d, page):
        d.t(40, 44, "WELLNESS SCREENING SUMMARY", "Times-Bold", 15)
        d.t(40, 60, "Community Health Fair - Anytown Civic Center", "Times-Italic", 10)
        d.t(40, 82, "Participant: R. Example     Participant #: CHF-0042", "Times-Roman", 10)
        d.t(40, 95, "Screening date: 12-AUG-2025     Report generated 2025-08-14",
            "Times-Roman", 10)
        d.line(40, 106, 572, 1)
        return 132

    def footer(d, page):
        d.t(40, 760, "Screening results are not a diagnosis. Values marked ^ are above "
                     "and v below the reference interval.", "Times-Roman", 7.5)

    def table(d, x, y, title, rows):
        d.t(x, y, title, "Times-Bold", 11)
        y += 16
        d.t(x, y, "Result", "Times-Bold", 8.5)
        d.t(x + 50, y, "Test", "Times-Bold", 8.5)
        d.t(x + 150, y, "Units", "Times-Bold", 8.5)
        d.t(x + 198, y, "Ref.", "Times-Bold", 8.5)
        y += 14
        for r in rows:
            mark = {"H": " ^", "L": " v"}.get(r.flag, "")
            d.t(x, y, r.vt + mark, "Times-Bold" if r.flag else "Times-Roman", 9.5)
            d.t(x + 50, y, r.name, "Times-Roman", 9.5)
            d.t(x + 150, y, r.unit, "Times-Roman", 9.5)
            d.t(x + 198, y, r.rt, "Times-Roman", 9.5)
            y += 14

    def body(d):
        table(d, 40, d.y, "Heart & Metabolism", left)
        table(d, 316, d.y, "Blood & Other", right)

    Doc(name, header, footer, title="Screening summary").run(body)
    write_expected(name, "Community Health Fair", "2025-08-12", None, left + right,
                   notes="Two tables share baselines, so every pdfplumber line holds one "
                         "row from each table. Meant for the vision fallback.")


# ==========================================================================
# 9. Mixed SI and conventional units on one report
# ==========================================================================

def mixed_units():
    name = "mixed_si_conventional_units"
    rows = [
        R("Glucose, fasting", "5.3", "mmol/L", "3.9 - 5.5", 3.9, 5.5),
        R("Glucose, fasting", "95", "mg/dL", "70 - 99", 70, 99),
        R("Creatinine", "88", "µmol/L", "62 - 106", 62, 106),
        R("Cholesterol, total", "5.6", "mmol/L", "< 5.2", None, 5.2, "H"),
        R("HDL cholesterol", "1.21", "mmol/L", "> 1.0", 1.0, None),
        R("LDL cholesterol", "3.7", "mmol/L", "< 3.4", None, 3.4, "H"),
        R("Triglycerides", "1.45", "mmol/L", "< 1.7", None, 1.7),
        R("Hemoglobin A1c", "5.6", "%", "4.0 - 5.6", 4.0, 5.6),
        R("Hemoglobin A1c (IFCC)", "38", "mmol/mol", "20 - 38", 20, 38),
        R("Vitamin D, 25-OH", "32", "ng/mL", "30 - 100", 30, 100),
        R("Vitamin D, 25-OH", "80", "nmol/L", "75 - 250", 75, 250),
        R("Hemoglobin", "148", "g/L", "135 - 175", 135, 175),
        R("WBC", "6.2", "10^3/µL", "4.0 - 11.0", 4.0, 11.0),
        R("Platelets", "250", "x10^9/L", "150 - 400", 150, 400),
        R("Ferritin", "95", "µg/L", "30 - 400", 30, 400),
        R("Testosterone, total", "18.2", "nmol/L", "8.6 - 29.0", 8.6, 29.0),
        R("Vitamin B12", "450", "pmol/L", "145 - 569", 145, 569),
        R("TSH", "1.9", "mIU/L", "0.4 - 4.0", 0.4, 4.0),
        R("Urea", "4.8", "mmol/L", "2.5 - 7.8", 2.5, 7.8),
        R("Potassium", "5.6", "mmol/L", "3.5 - 5.1", 3.5, 5.1, "H", pf="*H"),
        R("Sodium", "121", "mmol/L", "135 - 145", 135, 145, "L", pf="LL"),
    ]

    def header(d, page):
        d.t(40, 44, "EXAMPLE DIAGNOSTICS LABORATORY", "Helvetica-Bold", 14)
        d.t(40, 58, "International Patient Services - results in SI and conventional units",
            "Helvetica", 8.5)
        d.t(40, 80, "Patient: Example, Morgan", "Helvetica", 9)
        d.t(300, 80, "Accession: ED-2026-000417", "Helvetica", 9)
        d.t(40, 92, "DOB: 04/22/1969   Sex: F", "Helvetica", 9)
        d.t(300, 92, "Collected: 04/06/2026 07:55", "Helvetica", 9)
        d.t(300, 104, "Reported: 04/07/2026 10:30", "Helvetica", 9)
        d.line(40, 114, 572)
        d.t(40, 130, "Test", "Helvetica-Bold", 9)
        d.t(220, 130, "Result", "Helvetica-Bold", 9)
        d.t(280, 130, "Flag", "Helvetica-Bold", 9)
        d.t(330, 130, "Units", "Helvetica-Bold", 9)
        d.t(430, 130, "Reference Interval", "Helvetica-Bold", 9)
        d.line(40, 134, 572)
        return 150

    def footer(d, page):
        d.t(40, 760, "* Result outside reference interval.   Page "
                     f"{page} of {d.total or '?'}", "Helvetica", 7.5)

    def body(d):
        for r in rows:
            d.t(40, d.y, r.name, "Helvetica", 9)
            d.t(220, d.y, r.vt, "Helvetica-Bold" if r.flag else "Helvetica", 9)
            if r.flag:
                d.t(280, d.y, r.printed_flag({"H": "* HIGH", "L": "* LOW"}),
                    "Helvetica-Bold", 9)
            d.t(330, d.y, r.unit, "Helvetica", 9)
            d.t(430, d.y, r.rt, "Helvetica", 9)
            d.y += 15

    Doc(name, header, footer, title="Laboratory report").run(body)
    write_expected(name, "Example Diagnostics Laboratory", "2026-04-06", "ED-2026-000417",
                   rows,
                   notes="Glucose, HbA1c and vitamin D appear twice, once per unit system. "
                         "Both rows are real printed results. Units use the micro sign. "
                         "Potassium's flag prints as *H and Sodium's as the critical LL.")


# ==========================================================================
# 10. Labcorp legacy "DOC1" report: boxed header fields, two-digit years and
#     U+2212 minus signs where hyphens should be
# ==========================================================================

def labcorp_legacy():
    name = "labcorp_legacy_doc1"
    F, FB = "Vera", "VeraBd"
    M = "−"
    rows = [
        R("Glucose, Serum", "87", "mg/dL", f"65{M}99", 65, 99, code="01"),
        R("BUN", "21", "mg/dL", f"6{M}20", 6, 20, "H", code="01"),
        R("Creatinine, Serum", "0.92", "mg/dL", f"0.57{M}1.00", 0.57, 1.00, code="01"),
        R("Sodium, Serum", "141", "mmol/L", f"134{M}144", 134, 144, code="01"),
        R("Potassium, Serum", "4.0", "mmol/L", f"3.5{M}5.2", 3.5, 5.2, code="01"),
        R("Cholesterol, Total", "201", "mg/dL", f"100{M}199", 100, 199, "H", code="01"),
        R("Triglycerides", "88", "mg/dL", f"0{M}149", 0, 149, code="01"),
        R("HDL Cholesterol", "66", "mg/dL", ">39", 39, None, code="01"),
        R("LDL Cholesterol Calc", "117", "mg/dL", f"0{M}99", 0, 99, "H", code="01"),
        R("TSH", "0.388", "uIU/mL", f"0.450{M}4.500", 0.450, 4.500, "L", code="01"),
    ]

    def header(d, page):
        d.t(40, 36, "LabCorp", FB, 16)
        d.t(140, 30, "LabCorp Example City", F, 8)
        d.t(140, 40, "100 Sample Court", F, 8)
        d.t(140, 50, f"Example City, NC 27000{M}0000 Phone:800{M}000{M}0001", F, 8)
        d.t(420, 40, "Laboratory Corporation of America", F, 8)
        cells = [("Specimen Number", f"456{M}789{M}0123{M}0"), ("Patient ID", ""),
                 ("Control Number", ""), ("Account Number", "99990005"),
                 ("Account Phone Number", f"555{M}555{M}0100"), ("Route", "00")]
        x = 40
        for label, val in cells:
            d.t(x, 70, label, F, 6.5)
            d.t(x, 81, val, F, 8)
            x += 90
        d.box(38, 62, 536, 24)
        d.t(40, 98, "Patient Last Name", F, 6.5)
        d.t(300, 98, "Account Address", F, 6.5)
        d.t(40, 109, "EXAMPLE", F, 8)
        d.t(300, 109, "Example Internal Medicine", F, 8)
        d.t(40, 120, "Patient First Name", F, 6.5)
        d.t(160, 120, "Patient Middle Name", F, 6.5)
        d.t(300, 120, "500 Sample Parkway", F, 8)
        d.t(40, 131, "TAYLOR", F, 8)
        d.t(300, 131, "ANYTOWN NC 27000", F, 8)
        d.t(40, 144, "Age (Y/M/D)", F, 6.5)
        d.t(120, 144, "Date of Birth", F, 6.5)
        d.t(200, 144, "Sex", F, 6.5)
        d.t(240, 144, "Fasting", F, 6.5)
        d.t(40, 155, "38/04/02", F, 8)
        d.t(120, 155, "04/08/87", F, 8)
        d.t(200, 155, "F", F, 8)
        d.t(240, 155, "Y", F, 8)
        d.t(40, 170, "Date and Time Collected", F, 6.5)
        d.t(160, 170, "Date Entered", F, 6.5)
        d.t(240, 170, "Date and Time Reported", F, 6.5)
        d.t(360, 170, "Physician Name", F, 6.5)
        d.t(470, 170, "NPI", F, 6.5)
        d.t(40, 181, "06/10/25 08:30", F, 8)
        d.t(160, 181, "06/10/25", F, 8)
        d.t(240, 181, "06/11/25 06:02ET", F, 8)
        d.t(360, 181, "EXAMPLE, P", F, 8)
        d.t(40, 200, "Tests Ordered", FB, 8)
        d.t(40, 211, "Basic Metabolic Panel (5); Lipid Panel; TSH", F, 8)
        d.t(40, 230, "TESTS", FB, 8)
        d.t(250, 230, "RESULT", FB, 8)
        d.t(310, 230, "FLAG", FB, 8)
        d.t(360, 230, "UNITS", FB, 8)
        d.t(430, 230, "REFERENCE INTERVAL", FB, 8)
        d.t(550, 230, "LAB", FB, 8)
        d.line(40, 234, 572)
        return 250

    def footer(d, page):
        d.t(40, 690, "01  XA   LabCorp Example City          Dir: Example Director, MD", F, 7.5)
        d.t(40, 700, f"      100 Sample Court, Example City, NC 27000{M}0000", F, 7.5)
        d.t(40, 714, f"EXAMPLE, TAYLOR   456{M}789{M}0123{M}0   Seq # 0000", F, 7.5)
        d.t(40, 724, f"06/11/25 06:02 ET   FINAL REPORT   Page {page} of {d.total or '?'}",
            F, 7.5)
        d.t(40, 738, "This document contains private and confidential health information "
                     "protected by state and federal law.", F, 6.5)
        d.t(40, 747, f"©2004{M}25 Laboratory Corporation of America ® Holdings   "
                     "All Rights Reserved   DOC1 Ver: 1.49", F, 6.5)

    def body(d):
        d.t(40, d.y, "Basic Metabolic Panel (5)", FB, 8.5)
        d.y += 12
        for i, r in enumerate(rows):
            if i == 5:
                d.y += 4
                d.t(40, d.y, "Lipid Panel", FB, 8.5)
                d.y += 12
            if i == 9:
                d.y += 4
            d.t(48, d.y, r.name, F, 8.5)
            d.tr(280, d.y, r.vt, F, 8.5)
            if r.flag:
                d.t(310, d.y, {"H": "High", "L": "Low"}[r.flag], FB, 8.5)
            d.t(360, d.y, r.unit, F, 8.5)
            d.t(440, d.y, r.rt, F, 8.5)
            d.t(552, d.y, r.code, F, 8.5)
            d.y += 12

    Doc(name, header, footer, title="LabCorp report").run(body)
    write_expected(name, "Labcorp", "2025-06-10", "456-789-0123-0", rows,
                   notes="Ranges are printed with U+2212 MINUS SIGN, not a hyphen; "
                         "range_text keeps the printed character. Dates use two-digit years.")


FIXTURES = [quest_standard, quest_notes_layout, labcorp_v2, labcorp_v1, labcorp_ondemand,
            function_health, epic_mychart, odd_layout, mixed_units, labcorp_legacy]

if __name__ == "__main__":
    for f in FIXTURES:
        f()
        print("wrote", f.__name__)
