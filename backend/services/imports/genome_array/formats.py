"""Recognizing a vendor's raw-data file from its first lines (spec §4.1).

Only parsed enums leave this module (R7): the vendor, the chip, the build.
Header text is never stored or shown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ..contract import MalformedInput, UnsupportedFormat

FORMAT_23ANDME = "23andme"
FORMAT_ANCESTRY = "ancestry"
FORMATS = (FORMAT_23ANDME, FORMAT_ANCESTRY)

# Raw-data formats recognized and refused by name (spec §8).
REFUSED_VENDORS = (
    ("myheritage", "MyHeritage", re.compile(r"MyHeritage", re.I)),
    ("ftdna", "FamilyTreeDNA", re.compile(r"Family\s*Tree\s*DNA|FTDNA|Gene by Gene", re.I)),
    ("livingdna", "LivingDNA", re.compile(r"Living\s*DNA", re.I)),
    ("nebula", "Nebula Genomics", re.compile(r"Nebula", re.I)),
    ("dante", "Dante Labs", re.compile(r"Dante\s*Labs", re.I)),
)

_BUILD_RE = re.compile(r"(?:build|GRCh|hg)\s*([0-9]{2})", re.I)
_ANCESTRY_VERSION_RE = re.compile(r"array\s+version\s*:\s*V?([0-9])", re.I)


@dataclass
class Header:
    vendor: str                         # 23andme | ancestry
    build: int = 37
    build_stated: bool = False
    chip: Optional[str] = None          # ancestry_v1 / ancestry_v2 from the header
    header_lines: int = 0
    warnings: list = field(default_factory=list)


def sniff_vendor(text: Optional[str]) -> Optional[str]:
    """`23andme`, `ancestry`, `refused:<vendor>`, or None (not a genotype
    file we know). Reads only the first non-empty lines."""
    if not text:
        return None
    lines = [ln for ln in text.splitlines()[:40]]
    first = next((ln for ln in lines if ln.strip()), "")
    head = "\n".join(lines)
    if "23andMe" in first or ("23andMe" in head and first.startswith("#")):
        return FORMAT_23ANDME
    if "AncestryDNA" in first or ("AncestryDNA" in head and first.startswith("#")):
        return FORMAT_ANCESTRY
    for key, _name, pattern in REFUSED_VENDORS:
        if pattern.search(head):
            return f"refused:{key}"
    return None


def refused_name(key: str) -> str:
    for k, name, _ in REFUSED_VENDORS:
        if k == key:
            return name
    return "this provider"


def read_build(line: str) -> Optional[int]:
    m = _BUILD_RE.search(line)
    if not m:
        return None
    n = int(m.group(1))
    return {19: 37, 18: 36, 38: 38}.get(n, n)


def parse_header_line(h: Header, line: str) -> None:
    """Fold one `#` comment line into the header facts."""
    low = line.lower()
    if "build" in low or "grch" in low or "assembly" in low:
        b = read_build(line)
        if b is not None:
            h.build = b
            h.build_stated = True
    if h.vendor == FORMAT_ANCESTRY:
        m = _ANCESTRY_VERSION_RE.search(line)
        if m:
            h.chip = f"ancestry_v{m.group(1)}"


def check_build(h: Header) -> None:
    if h.build == 36:
        raise UnsupportedFormat("This file uses genome build 36, which can't be imported. "
                                "Download the raw data again from your provider; current files use build 37.")
    if h.build != 37:
        raise UnsupportedFormat(f"This file uses genome build {h.build}; only build 37 raw-data files can be imported.")


def infer_23andme_chip(rows: int) -> Optional[str]:
    """23andMe doesn't name the chip in the file; the row count separates
    them (v3 ~960k, v4 ~600k, v5 ~630k). Below 100k rows nothing is
    inferred. To be confirmed on real files (spec §4.1)."""
    if rows >= 850_000:
        return "v3"
    if rows >= 616_000:
        return "v5"
    if rows >= 500_000:
        return "v4"
    return None


def refuse_unknown(vendor_hint: Optional[str]) -> None:
    if vendor_hint and vendor_hint.startswith("refused:"):
        name = refused_name(vendor_hint.split(":", 1)[1])
        raise UnsupportedFormat(f"{name} raw-data files can't be imported. "
                                "23andMe and AncestryDNA files are supported.")
    raise UnsupportedFormat("This isn't a 23andMe or AncestryDNA raw-data file.")
