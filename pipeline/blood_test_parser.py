"""
Blood test PDF parser for FullDNA.
Handles various lab report formats and extracts biomarker results.
"""

import re
from pathlib import Path
from datetime import datetime
from typing import Optional
import json

# Try to import pdfplumber, fall back to PyPDF2
try:
    import pdfplumber
    PDF_LIBRARY = 'pdfplumber'
except ImportError:
    try:
        import PyPDF2
        PDF_LIBRARY = 'pypdf2'
    except ImportError:
        PDF_LIBRARY = None



# Biomarkers to ignore (not actual test results)
IGNORE_BIOMARKERS = {
    'lab no',
    'lab number',
    'patient id',
    'sample id',
    'collected',
    'reported',
    'specimen',
}


# Biomarker name normalization mapping
BIOMARKER_ALIASES = {
    # Lipids
    'hdl cholesterol': 'HDL Cholesterol',
    'hdl': 'HDL Cholesterol',
    'ldl cholesterol': 'LDL Cholesterol',
    'ldl': 'LDL Cholesterol',
    'total cholesterol': 'Total Cholesterol',
    'cholesterol': 'Total Cholesterol',
    'triglycerides': 'Triglycerides',
    'non-hdl cholesterol': 'Non-HDL Cholesterol',
    'non-hdl': 'Non-HDL Cholesterol',
    'non hdl': 'Non-HDL Cholesterol',
    'cholesterol hdl ratio': 'Cholesterol:HDL Ratio',
    'cholesterol:hdl ratio': 'Cholesterol:HDL Ratio',
    'apo b': 'Apolipoprotein B',
    'apo-b': 'Apolipoprotein B',
    'apolipoprotein b': 'Apolipoprotein B',
    'apo a': 'Apolipoprotein A',
    'apo-a': 'Apolipoprotein A',
    'apolipoprotein a': 'Apolipoprotein A',
    'apo b:a ratio': 'ApoB:ApoA Ratio',
    'lipoprotein (a)': 'Lipoprotein(a)',
    'lipoprotein a': 'Lipoprotein(a)',
    'lp(a)': 'Lipoprotein(a)',

    # Liver
    'alt': 'ALT',
    'alanine aminotransferase': 'ALT',
    'alanine transferase': 'ALT',
    'ast': 'AST',
    'aspartate transferase': 'AST',
    'aspartate aminotransferase': 'AST',
    'alp': 'ALP',
    'alkaline phosphatase': 'ALP',
    'ggt': 'GGT',
    'gamma gt': 'GGT',
    'total bilirubin': 'Bilirubin',
    'bilirubin': 'Bilirubin',
    'albumin': 'Albumin',
    'globulin': 'Globulin',
    'total protein': 'Total Protein',

    # Kidney
    'creatinine': 'Creatinine',
    'urea': 'Urea',
    'egfr': 'eGFR',
    'egfr (ckd-epi)': 'eGFR',
    'uric acid': 'Uric Acid',

    # Iron
    'ferritin': 'Ferritin',
    'iron': 'Iron',
    'tibc': 'TIBC',
    't.i.b.c': 'TIBC',
    'uibc': 'UIBC',
    'transferrin saturation': 'Transferrin Saturation',

    # Thyroid
    'tsh': 'TSH',
    'thyroid stimulating hormone': 'TSH',
    'free t4': 'Free T4',
    'free thyroxine': 'Free T4',
    'free t3': 'Free T3',

    # Vitamins
    'vitamin d': 'Vitamin D',
    '25 oh vitamin d': 'Vitamin D',
    'vitamin b12': 'Vitamin B12',
    'vitamin b12 (active)': 'Vitamin B12 (Active)',
    'active b12': 'Vitamin B12 (Active)',
    'folate': 'Folate',
    'red cell folate': 'Red Cell Folate',

    # Hormones
    'testosterone': 'Testosterone',
    'free testosterone': 'Free Testosterone',
    'shbg': 'SHBG',
    'sex hormone binding glob': 'SHBG',
    'sex hormone binding globulin': 'SHBG',

    # General Chemistry
    'hba1c': 'HbA1c',
    'haemoglobin a1c': 'HbA1c',
    'hba1c (mmol/mol)': 'HbA1c',
    'hscrp': 'hs-CRP',
    'high sensitivity crp': 'hs-CRP',
    'c reactive protein': 'CRP',
    'crp': 'CRP',
    'creatinine kinase': 'Creatine Kinase',
    'creatine kinase': 'Creatine Kinase',
    'ck': 'Creatine Kinase',
    'magnesium': 'Magnesium',
    'copper': 'Copper',
    'zinc': 'Zinc',
    'serum zinc': 'Zinc',
    'calcium': 'Calcium',
    'corrected calcium': 'Calcium (Corrected)',
    'phosphate': 'Phosphate',
    'sodium': 'Sodium',
    'potassium': 'Potassium',
    'chloride': 'Chloride',
    'bicarbonate': 'Bicarbonate',
    'random blood glucose (fl)': 'Glucose (Random)',

    # Haematology
    'haemoglobin': 'Haemoglobin',
    'haemoglobin (g/l)': 'Haemoglobin',
    'hct': 'Haematocrit',
    'red cell count': 'Red Cell Count',
    'mcv': 'MCV',
    'mch': 'MCH',
    'mchc': 'MCHC',
    'mchc (g/l)': 'MCHC',
    'rdw': 'RDW',
    'platelet count': 'Platelets',
    'mpv': 'MPV',
    'white cell count': 'White Cell Count',
    'neutrophils': 'Neutrophils',
    'lymphocytes': 'Lymphocytes',
    'monocytes': 'Monocytes',
    'eosinophils': 'Eosinophils',
    'basophils': 'Basophils',
    'esr': 'ESR',

    # Other
    'psa': 'PSA',
    'prostate specific ag(total)': 'PSA',
    'lp pla2 - cardiac marker': 'Lp-PLA2',
}

# Category mapping
BIOMARKER_CATEGORIES = {
    'HDL Cholesterol': 'Lipids',
    'LDL Cholesterol': 'Lipids',
    'Total Cholesterol': 'Lipids',
    'Triglycerides': 'Lipids',
    'Non-HDL Cholesterol': 'Lipids',
    'Cholesterol:HDL Ratio': 'Lipids',
    'Apolipoprotein B': 'Lipids',
    'Apolipoprotein A': 'Lipids',
    'ApoB:ApoA Ratio': 'Lipids',
    'Lipoprotein(a)': 'Lipids',

    'ALT': 'Liver',
    'AST': 'Liver',
    'ALP': 'Liver',
    'GGT': 'Liver',
    'Bilirubin': 'Liver',
    'Albumin': 'Liver',
    'Globulin': 'Liver',
    'Total Protein': 'Liver',

    'Creatinine': 'Kidney',
    'Urea': 'Kidney',
    'eGFR': 'Kidney',
    'Uric Acid': 'Kidney',

    'Ferritin': 'Vitamins & Minerals',
    'Iron': 'Vitamins & Minerals',
    'TIBC': 'Vitamins & Minerals',
    'UIBC': 'Vitamins & Minerals',
    'Transferrin Saturation': 'Vitamins & Minerals',

    'TSH': 'Thyroid',
    'Free T4': 'Thyroid',
    'Free T3': 'Thyroid',

    'Vitamin D': 'Vitamins & Minerals',
    'Vitamin B12 (Active)': 'Vitamins & Minerals',
    'Folate': 'Vitamins & Minerals',
    'Red Cell Folate': 'Vitamins & Minerals',

    'Testosterone': 'Hormones',
    'Free Testosterone': 'Hormones',
    'SHBG': 'Hormones',
    'PSA': 'Hormones',

    'HbA1c': 'Metabolic',
    'Glucose (Random)': 'Metabolic',
    'hs-CRP': 'Inflammation',
    'CRP': 'Inflammation',
    'ESR': 'Inflammation',

    'Creatine Kinase': 'Muscle',
    'Lp-PLA2': 'Cardiac',

    'Magnesium': 'Vitamins & Minerals',
    'Copper': 'Vitamins & Minerals',
    'Zinc': 'Vitamins & Minerals',
    'Calcium': 'Vitamins & Minerals',
    'Calcium (Corrected)': 'Vitamins & Minerals',
    'Phosphate': 'Vitamins & Minerals',
    'Sodium': 'Electrolytes',
    'Potassium': 'Electrolytes',
    'Chloride': 'Electrolytes',
    'Bicarbonate': 'Electrolytes',

    'Haemoglobin': 'Haematology',
    'Haematocrit': 'Haematology',
    'Red Cell Count': 'Haematology',
    'MCV': 'Haematology',
    'MCH': 'Haematology',
    'MCHC': 'Haematology',
    'RDW': 'Haematology',
    'Platelets': 'Haematology',
    'MPV': 'Haematology',
    'White Cell Count': 'Haematology',
    'Neutrophils': 'Haematology',
    'Lymphocytes': 'Haematology',
    'Monocytes': 'Haematology',
    'Eosinophils': 'Haematology',
    'Basophils': 'Haematology',
}


def normalize_biomarker_name(name: str) -> Optional[str]:
    """Normalize biomarker name to standard form. Returns None if should be ignored."""
    # Clean up the name
    clean = name.lower().strip().rstrip(':')
    # Check if this should be ignored
    if clean in IGNORE_BIOMARKERS:
        return None
    # Look up in aliases
    if clean in BIOMARKER_ALIASES:
        return BIOMARKER_ALIASES[clean]
    # Title case if not found
    return name.strip().rstrip(':')


def get_category(biomarker_name: str) -> str:
    """Get category for a biomarker."""
    return BIOMARKER_CATEGORIES.get(biomarker_name, 'Other')


# ---------------------------------------------------------------------------
# Numbers, ranges, values and dates
#
# Everything below is written to run in linear time on hostile input. A PDF is
# untrusted, and one 32 KB line once took 11 s through a regex whose name group
# and range group could both swallow whitespace. So: no line longer than
# _MAX_LINE is looked at, the row parsers work on whitespace tokens rather
# than on one regex with overlapping quantifiers, and the regexes that remain
# have no two adjacent groups that can match the same characters.
# ---------------------------------------------------------------------------

# Longer than any real result row (the longest in the corpus is about 70
# characters); a line past this is a paragraph, a barcode or an attack.
_MAX_LINE = 300

_NUM = r'(?:\d+(?:\.\d+)?|\.\d+)'
# Every dash a PDF has been seen to use in a range: hyphen, the U+2010..U+2015
# family (Alderley's en dash) and U+2212 MINUS SIGN (Labcorp DOC1).
_DASHES = '-‐‑‒–—―−'
_DASH_TABLE = str.maketrans({c: '-' for c in _DASHES})

_RANGE_LT = re.compile(r'(?:<\s*=|<\s*or\s*=|≤|<)\s*(' + _NUM + ')', re.I)
_RANGE_GT = re.compile(r'(?:>\s*=|>\s*or\s*=|≥|>)\s*(' + _NUM + ')', re.I)
_RANGE_BETWEEN = re.compile('(' + _NUM + r')\s*-\s*(' + _NUM + ')')
_RANGE_UP_TO = re.compile(r'up to\s*(' + _NUM + ')', re.I)

# A whole reference-range text, for finding where one starts or ends in a row.
_RANGE_FULL = re.compile(
    r'(?:(?:[<>]\s*(?:or\s*)?=?|[≤≥])\s*' + _NUM
    + '|' + _NUM + r'\s*[' + _DASHES + r']\s*' + _NUM
    + r'|not\s+estab\.?)', re.I)

# A result as a table prints it: 92, 1.02, <0.5, >2000, >=60.
_VALUE_TOKEN = re.compile(r'(?:[<>]=?|[≤≥])?' + _NUM)


def _float(s: str) -> Optional[float]:
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def range_comparator(range_text: Optional[str]) -> Optional[str]:
    """The comparator a one-sided range was printed with: '<', '<=', '>' or
    '>=', or None for a two-sided range, "Up to 5", or text with no bound.
    "<= 5", "< OR = 5" and "≤ 5" are '<='; "< 5" is '<' (HUD-134)."""
    if not range_text:
        return None
    s = range_text.strip().translate(_DASH_TABLE)
    if _RANGE_LT.match(s):
        return '<=' if re.match(r'(?:<\s*=|<\s*or\s*=|≤)', s, re.I) else '<'
    if _RANGE_GT.match(s):
        return '>=' if re.match(r'(?:>\s*=|>\s*or\s*=|≥)', s, re.I) else '>'
    return None


def parse_range(range_text: str) -> tuple[Optional[float], Optional[float], str]:
    """
    Parse a range string into (low, high, original_text).
    Handles formats like:
    - "130 - 170", "39 – 308" (en dash), "65−99" (minus sign)
    - "< 5.0", "<= 5.0", "< OR = 18.4", "≤ 18.4"
    - "> 1.20", ">= 60", "> OR = 40", "≥ 40"
    - "Up to 5"
    Anything else ("Not Estab.", a stray ".") is kept as text with no bounds;
    it never raises.
    """
    if not range_text:
        return None, None, ''

    range_text = range_text.strip()
    s = range_text.translate(_DASH_TABLE)

    match = _RANGE_LT.match(s)
    if match:
        return None, _float(match.group(1)), range_text

    match = _RANGE_GT.match(s)
    if match:
        return _float(match.group(1)), None, range_text

    match = _RANGE_BETWEEN.match(s)
    if match:
        return _float(match.group(1)), _float(match.group(2)), range_text

    match = _RANGE_UP_TO.match(s)
    if match:
        return None, _float(match.group(1)), range_text

    return None, None, range_text


# SI units for common biomarkers, used to recover a real unit when a UK
# parser mis-captures a reference-range number into the unit field (#67).
# Keys are the parser's normalized biomarker names (see BIOMARKER_ALIASES).
#
# Only the UK layouts (Alderley, Dr Martin) may use this, because their unit
# system is known to be SI. Anywhere else a missing unit stays None: a US
# "BUN 15" or "Vitamin D 30" with no printed unit filled in as mmol/L or
# nmol/L would be stored on the wrong scale, and the registry
# (resolve_rule_rows) can only refuse a unit it can see is missing.
CANONICAL_UNITS = {
    'RDW': '%', 'Haematocrit': 'L/L', 'MCV': 'fL', 'MCH': 'pg', 'MCHC': 'g/L',
    'Albumin': 'g/L', 'Creatinine': 'umol/L', 'ALP': 'U/L', 'ALT': 'U/L',
    'hs-CRP': 'mg/L', 'CRP': 'mg/L', 'Glucose (Random)': 'mmol/L',
    'White Cell Count': 'x10^9/L', 'Haemoglobin': 'g/L',
}

# A real unit is never purely a number / range fragment.
_NUMERIC_UNIT = re.compile(r'^[\d.,<>\-\s]+$')

# What a lab may write in the interpretation column. Anything not listed here
# means the row is silently dropped, so the list is deliberately generous —
# a verdict word nobody anticipated should cost the flag, never the result.
_INTERPRETATION_FLAGS = {
    'high': 'H', 'low': 'L', 'normal': None, 'optimal': None,
    'supra-optimal': 'H', 'supraoptimal': 'H', 'above optimal': 'H',
    'sub-optimal': 'L', 'suboptimal': 'L', 'below optimal': 'L',
    'borderline': None, 'abnormal': 'H', 'in range': None,
    'out of range': 'H', 'satisfactory': None,
}
_INTERPRETATION_KEYS = sorted(_INTERPRETATION_FLAGS, key=len, reverse=True)


def clean_unit(unit: Optional[str], biomarker_name: Optional[str],
               si_report: bool = False) -> Optional[str]:
    """Reject mis-captured reference values in the unit field. A unit that is
    numeric-only (e.g. "11.5", actually a reference-range bound) or missing is
    None, so the row reads as unit-unknown. Only when si_report is set (a UK
    layout, known to be SI) is it filled from CANONICAL_UNITS."""
    if unit:
        u = unit.strip()
        if u and not _NUMERIC_UNIT.match(u):
            return _normalize_unit(u)
    return CANONICAL_UNITS.get(biomarker_name) if si_report else None


def parse_value(value_text: str) -> tuple[Optional[float], str]:
    """Parse a value string into (numeric_value, original_text).

    "<0.5" reads as 0.5 and ">2000" as 2000: the bound is the number a person
    reads off the page, and value_text keeps the sign. Text ("Non Reactive",
    "SEE NOTE:") and junk ("<.", ".") read as None; this never raises."""
    if not value_text:
        return None, ''

    value_text = value_text.strip()

    # Handle special values
    if value_text.upper() in ('INS', 'N/A', '-', 'INSUFFICIENT'):
        return None, value_text

    # Handle "< X", "> X", "<= X", "≥ X"
    match = re.match(r'(?:[<>]=?|[≤≥])\s*(' + _NUM + ')', value_text)
    if match:
        return _float(match.group(1)), value_text

    # Handle percentage with count (e.g., "60.6% 4.00")
    match = re.match('(' + _NUM + r')%\s+(' + _NUM + ')', value_text)
    if match:
        return _float(match.group(2)), value_text  # Return the absolute count

    # A leading number, ignoring trailing characters like "H" or "L"
    match = re.match(_NUM, value_text)
    if match:
        return _float(match.group(0)), value_text

    return None, value_text


_DAY_FIRST_FORMATS = ('%d/%m/%Y', '%Y-%m-%d', '%d/%m/%Y %H:%M')
_MONTH_FIRST_FORMATS = ('%m/%d/%Y', '%m/%d/%y', '%Y-%m-%d', '%m/%d/%Y %H:%M',
                        '%b %d, %Y', '%B %d, %Y', '%b. %d, %Y')


def parse_date(date_str: str, month_first: bool = False) -> Optional[datetime]:
    """Parse a report date. UK layouts are day-first (the default); US layouts
    pass month_first=True, where 08/12/2025 is August 12 and 06/10/25 is
    June 10, 2025. Returns None rather than guessing."""
    if not date_str:
        return None
    formats = _MONTH_FIRST_FORMATS if month_first else _DAY_FIRST_FORMATS
    for fmt in formats:
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            continue
    return None


_SLASH_DATE = re.compile(r'(?<!\d)(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})(?!\d)')


def _infer_month_first(text: str) -> Optional[bool]:
    """For a layout we don't know: is 04/06/2026 April 6 or June 4?

    Only an unambiguous date on the same page can say. A first field over 12
    (22/04/1969) means day-first; a second field over 12 (04/22/1969) means
    month-first. No such date, or both kinds, is None: the caller then has no
    date, and the upload's own date logic takes over."""
    day_first = month_first = False
    for m in _SLASH_DATE.finditer(text):
        a, b = int(m.group(1)), int(m.group(2))
        if a > 12 and 1 <= b <= 12:
            day_first = True
        elif b > 12 and 1 <= a <= 12:
            month_first = True
    if day_first == month_first:
        return None
    return month_first


def extract_text_from_pdf(pdf_path: Path) -> str:
    """Extract text from PDF file."""
    if PDF_LIBRARY == 'pdfplumber':
        with pdfplumber.open(pdf_path) as pdf:
            text = '\n'.join(page.extract_text() or '' for page in pdf.pages)
        return text
    elif PDF_LIBRARY == 'pypdf2':
        with open(pdf_path, 'rb') as f:
            reader = PyPDF2.PdfReader(f)
            text = '\n'.join(page.extract_text() or '' for page in reader.pages)
        return text
    else:
        raise ImportError("No PDF library available. Install pdfplumber or PyPDF2.")


def _lines(text: str) -> list[str]:
    """The text's lines, stripped, with anything too long to be a result row
    replaced by an empty line (so line positions still line up)."""
    return [ln.strip() if len(ln) <= _MAX_LINE else '' for ln in text.split('\n')]


# ---------------------------------------------------------------------------
# UK layouts: Alderley Lighthouse Labs and Dr Martin
# ---------------------------------------------------------------------------

_ALDERLEY_P1 = re.compile(r'^([A-Za-z][A-Za-z0-9\s\(\)]+):\s+([\d.<>INS]+)\s+(\S+)\s+(.+)$')
_ALDERLEY_P2 = re.compile(r'^([A-Za-z][A-Za-z0-9\s\(\)]+):\s+([\d.<>INS]+)\s+(\S+)$')
_TOKEN = re.compile(r'\S+')
_P3_NAME_CHAR = re.compile(r'[A-Za-z0-9\s():/-]*')
_P3_VALUE = re.compile(r'[\d.<>INS]+')
_P3_RANGE = re.compile(r'[\d.<>‐-―-]+')
_DM_NAME_CHAR = re.compile(r'[A-Za-z0-9\s()/-]*')
_DM_VALUE = re.compile(r'[\d.<>]+')
_DM_RANGE = re.compile(r'[\d.<>-]+')


def _split_interpretation(s: str):
    """Alderley's newer rows end in a verdict ("Optimal", "Out of Range").
    Returns (body, verdict) or None. Longest verdict first, as the regex this
    replaced tried them."""
    low = s.lower()
    for key in _INTERPRETATION_KEYS:
        if low.endswith(key) and len(s) > len(key) and s[-len(key) - 1].isspace():
            return s[:-len(key)].rstrip(), s[-len(key):]
    return None


def _match_interpretation_row(line: str):
    """"HDL Cholesterol 1.91 mmol/L > 1.1 Optimal" ->
    (name, value, unit, range, verdict), or None.

    The same rows the old regex
        ^(name+?)\\s+(value)\\s+(\\S+)\\s+(range chars incl. spaces)\\s+VERDICT$
    matched, found by tokens: the shortest name for which the rest is one
    value token, one unit token and a run of range tokens. That regex let the
    lazy name and the range both take whitespace, which is cubic on a long
    line; this is linear."""
    s = line.strip()
    split = _split_interpretation(s)
    if not split:
        return None
    body, verdict = split
    toks = [(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(body)]
    n = len(toks)
    if n < 4 or not re.match('[A-Za-z]', body):
        return None
    # range_ok[i]: tokens i..n-1 are all range characters.
    range_ok = [False] * (n + 1)
    range_ok[n] = True
    for i in range(n - 1, -1, -1):
        range_ok[i] = range_ok[i + 1] and bool(_P3_RANGE.fullmatch(toks[i][0]))
    for j in range(1, n - 2):
        if not _P3_NAME_CHAR.fullmatch(toks[j - 1][0]):
            return None  # every longer name contains this token too
        name = body[:toks[j - 1][2]]
        if len(name) < 2:
            continue
        if _P3_VALUE.fullmatch(toks[j][0]) and range_ok[j + 2]:
            return name, toks[j][0], toks[j + 1][0], body[toks[j + 2][1]:], verdict
    return None


def _match_dr_martin_row(line: str):
    """"FERRITIN 85 ug/L 30 - 400 H" -> (name, value, unit, range, flag|None).

    Token-based equivalent of
        ^([A-Z0-9][A-Za-z0-9\\s\\(\\)/-]+?)\\s+([\\d.<>]+)\\s+(\\S+)\\s+([\\d.<>\\s-]+)\\s*([HL])?$
    which was polynomial on a long line for the same reason as above."""
    s = line.strip()
    toks = [(m.group(), m.start(), m.end()) for m in _TOKEN.finditer(s)]
    n = len(toks)
    if n < 4 or not re.match(r'[A-Z0-9]', s):
        return None
    last = toks[-1][0]
    if last in ('H', 'L'):
        flag, range_end_tok, range_end = last, n - 2, toks[n - 2][2]
    elif len(last) > 1 and last[-1] in 'HL' and _DM_RANGE.fullmatch(last[:-1]):
        flag, range_end_tok, range_end = last[-1], n - 1, toks[-1][2] - 1
    else:
        flag, range_end_tok, range_end = None, n - 1, toks[-1][2]
    # range_ok[i]: tokens i..range_end_tok are range characters (the last one
    # trimmed of an attached flag).
    range_ok = [False] * (n + 1)
    ok = True
    for i in range(range_end_tok, -1, -1):
        t = toks[i][0] if not (i == range_end_tok and range_end < toks[i][2]) else toks[i][0][:-1]
        ok = ok and bool(_DM_RANGE.fullmatch(t))
        range_ok[i] = ok
    for j in range(1, range_end_tok - 1):
        if not _DM_NAME_CHAR.fullmatch(toks[j - 1][0]):
            return None
        name = s[:toks[j - 1][2]]
        if len(name) < 2:
            continue
        if _DM_VALUE.fullmatch(toks[j][0]) and range_ok[j + 2]:
            return name, toks[j][0], toks[j + 1][0], s[toks[j + 2][1]:range_end], flag
    return None


def _uk_row(name, value, unit, range_text, flag, si_report=True):
    std_name = normalize_biomarker_name(name)
    if not std_name:  # Skip ignored biomarkers
        return None
    value_num, value_txt = parse_value(value)
    if range_text is None:
        range_low = range_high = range_orig = None
    else:
        range_low, range_high, range_orig = parse_range(range_text.strip())
    return {
        'name': std_name,
        'category': get_category(std_name),
        'value': value_num,
        'value_text': value_txt,
        'unit': clean_unit(unit, std_name, si_report),
        'range_low': range_low,
        'range_high': range_high,
        'range_text': range_orig,
        'flag': flag,
        'critical': False,  # these layouts print H or L only
    }


def _parse_alderley_rows(text: str, cov=None, si_report: bool = True) -> list:
    """Rows in Alderley's two layouts; also the last resort for a layout
    nothing else recognizes, which passes si_report=False: its unit system is
    unknown, so a missing unit is not filled in."""
    biomarkers = []
    cov = cov if cov is not None else _Coverage(allow_colon=True)
    for line in _lines(text):
        # Skip header lines
        if any(x in line for x in ['BioMarker', 'Value', 'Units', 'Range', 'Blood Science Report']):
            continue

        # Pattern for "Name: Value Units Range" (older format)
        match = _ALDERLEY_P1.match(line)
        if match:
            row = _uk_row(*match.groups(), None, si_report)
            if row:
                biomarkers.append(row)
            continue

        # Pattern for "Name: Value Units" without range (some biomarkers don't have ranges)
        match = _ALDERLEY_P2.match(line)
        if match:
            row = _uk_row(*match.groups(), None, None, si_report)
            if row:
                biomarkers.append(row)
            continue

        # The newer format with an interpretation column:
        #   "HDL Cholesterol 1.91 mmol/L > 1.1 Optimal"
        #   "Creatine Kinase 310 U/L 39 - 308 High"   (that dash is an EN DASH)
        #
        # Two bugs here once, and they compounded. The verdict vocabulary was
        # (Normal|High|Low); Alderley writes Optimal and Supra-Optimal, so
        # every in-range row failed to match and only abnormal ones imported —
        # 5 rows out of 40, all flagged, which reads like a report of
        # everything wrong rather than a broken parse. And the range charset
        # took an ASCII hyphen while the PDF uses an en dash, so "39 - 308"
        # could not match as a range; the engine backtracked and the lazy name
        # group swallowed the value and unit instead, storing "Creatine Kinase
        # 310 U/L" as a biomarker name with 39 as its value.
        match = _match_interpretation_row(line)
        if match:
            name, value, unit, range_text, interp = match
            row = _uk_row(name, value, unit, range_text,
                          _INTERPRETATION_FLAGS.get(interp.strip().lower()), si_report)
            if row:
                biomarkers.append(row)
            continue
        cov.missed(line)
    return biomarkers


def _labeled_date(text: str, month_first: Optional[bool]):
    # The date label varies by layout: "Collected:" on the older reports,
    # "Received:" on these. Without a match the upload datestamps the report
    # with today, which is how a panel drawn on the 11th landed as the 15th.
    if month_first is None:
        return None
    for label in ('Collected', 'Received', 'Reported', 'Sample Date'):
        m = re.search(label + r':\s*(\d{1,2}/\d{1,2}/\d{4})', text)
        if m:
            return parse_date(m.group(1), month_first=month_first)
    return None


def parse_alderley_format(text: str, pdf_path: Path) -> dict:
    """Parse Alderley Lighthouse Labs format."""
    results = {
        'lab_name': 'Alderley Lighthouse Labs',
        'layout': 'alderley',
        'test_date': None,
        'lab_no': None,
        'biomarkers': []
    }

    for label in ('Collected', 'Received', 'Reported', 'Sample Date'):
        m = re.search(label + r':\s*(\d{2}/\d{2}/\d{4})', text)
        if m:
            results['test_date'] = parse_date(m.group(1))
            break

    # Extract lab number
    lab_match = re.search(r'Lab No:\s*(\d+)', text)
    if lab_match:
        results['lab_no'] = lab_match.group(1)

    cov = _Coverage(allow_colon=True)
    results['biomarkers'] = _parse_alderley_rows(text, cov)
    return cov.into(results)


def parse_dr_martin_format(text: str, pdf_path: Path) -> dict:
    """Parse Dr Martin / general lab format."""
    results = {
        'lab_name': 'Dr Martin',
        'layout': 'dr_martin',
        'test_date': None,
        'lab_no': None,
        'biomarkers': []
    }

    # Extract date - "Sample taken:"
    date_match = re.search(r'Sample taken:\s*(\d{2}/\d{2}/\d{4})', text)
    if date_match:
        results['test_date'] = parse_date(date_match.group(1))

    # Extract patient ID as lab number
    lab_match = re.search(r'Patient ID:\s*(\S+)', text)
    if lab_match:
        results['lab_no'] = lab_match.group(1)

    # Parse lines - format: "NAME Value Units Range [H/L]"
    cov = _Coverage()
    for line in _lines(text):
        # Skip headers and empty lines
        if not line or any(x in line for x in ['Name', 'Value', 'Units', 'Std. range', 'HAEMATOLOGY', 'BIOCHEMISTRY', 'ENDOCRINOLOGY']):
            continue

        # Names may start with digits (e.g., "25 OH Vitamin D") or letters
        match = _match_dr_martin_row(line)
        if match:
            row = _uk_row(*match)
            if row:
                results['biomarkers'].append(row)
        else:
            cov.missed(line)

    return cov.into(results)


def parse_unknown_format(text: str, pdf_path: Optional[Path] = None) -> dict:
    """A layout no rule recognizes.

    This used to be the Alderley parser under Alderley's name, so every
    unrecognized PDF — every Quest and Labcorp report — was stored as
    "Alderley Lighthouse Labs" with day-first dates. Now the lab is unknown
    (None), the date is read only when the page says unambiguously which way
    round its dates go, and the rows are whatever the generic line patterns
    find. Usually that is few or none, which is the point: the upload's AI
    reader takes over."""
    cov = _Coverage(allow_colon=True)
    return cov.into({
        'lab_name': None,
        'layout': 'unknown',
        'test_date': _labeled_date(text, _infer_month_first(text)),
        'lab_no': None,
        'biomarkers': _parse_alderley_rows(text, cov, si_report=False),
    })


# ---------------------------------------------------------------------------
# US layouts (HUD-28): Quest, Labcorp (v2.00, v1.00, DOC1), Function Health,
# Epic MyChart, and a generic "Test Result Flag Units Reference Interval"
# table. The corpus and its traps are in pipeline/fixtures/blood/README.md.
#
# US rows keep the name exactly as printed. The upload resolves it to a
# canonical analyte through backend/services/biomarker_registry.py, which is
# the single source for names, and keeps the printed name beside it.
# ---------------------------------------------------------------------------

# Every token a US lab has been seen to print in the flag slot, upper-cased,
# and the direction it means. Critical and panic values are the rows a reader
# most needs, and they were the ones that vanished: anything not listed here
# was taken for the unit, the unit check failed and the row was dropped. So
# the list is generous, and a token nobody anticipated costs the flag, never
# the row (see _drop_unknown_flag). No direction given means A.
_FLAG_WORDS = {
    'H': 'H', 'L': 'L', 'A': 'A',
    'HH': 'H', 'LL': 'L', 'AA': 'A', 'CH': 'H', 'CL': 'L',
    '(H)': 'H', '(L)': 'L', '(A)': 'A', '(HH)': 'H', '(LL)': 'L',
    '*H': 'H', '*L': 'L', '*A': 'A', 'H*': 'H', 'L*': 'L', '*HH': 'H', '*LL': 'L',
    'HIGH': 'H', 'LOW': 'L', 'ABNORMAL': 'A', 'ABN': 'A',
    'ALERT': 'A', 'CRITICAL': 'A', 'CRIT': 'A', 'PANIC': 'A',
}
# The tokens that say the lab called the result critical (a panic value), not
# just outside the range (HUD-95). The direction above is kept; this is the
# part of the flag that H and L alone lose. Not ALERT, '*H' or ABNORMAL: those
# are what some labs print for any out-of-range result.
_CRITICAL_WORDS = frozenset({'HH', 'LL', 'AA', 'CH', 'CL', '(HH)', '(LL)', '*HH', '*LL',
                             'CRITICAL', 'CRIT', 'PANIC'})
_CRITICAL_PREFIXES = frozenset({'CRITICAL', 'CRIT', 'PANIC'})


class _Flag(str):
    """A flag's direction ('H', 'L' or 'A'), equal to the plain string, that
    also remembers whether the lab marked it critical. _us_row splits the two
    into the row's 'flag' and 'critical'."""
    critical = False

    def __new__(cls, direction: str, critical: bool = False):
        f = super().__new__(cls, direction)
        f.critical = bool(critical)
        return f


def _word_flag(tok: str) -> '_Flag':
    up = tok.upper()
    return _Flag(_FLAG_WORDS[up], up in _CRITICAL_WORDS)


def _flag_parts(flag) -> tuple:
    """(direction or None, critical) for whatever a layout parser read."""
    if flag is None:
        return None, False
    return str(flag), bool(getattr(flag, 'critical', False))


# Two-token flags: "Critical High", "Panic Low", "Alert High".
_FLAG_PAIRS = {(a, b): _Flag(d, a in _CRITICAL_PREFIXES)
               for a in ('CRITICAL', 'CRIT', 'PANIC', 'ALERT')
               for b, d in (('HIGH', 'H'), ('LOW', 'L'), ('H', 'H'), ('L', 'L'))}
# A token that sits where a flag goes and has a flag's shape, though it is
# none we know ("CRH", "(HX)"). Never digits, so never a value or a range.
_FLAGISH = re.compile(r'[A-Za-z*()!]{1,12}')
_NAME_FORBIDDEN = set('<>=:;?!*^≤≥#@')
_UNIT_TOKEN = re.compile(r'(?=[^\s]*[A-Za-z%µμ])[\w/^.%µμ*()\-{}]{1,20}')
_UNIT_MULTI = re.compile(r'%\s+(?:of|by)\s+[A-Za-z]+(?:\s+[A-Za-z]+)?|mL/min/1\.73\s*m2', re.I)
# Quest's performing-site code ends the row: letter-digit ("Z4M") or letters
# only ("EN", "EZ", "TP", "AMD"). It is told from a unit or a flag in the same
# position by _quest_site_code.
_LAB_CODE = re.compile(r'[A-Z]{1,3}\d[A-Z0-9]{0,3}|(?=[A-Z0-9]*[A-Z])[A-Z0-9]{2,4}')
# Units some labs print in capitals, which a site code must never be taken for.
_UPPER_UNITS = {'IU', 'MIU', 'UIU', 'PG', 'FL', 'NG', 'MG', 'ML', 'DL', 'GM', 'KG',
                'MM', 'CM', 'MMOL', 'UMOL', 'NMOL', 'PMOL', 'MEQ', 'EU', 'AU', 'RU',
                'KU', 'INR', 'PCT', 'SEC', 'SECS', 'MIN', 'HR', 'HRS', 'CELL', 'OSM',
                'MOSM', 'KIU', 'TITER', 'S/CO', 'RATE'}
_US_DATE_TOKEN = re.compile(r'\d{1,2}/\d{1,2}/(?:\d{2}|\d{4})')
_TWO_DIGITS = re.compile(r'\d{2}')


def _flag_suffix(toks: list, min_len: int = 1):
    """(flag, n) for a flag ending toks ("... Critical Low", "... * HIGH",
    "... HH"), n being how many tokens it takes; (None, 0) when there is
    none. Single-letter flags count only when min_len is 1."""
    if len(toks) >= 2:
        pair = (toks[-2].upper(), toks[-1].upper())
        if pair in _FLAG_PAIRS:
            return _FLAG_PAIRS[pair], 2
    if toks and len(toks[-1]) >= min_len and toks[-1].upper() in _FLAG_WORDS:
        n = 2 if len(toks) >= 2 and toks[-2] == '*' else 1
        return _word_flag(toks[-1]), n
    return None, 0


def _flag_prefix(toks: list):
    """(flag, n) for a flag starting toks ("HH 3.5-5.3 ...", "Critical High ...")."""
    if len(toks) >= 2 and (toks[0].upper(), toks[1].upper()) in _FLAG_PAIRS:
        return _FLAG_PAIRS[(toks[0].upper(), toks[1].upper())], 2
    if toks and toks[0] == '*' and len(toks) >= 2 and toks[1].upper() in _FLAG_WORDS:
        return _word_flag(toks[1]), 2
    if toks and toks[0].upper() in _FLAG_WORDS:
        return _word_flag(toks[0]), 1
    return None, 0


def _drop_unknown_flag(toks: list) -> None:
    """Right-to-left parsers: when the token after the value is no value and
    no known flag but has a flag's shape, it is a flag we don't know. Drop it
    (losing the flag) so the row itself survives."""
    if len(toks) >= 3 and _is_value(toks[-2]) and _FLAGISH.fullmatch(toks[-1]) \
            and not _is_value(toks[-1]):
        toks.pop()


def _quest_site_code(tok: str) -> bool:
    return bool(_LAB_CODE.fullmatch(tok)) and tok not in _FLAG_WORDS \
        and tok not in _UPPER_UNITS


# --- Coverage: the result lines a layout parser could not read ---------------
#
# A parser that reads 20 rows of a 43-row report and says nothing looks like
# success: every row it returns is right. So each layout parser also counts
# the lines inside its results section that look like a result and that it
# did not parse, and the upload sends a report with too many of them to the
# AI reader. "Look like a result" is deliberately narrow, so that comments,
# notes and the known non-result tables (pipeline/fixtures/blood/README.md)
# are not counted: a test-like name, then a numeric token, then at most a
# row's worth of unit, range, flag and code, with no sentence words.

_SENTENCE_WORDS = {'the', 'a', 'an', 'to', 'for', 'with', 'is', 'are', 'was', 'were',
                   'be', 'been', 'has', 'have', 'than', 'and', 'or', 'if', 'as', 'at',
                   'in', 'on', 'this', 'that', 'you', 'your', 'please', 'should', 'may',
                   'not', 'less', 'more', 'between', 'within', 'which', 'who'}
# Names of tier and risk-table lines ("High >3.00", "Avg.Risk 5.0 4.4"), and
# of Function's grouping headings ("Out of Range 8", "Other 3").
_TIER_NAMES = re.compile(
    r'(?:low|average|avg\.?\s*risk|high|moderate|optimal|borderline|normal|elevated|'
    r'desirable|deficiency|deficient|insufficiency|insufficient|sufficiency|sufficient|'
    r'toxic(?:ity)?|very high|very low|out of range|in range|other|see note)', re.I)
_MAX_TAIL = 9


def _looks_like_result(line: str, code_after_name: bool = False,
                       allow_colon: bool = False) -> bool:
    toks = line.split()
    j = next((i for i, t in enumerate(toks) if _is_value(t)), None)
    if not j:
        return False
    name_toks = toks[:j]
    if code_after_name and _TWO_DIGITS.fullmatch(toks[j]) and j + 1 < len(toks):
        # Labcorp's superscript lab code: the result is the next token, and a
        # text result ("01 Non Reactive Non Reactive", no number after the
        # code) is not a numeric row.
        if _is_value(toks[j + 1]):
            j += 1
        elif toks[j + 1][0].isalpha() and not any(re.search(r'\d', t) for t in toks[j + 1:]):
            return False
    if allow_colon and name_toks and name_toks[-1].endswith(':'):
        name_toks = name_toks[:-1] + [name_toks[-1][:-1]]
        if not name_toks[-1]:
            name_toks = name_toks[:-1]
    tail = toks[j + 1:]
    if not tail or len(tail) > _MAX_TAIL or not _plausible_name(name_toks):
        return False
    if _TIER_NAMES.fullmatch(' '.join(name_toks)):
        return False
    words = name_toks + tail
    if any(t in _SENTENCE_WORDS for t in words):
        return False
    end = line.rstrip()
    if end.endswith('Not Estab.'):  # Labcorp's "no range", not a full stop
        end = end[:-len('Not Estab.')].rstrip()
    return not end.endswith(('.', ';', ','))


def _shape(line: str) -> str:
    """A line with every letter and digit replaced: what kind of line failed,
    for a log, with no name and no value in it."""
    out = []
    for c in line[:60]:
        if c.isdigit():
            out.append('9')
        elif c.isalpha():
            out.append('A' if c.isupper() else 'a')
        else:
            out.append(c)
    return ''.join(out)


class _Coverage:
    def __init__(self, **kw):
        self.kw = kw
        self.count = 0
        self.samples = []

    def missed(self, line: str) -> None:
        """Called with a line the parser looked at and did not read."""
        if line and _looks_like_result(line, **self.kw):
            self.count += 1
            if len(self.samples) < 3:
                self.samples.append(_shape(line))

    def into(self, result: dict) -> dict:
        result['unparsed_rows'] = self.count
        result['unparsed_samples'] = self.samples
        return result


def _is_value(tok: str) -> bool:
    return bool(_VALUE_TOKEN.fullmatch(tok))


def _plausible_name(name_toks: list) -> bool:
    """A test name, not a comment, header field or risk-table line."""
    if not name_toks or len(name_toks) > 8:
        return False
    name = ' '.join(name_toks)
    if len(name) > 60 or not name[0].isalpha():
        return False
    if any(c in _NAME_FORBIDDEN for c in name):
        return False
    if sum(c.isalpha() for c in name) < 2:
        return False
    # "Avg.Risk 5.0 4.4" is a risk-table line; no test name has a bare number.
    return not any(_is_value(t) for t in name_toks)


def _plausible_unit(unit: str) -> bool:
    if not unit:
        return True
    if ' ' in unit:
        return bool(_UNIT_MULTI.fullmatch(unit))
    return bool(_UNIT_TOKEN.fullmatch(unit)) and not _is_value(unit) and unit.upper() not in _FLAG_WORDS


def _range_suffix(toks: list) -> int:
    """How many trailing tokens form a reference range (0 if none)."""
    for k in (4, 3, 2, 1):
        if len(toks) > k and _RANGE_FULL.fullmatch(' '.join(toks[-k:])):
            return k
    return 0


def _range_prefix(toks: list) -> int:
    """How many leading tokens form a reference range (0 if none)."""
    for k in (4, 3, 2, 1):
        if len(toks) >= k and _RANGE_FULL.fullmatch(' '.join(toks[:k])):
            return k
    return 0


def _us_row(name_toks, value, unit, range_text, flag):
    """A US row, or None when the result is text ("Non Reactive", "SEE NOTE:"):
    the results table stores numbers, and has nowhere to put a word."""
    value_num, value_txt = parse_value(value)
    if value_num is None:
        return None
    name = ' '.join(name_toks)
    std_name = normalize_biomarker_name(name)
    if not std_name:
        return None
    if range_text:
        low, high, rtext = parse_range(range_text)
    else:
        low = high = rtext = None
    flag, critical = _flag_parts(flag)
    return {
        'name': name,
        'category': get_category(std_name),
        'value': value_num,
        'value_text': value_txt,
        'unit': _normalize_unit(unit),
        'range_low': low,
        'range_high': high,
        'range_text': rtext or None,
        'flag': flag,
        # HUD-95: the lab marked it critical or panic ("HH", "Critical Low").
        'critical': critical,
    }


def _normalize_unit(unit: Optional[str]) -> Optional[str]:
    """The unit as printed, except the word "percent", which is "%"."""
    if not unit:
        return None
    return '%' if unit.strip().lower() in ('percent', 'pct') else unit


def _result(lab_name, layout, test_date, lab_no, biomarkers, coverage=None):
    out = {'lab_name': lab_name, 'layout': layout, 'test_date': test_date,
           'lab_no': lab_no, 'biomarkers': biomarkers}
    return (coverage or _Coverage()).into(out)


def _search(pattern: str, text: str, flags: int = 0) -> Optional[str]:
    m = re.search(pattern, text, flags)
    return m.group(1) if m else None


# --- Quest Diagnostics ------------------------------------------------------

def _mostly_upper(name: str) -> bool:
    letters = [c for c in name if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) >= 0.8 * len(letters)


def _quest_row(line: str):
    """"HDL CHOLESTEROL 38 L > OR = 40 mg/dL Z4M": the unit sits in the
    reference-range column after the range, and the performing-lab code
    (Z4M) ends the standard layout's rows."""
    toks = line.split()
    j = next((i for i, t in enumerate(toks) if _is_value(t)), None)
    if not j:
        return None
    name_toks, rest = toks[:j], toks[j + 1:]
    # Quest prints test names in capitals; its comments are sentence case and
    # some carry "<100 mg/dL" ("...a non-HDL-C goal of <100 mg/dL").
    if not _plausible_name(name_toks) or not _mostly_upper(' '.join(name_toks)):
        return None
    flag, n = _flag_prefix(rest)
    del rest[:n]
    if len(rest) > 1 and _quest_site_code(rest[-1]):
        rest.pop()
    if rest and rest[-1].lower() == '(calc)':
        rest.pop()
    parsed = _quest_range_unit(rest)
    if parsed is None and flag is None and len(rest) > 1 and _FLAGISH.fullmatch(rest[0]) \
            and rest[0].isupper() and not _range_prefix(rest):
        # A flag we don't know ("CRH 6.8 ..."): the row is kept without it.
        parsed = _quest_range_unit(rest[1:])
    if parsed is None:
        return None
    unit, range_text = parsed
    return name_toks, toks[j], unit, range_text, flag


def _quest_range_unit(rest: list):
    k = _range_prefix(rest)
    range_text = ' '.join(rest[:k]) or None
    unit = ' '.join(rest[k:]) or None
    if not _plausible_unit(unit):
        return None
    return unit, range_text


def parse_quest_format(text: str, pdf_path: Optional[Path] = None) -> dict:
    biomarkers, in_table, cov = [], False, _Coverage()
    lines = _lines(text)
    for i, line in enumerate(lines):
        if line.startswith('Test Name'):
            in_table = True
            continue
        if re.match(r'Note \d+\b', line) or line.startswith('PERFORMING SITE'):
            in_table = False  # the notes' tier tables look like results
            continue
        if not in_table:
            continue
        parsed = _quest_row(line)
        if not parsed:
            cov.missed(line)
            continue
        name_toks, value, unit, range_text, flag = parsed
        # LDL prints "mg/dL (calc)" with its range on the next line.
        if range_text is None and i + 1 < len(lines):
            m = re.match(r'Reference range:\s*(.{1,40})$', lines[i + 1])
            if m and _RANGE_FULL.fullmatch(m.group(1).strip()):
                range_text = m.group(1).strip()
        row = _us_row(name_toks, value, unit, range_text, flag)
        if row:
            biomarkers.append(row)
    date = _search(r'Collected:\s*(\d{1,2}/\d{1,2}/\d{4})', text)
    return _result('Quest Diagnostics', 'quest', parse_date(date, month_first=True),
                   _search(r'Specimen:\s*(\S+)', text), biomarkers, cov)


# --- Labcorp ----------------------------------------------------------------

def _labcorp_codes(text: str) -> set:
    """The performing-lab codes the footer lists ("01: XA - Labcorp ...",
    "01 XA Labcorp ...")."""
    return set(re.findall(r'^(\d{2}):?\s+[A-Z]{2}\b', text, re.M))


def _labcorp_v2_row(line: str, codes: set):
    """"Cholesterol, Total 01 231 High 219 02/10/2025 mg/dL 100-199".

    Read from the right, because the previous result (219, from February)
    sits between the current one and the unit: range, unit, then the
    previous result and its date, then the flag, then the current value,
    then the superscript lab code that pdfplumber folds into the row."""
    toks = line.split()
    k = _range_suffix(toks)
    range_text = ' '.join(toks[-k:]) if k else None
    if k:
        toks = toks[:-k]
    unit = None
    if toks and _plausible_unit(toks[-1]) and not _US_DATE_TOKEN.fullmatch(toks[-1]):
        unit = toks.pop()
    if toks and _US_DATE_TOKEN.fullmatch(toks[-1]):
        toks.pop()
        _, n = _flag_suffix(toks, min_len=2)  # the previous result's flag
        if n:
            del toks[-n:]
        else:
            _drop_unknown_flag(toks)
        if not toks or not _is_value(toks[-1]):
            return None
        toks.pop()  # the previous result: never the current one
    flag, n = _flag_suffix(toks, min_len=2)
    if n:
        del toks[-n:]
    else:
        _drop_unknown_flag(toks)
    if not toks or not _is_value(toks[-1]):
        return None
    value = toks.pop()
    if len(toks) > 1 and _TWO_DIGITS.fullmatch(toks[-1]) and (not codes or toks[-1] in codes):
        toks.pop()
    if not (range_text or unit) or not _plausible_name(toks):
        return None
    return toks, value, unit, range_text, flag


def _labcorp_v1_row(line: str):
    """"Hemoglobin A1c 5.9 High % 4.8 - 5.6 01": the lab code is the last
    token, and every result row has one, which is what keeps the comment
    blocks out ("High >3.00", "Prediabetes: 5.7 - 6.4")."""
    toks = line.split()
    if len(toks) < 3 or not _TWO_DIGITS.fullmatch(toks[-1]):
        return None
    toks = toks[:-1]
    k = _range_suffix(toks)
    range_text = ' '.join(toks[-k:]) if k else None
    if k:
        toks = toks[:-k]
    unit = None
    if toks and not _is_value(toks[-1]) and _plausible_unit(toks[-1]):
        unit = toks.pop()
    flag, n = _flag_suffix(toks, min_len=2)
    if n:
        del toks[-n:]
    else:
        _drop_unknown_flag(toks)
    if not toks or not _is_value(toks[-1]):
        return None
    value = toks.pop()
    if not (range_text or unit) or not _plausible_name(toks):
        return None
    return toks, value, unit, range_text, flag


def _labcorp_rows(lines, header_prefix: str, row_fn, cov) -> list:
    biomarkers, in_table = [], False
    for line in lines:
        if line.upper().startswith(header_prefix.upper()):
            in_table = True
            continue
        if not in_table or not line:
            continue
        parsed = row_fn(line)
        if not parsed:
            cov.missed(line)
            continue
        row = _us_row(*parsed)
        if row:
            biomarkers.append(row)
    return biomarkers


def parse_labcorp_v2_format(text: str, pdf_path: Optional[Path] = None) -> dict:
    codes = _labcorp_codes(text)
    cov = _Coverage(code_after_name=True)
    rows = _labcorp_rows(_lines(text), 'Test Current Result',
                         lambda ln: _labcorp_v2_row(ln, codes), cov)
    date = _search(r'Date Collected:\s*(\d{1,2}/\d{1,2}/\d{4})', text)
    return _result('Labcorp', 'labcorp_v2', parse_date(date, month_first=True),
                   _search(r'Specimen ID:\s*(\S+)', text), rows, cov)


def parse_labcorp_v1_format(text: str, pdf_path: Optional[Path] = None) -> dict:
    cov = _Coverage()
    rows = _labcorp_rows(_lines(text), 'TESTS RESULT FLAG UNITS', _labcorp_v1_row, cov)
    date = _search(r'Date collected:\s*(\d{1,2}/\d{1,2}/\d{2,4})', text, re.I)
    return _result('Labcorp', 'labcorp_v1', parse_date(date, month_first=True),
                   _search(r'Specimen ID:\s*(\S+)', text), rows, cov)


def _value_under_label(lines, label: str) -> Optional[str]:
    """DOC1 prints a row of labels and the values on the next line; the
    first label's value is the first token."""
    for i, line in enumerate(lines[:-1]):
        if line.startswith(label):
            toks = lines[i + 1].split()
            return toks[0] if toks else None
    return None


def parse_labcorp_doc1_format(text: str, pdf_path: Optional[Path] = None) -> dict:
    lines = _lines(text)
    cov = _Coverage()
    rows = _labcorp_rows(lines, 'TESTS RESULT FLAG UNITS', _labcorp_v1_row, cov)
    date = _value_under_label(lines, 'Date and Time Collected')
    lab_no = _value_under_label(lines, 'Specimen Number')
    if lab_no:
        lab_no = lab_no.translate(_DASH_TABLE)
    return _result('Labcorp', 'labcorp_doc1', parse_date(date, month_first=True), lab_no,
                   rows, cov)


# --- Function Health --------------------------------------------------------

_FUNCTION_STATUS = {'above range': 'H', 'below range': 'L', 'in range': None}


def _function_row(line: str):
    """"Omega-3 Total 3.9 % by wt ≥ 5.5 Below Range": the status words are
    the flag, and the unit may be several words."""
    low = line.lower()
    status = next((s for s in _FUNCTION_STATUS if low.endswith(' ' + s)), None)
    if status is None:
        return None
    toks = line[:-len(status)].split()
    k = _range_suffix(toks)
    if not k:
        return None
    range_text = ' '.join(toks[-k:])
    toks = toks[:-k]
    for j in range(1, len(toks)):
        if not _is_value(toks[j]):
            continue
        unit = ' '.join(toks[j + 1:]) or None
        if _plausible_name(toks[:j]) and _plausible_unit(unit):
            return toks[:j], toks[j], unit, range_text, _FUNCTION_STATUS[status]
    return None


def parse_function_health_format(text: str, pdf_path: Optional[Path] = None) -> dict:
    rows, cov = [], _Coverage()
    for line in _lines(text):
        parsed = _function_row(line)
        if not parsed:
            cov.missed(line)
            continue
        row = _us_row(*parsed)
        if row:
            rows.append(row)
    date = _search(r'Collected\s+([A-Z][a-z]{2,8}\.? \d{1,2}, \d{4})', text)
    return _result('Function Health', 'function_health', parse_date(date, month_first=True),
                   None, rows, cov)


# --- Epic MyChart -----------------------------------------------------------

def parse_mychart_format(text: str, pdf_path: Optional[Path] = None) -> dict:
    """One block per component:

        Glucose
        Normal range: 70 - 99 mg/dL
        Value 104 mg/dL High
        70 99                       <- range-bar labels, not a result
    """
    lines = _lines(text)
    rows, cov = [], _Coverage()
    for i, line in enumerate(lines):
        if not line.startswith('Value ') or i == 0:
            cov.missed(line)
            continue
        toks = line.split()[1:]
        # MyChart prints words ("High"); a lone letter counts only after a unit.
        flag, n = _flag_suffix(toks, min_len=1 if len(toks) > 2 else 2)
        if n:
            del toks[-n:]
        if not toks or not _is_value(toks[0]):
            cov.missed(line)
            continue
        unit = ' '.join(toks[1:]) or None
        if not n and len(toks) > 2 and not _plausible_unit(unit) \
                and _FLAGISH.fullmatch(toks[-1]) and _plausible_unit(' '.join(toks[1:-1])):
            unit = ' '.join(toks[1:-1])  # a flag we don't know: kept without it
        range_text = None
        name_line = lines[i - 1]
        if name_line.startswith('Normal range:'):
            rtoks = name_line[len('Normal range:'):].split()
            k = _range_prefix(rtoks)
            range_text = ' '.join(rtoks[:k]) or None
            name_line = lines[i - 2] if i >= 2 else ''
        name_toks = name_line.split()
        if not _plausible_name(name_toks) or not _plausible_unit(unit):
            cov.missed(line)
            continue
        row = _us_row(name_toks, toks[0], unit, range_text, flag)
        if row:
            rows.append(row)

    date = _search(r'Collected on ([A-Z][a-z]{2,8}\.? \d{1,2}, \d{4})', text)
    test_date = parse_date(date, month_first=True)
    if test_date is None:
        test_date = parse_date(_search(r'Specimen Collected:\s*(\d{1,2}/\d{1,2}/\d{2,4})', text),
                               month_first=True)
    lab = _search(r'Performing lab:\s*([^,\n]{2,80})', text)
    if lab and lab.isupper():
        lab = lab.title()
    return _result(lab.strip() if lab else None, 'mychart', test_date, None, rows, cov)


# --- A plain "Test Result Flag Units Reference Interval" table --------------

_COLUMNAR_HEADER = re.compile(
    r'^Tests? +Result +Flag +Units? +Reference +(?:Interval|Range)\b', re.I | re.M)
_LAB_HEADING = re.compile(
    r'[A-Z][A-Z&.,\' -]{2,60} (?:LABORATORY|LABORATORIES|LAB|DIAGNOSTICS|PATHOLOGY)')


def _columnar_row(line: str):
    """"Cholesterol, total 5.6 * HIGH mmol/L < 5.2"."""
    toks = line.split()
    k = _range_suffix(toks)
    if not k:
        return None
    range_text = ' '.join(toks[-k:])
    toks = toks[:-k]
    unit = None
    if toks and not _is_value(toks[-1]) and _plausible_unit(toks[-1]):
        unit = toks.pop()
    flag, n = _flag_suffix(toks)
    if n:
        del toks[-n:]
    else:
        _drop_unknown_flag(toks)
    if not toks or not _is_value(toks[-1]):
        return None
    value = toks.pop()
    if not _plausible_name(toks):
        return None
    return toks, value, unit, range_text, flag


def parse_columnar_format(text: str, pdf_path: Optional[Path] = None) -> dict:
    """A lab we have no rule for, printing the classic LIS columns. The rows
    are unambiguous; the lab name is the report's own heading when it names
    a laboratory, and the date is read only when the page shows which way
    round its dates are written."""
    lines = _lines(text)
    rows, in_table, cov = [], False, _Coverage()
    for line in lines:
        if _COLUMNAR_HEADER.match(line):
            in_table = True
            continue
        if in_table and line:
            parsed = _columnar_row(line)
            if not parsed:
                cov.missed(line)
                continue
            row = _us_row(*parsed)
            if row:
                rows.append(row)
    first = next((ln for ln in lines if ln), '')
    lab = first.title() if _LAB_HEADING.fullmatch(first) else None
    lab_no = _search(r'\b(?:Accession|Specimen ID|Lab No)\s*[:#]\s*([A-Za-z0-9][A-Za-z0-9-]{2,30})', text)
    return _result(lab, 'columnar', _labeled_date(text, _infer_month_first(text)), lab_no,
                   rows, cov)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------

def detect_format(text: str, pdf_path=None) -> str:
    """Which layout this is, from header and footer text each lab prints on
    every report (see pipeline/fixtures/blood/README.md). 'unknown' when
    nothing matches; no layout is assumed."""
    if 'Alderley Lighthouse Labs' in text or 'healf' in str(pdf_path or '').lower():
        return 'alderley'
    if 'DR MARTIN' in text or 'Sample taken:' in text:
        return 'dr_martin'
    if 'Test Details - MyChart' in text or ('/MyChart/' in text and 'Normal range:' in text):
        return 'mychart'
    if re.search(r'^Function\b', text) and ('Results processed by' in text or 'Function Health' in text) \
            and re.search(r' (?:Above|Below|In) Range$', text, re.M):
        return 'function_health'
    if 'Quest Diagnostics' in text and ('Report Status:' in text or 'PERFORMING SITE:' in text):
        return 'quest'
    if 'Laboratory Corporation of America' in text or re.search(r'\bLab[Cc]orp\b', text):
        if 'DOC1 Ver' in text or 'Specimen Number Patient ID' in text:
            return 'labcorp_doc1'
        if 'Current Result and Flag' in text or 'Enterprise Report Version 2' in text:
            return 'labcorp_v2'
        if 'TESTS RESULT FLAG UNITS' in text or 'Enterprise Report Version: 1' in text:
            return 'labcorp_v1'
    if _COLUMNAR_HEADER.search(text):
        return 'columnar'
    return 'unknown'


_PARSERS = {
    'alderley': parse_alderley_format,
    'dr_martin': parse_dr_martin_format,
    'mychart': parse_mychart_format,
    'function_health': parse_function_health_format,
    'quest': parse_quest_format,
    'labcorp_doc1': parse_labcorp_doc1_format,
    'labcorp_v2': parse_labcorp_v2_format,
    'labcorp_v1': parse_labcorp_v1_format,
    'columnar': parse_columnar_format,
    'unknown': parse_unknown_format,
}

# Labcorp v1 prints its barcode in a symbol font that pdfplumber emits as a
# run of "(cid:1)(cid:4)..."; some pages print "Patient Report(cid:1)(cid:1)".
_CID = re.compile(r'\(cid:\d+\)')


def parse_blood_test_text(text: str, pdf_path=None) -> dict:
    """Parse a report's extracted text. Split from parse_blood_test_pdf so a
    layout can be tested without a PDF."""
    text = _CID.sub('', text or '')
    return _PARSERS[detect_format(text, pdf_path)](text, pdf_path)


def parse_blood_test_pdf(pdf_path: Path) -> dict:
    """
    Parse a blood test PDF and extract results.
    Auto-detects the format based on content.
    """
    return parse_blood_test_text(extract_text_from_pdf(pdf_path), pdf_path)


def import_blood_test(*_args, **_kwargs):
    """Removed. Importing a blood test happens through the upload route.

    This wrote `blood_test_reports (test_date, lab_name, lab_no, source_file)`
    and `blood_test_results (..., value_text, range_low, range_high,
    range_text, ...)`. Of those, `lab_no`, `source_file`, `value_text`,
    `range_low`, `range_high` and `range_text` are columns that do not exist —
    the schema moved and this did not. It also named no owner, so anything it
    did manage to write would have been invisible to every scoped read, and
    its `ON CONFLICT (test_date, lab_no)` had no unique index to resolve
    against (tenancy audit II, footnote).

    `POST /api/upload/blood-test` in backend/routers/upload.py is the working
    path: it writes the columns that exist, records the owner, and resolves
    each biomarker to a canonical analyte so split lab-name histories trend
    together — which this never did. Reimplementing it here would have meant a
    second, worse importer drifting against the first.

    `parse_blood_test_pdf` and the normalising helpers above are what that
    route uses, and they stay.
    """
    raise NotImplementedError(
        "Import blood tests through POST /api/upload/blood-test. "
        "See this function's docstring for why the batch path was removed.")
