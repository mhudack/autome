"""Parser for radiology/imaging report PDFs."""

import re
from pathlib import Path
from typing import Dict, Any, Optional
from datetime import datetime


def parse_imaging_report_pdf(file_path) -> Dict[str, Any]:
    """
    Parse a radiology/imaging report PDF and extract structured data.

    file_path: a path, or a binary file-like object (the PDF sandbox passes
    the bytes in memory; backend/services/pdf_sandbox.py).

    Returns dict with:
        - study_type: str ('ct', 'mri', 'xray')
        - study_date: str (YYYY-MM-DD)
        - body_part: str
        - facility_name: str
        - findings: str
        - impression: str
        - summary: str (first paragraph or brief summary)
        - raw_text: str (full extracted text)
    """
    try:
        import pdfplumber
    except ImportError:
        try:
            import PyPDF2
            return _parse_with_pypdf2(file_path)
        except ImportError:
            raise ImportError("pdfplumber or PyPDF2 is required for PDF parsing")

    return _parse_with_pdfplumber(file_path)


def _parse_with_pdfplumber(file_path) -> Dict[str, Any]:
    """Parse PDF using pdfplumber."""
    import pdfplumber

    text_parts = []
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                text_parts.append(text)

    raw_text = '\n'.join(text_parts)
    return _extract_report_sections(raw_text)


def _parse_with_pypdf2(file_path) -> Dict[str, Any]:
    """Parse PDF using PyPDF2."""
    import io
    import PyPDF2

    text_parts = []
    if hasattr(file_path, 'read'):
        source = file_path
    else:
        with open(file_path, 'rb') as f:
            source = io.BytesIO(f.read())
    reader = PyPDF2.PdfReader(source)
    for page in reader.pages:
        text = page.extract_text()
        if text:
            text_parts.append(text)

    raw_text = '\n'.join(text_parts)
    return _extract_report_sections(raw_text)


def _extract_report_sections(raw_text: str) -> Dict[str, Any]:
    """Extract structured sections from radiology report text."""
    result = {
        'study_type': None,
        'study_date': None,
        'body_part': None,
        'facility_name': None,
        'findings': None,
        'impression': None,
        'summary': None,
        'raw_text': raw_text,
    }

    # Normalize text
    text = raw_text.replace('\r\n', '\n')

    # Extract study type from text
    result['study_type'] = _detect_study_type(text)

    # Extract date
    result['study_date'] = _extract_date(text)

    # Extract body part
    result['body_part'] = _extract_body_part(text)

    # Extract facility name
    result['facility_name'] = _extract_facility(text)

    # Extract FINDINGS section
    result['findings'] = _extract_section(text, [
        r'FINDINGS?:?\s*\n',
        r'NARRATIVE:?\s*\n',
        r'DESCRIPTION:?\s*\n',
        r'OBSERVATION:?\s*\n',
    ])

    # Extract IMPRESSION section
    result['impression'] = _extract_section(text, [
        r'IMPRESSION:?\s*\n',
        r'CONCLUSION:?\s*\n',
        r'SUMMARY:?\s*\n',
        r'DIAGNOSTIC IMPRESSION:?\s*\n',
    ])

    # Create summary (first paragraph of impression or findings)
    if result['impression']:
        paragraphs = result['impression'].strip().split('\n\n')
        result['summary'] = paragraphs[0][:500] if paragraphs else None
    elif result['findings']:
        paragraphs = result['findings'].strip().split('\n\n')
        result['summary'] = paragraphs[0][:500] if paragraphs else None

    return result


def _detect_study_type(text: str) -> str:
    """Detect study type from report text."""
    text_lower = text.lower()

    # CT patterns
    ct_patterns = [
        r'\bct\b', r'\bcat scan\b', r'computed tomography',
        r'\bct scan\b', r'ct imaging', r'ct examination',
    ]
    for pattern in ct_patterns:
        if re.search(pattern, text_lower):
            return 'ct'

    # MRI patterns
    mri_patterns = [
        r'\bmri\b', r'\bmr\b', r'magnetic resonance',
        r'mri scan', r'mr imaging', r'mr examination',
    ]
    for pattern in mri_patterns:
        if re.search(pattern, text_lower):
            return 'mri'

    # X-Ray patterns
    xray_patterns = [
        r'\bx-?ray\b', r'radiograph', r'plain film',
        r'chest x-?ray', r'portable.*x-?ray', r'\bcxr\b',
    ]
    for pattern in xray_patterns:
        if re.search(pattern, text_lower):
            return 'xray'

    # Default to xray if can't determine
    return 'xray'


def _extract_date(text: str) -> Optional[str]:
    """Extract study date from report text."""
    # Common date patterns in medical reports
    date_patterns = [
        # "Date: MM/DD/YYYY" or "Date: DD/MM/YYYY"
        r'(?:date|exam date|study date)[:\s]+(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4})',
        # "Date: YYYY-MM-DD"
        r'(?:date|exam date|study date)[:\s]+(\d{4}[/\-]\d{1,2}[/\-]\d{1,2})',
        # "MM/DD/YYYY" at start of line
        r'^(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4})',
        # "January 15, 2024"
        r'((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4})',
        # "15 January 2024"
        r'(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4})',
    ]

    for pattern in date_patterns:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if match:
            date_str = match.group(1)
            parsed = _parse_date_string(date_str)
            if parsed:
                return parsed

    return None


def _parse_date_string(date_str: str) -> Optional[str]:
    """Parse various date formats and return YYYY-MM-DD."""
    formats = [
        '%m/%d/%Y', '%d/%m/%Y', '%Y/%m/%d',
        '%m-%d-%Y', '%d-%m-%Y', '%Y-%m-%d',
        '%m/%d/%y', '%d/%m/%y',
        '%B %d, %Y', '%B %d %Y',
        '%d %B %Y', '%d %b %Y',
        '%b %d, %Y', '%b %d %Y',
    ]

    for fmt in formats:
        try:
            dt = datetime.strptime(date_str.strip(), fmt)
            # Sanity check - date should be recent (within last 50 years)
            if 1975 <= dt.year <= datetime.now().year + 1:
                return dt.strftime('%Y-%m-%d')
        except ValueError:
            continue

    return None


def _extract_body_part(text: str) -> Optional[str]:
    """Extract examined body part from report text."""
    # Common body part patterns
    body_parts = {
        'head': ['head', 'brain', 'cranial', 'skull'],
        'neck': ['neck', 'cervical spine', 'c-spine'],
        'chest': ['chest', 'thorax', 'thoracic', 'lung', 'pulmonary'],
        'abdomen': ['abdomen', 'abdominal', 'belly'],
        'pelvis': ['pelvis', 'pelvic'],
        'spine': ['spine', 'spinal', 'lumbar', 'thoracic spine', 'l-spine'],
        'extremity': ['extremity', 'arm', 'leg', 'hand', 'foot', 'knee', 'shoulder', 'hip', 'ankle', 'wrist', 'elbow'],
        'cardiac': ['cardiac', 'heart', 'coronary'],
    }

    text_lower = text.lower()

    # Look in the first few lines (usually contains exam type)
    first_lines = '\n'.join(text.split('\n')[:10]).lower()

    for body_part, keywords in body_parts.items():
        for keyword in keywords:
            if keyword in first_lines:
                return body_part.title()

    # Fallback: search entire text
    for body_part, keywords in body_parts.items():
        for keyword in keywords:
            if keyword in text_lower:
                return body_part.title()

    return None


def _extract_facility(text: str) -> Optional[str]:
    """Extract facility/hospital name from report text."""
    # Common patterns
    patterns = [
        r'(?:hospital|medical center|clinic|radiology)[:\s]+([^\n]+)',
        r'(?:facility|institution)[:\s]+([^\n]+)',
        # Often facility name is in the header
        r'^([A-Z][A-Za-z\s]+(?:Hospital|Medical Center|Clinic|Radiology|Imaging))',
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if match:
            facility = match.group(1).strip()
            # Clean up
            facility = re.sub(r'\s+', ' ', facility)
            if len(facility) > 5 and len(facility) < 100:
                return facility

    return None


def _extract_section(text: str, header_patterns: list) -> Optional[str]:
    """Extract a section of text following one of the header patterns."""
    # End markers for sections
    end_patterns = [
        r'\n(?:FINDINGS?|IMPRESSION|CONCLUSION|RECOMMENDATION|TECHNIQUE|COMPARISON|HISTORY|INDICATION|PROCEDURE)[:\s]*\n',
        r'\n\s*(?:Electronically signed|Signed|Dictated|Transcribed)',
        r'\n\s*(?:MD|M\.D\.|DO|D\.O\.)[\s,]',
    ]

    for pattern in header_patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            start = match.end()
            content = text[start:]

            # Find the end of this section
            end_pos = len(content)
            for end_pattern in end_patterns:
                end_match = re.search(end_pattern, content, re.IGNORECASE)
                if end_match and end_match.start() < end_pos:
                    end_pos = end_match.start()

            section_text = content[:end_pos].strip()

            # Clean up
            section_text = re.sub(r'\n{3,}', '\n\n', section_text)
            section_text = section_text.strip()

            if section_text:
                return section_text

    return None
