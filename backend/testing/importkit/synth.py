"""Deterministic file writers, shared by fixture generators and the fuzzer.

Everything here produces the same bytes every run: a seeded RNG, zip
members stamped 2026-01-01 with fixed permissions, gzip with mtime 0 and no
embedded name, JSON with sorted keys. A generator that uses these can be
checked by regenerating into a temp dir and comparing (spec §6.1, F2).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import random
import stat
import zipfile
from pathlib import Path

ZIP_DATE = (2026, 1, 1, 0, 0, 0)


def rng(seed) -> random.Random:
    return random.Random(seed)


def zip_bytes(members, *, symlinks=(), encrypted=(), compress=zipfile.ZIP_DEFLATED) -> bytes:
    """`members` is [(name, bytes)]; names in `symlinks` are written as
    symlink entries, names in `encrypted` carry the encryption flag."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compress) as z:
        for name, data in members:
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE)
            info.compress_type = compress
            info.create_system = 3
            mode = (stat.S_IFLNK | 0o777) if name in symlinks else (stat.S_IFREG | 0o644)
            info.external_attr = mode << 16
            z.writestr(info, data)
    out = bytearray(buf.getvalue())
    if encrypted:
        # zipfile won't write the flag itself; set bit 0 of the general
        # purpose flags in every local and central header.
        for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            i = out.find(sig)
            while i != -1:
                out[i + off] |= 0x1
                i = out.find(sig, i + 4)
    return bytes(out)


def zip_stream_member(path: Path, name: str, chunk: bytes, count: int, head: bytes = b"") -> None:
    """A zip whose single member is `chunk * count`, written without holding
    it in memory (for the bomb)."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        info = zipfile.ZipInfo(name, date_time=ZIP_DATE)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        with z.open(info, "w", force_zip64=True) as f:
            f.write(head)
            for _ in range(count):
                f.write(chunk)


def gzip_bytes(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as g:
        g.write(data)
    return buf.getvalue()


def gzip_stream(path: Path, chunk: bytes, count: int, head: bytes = b"") -> None:
    with open(path, "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as g:
        g.write(head)
        for _ in range(count):
            g.write(chunk)


def canonical_json(obj) -> str:
    return json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True) + "\n"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def tree_digest(root: Path, exclude=("expected.json",)) -> dict:
    """{relative path: sha256} for every file under root."""
    out = {}
    for p in sorted(Path(root).rglob("*")):
        if p.is_file() and p.name not in exclude and "__pycache__" not in p.parts:
            out[str(p.relative_to(root))] = sha256_file(p)
    return out


# ------------------------------------------------------------------ xlsx --
#
# A minimal, byte-reproducible .xlsx writer: enough of SpreadsheetML for
# openpyxl to read sheets of strings, numbers, dates, times and formulas,
# without depending on openpyxl (which stamps the current time into
# docProps and so can't reproduce a file). The hostile-xlsx fuzz inputs are
# built from the same parts with one piece swapped out.

class XDate(float):
    """An Excel date serial (1900 system), styled as a date."""


class XTime(float):
    """A fraction of a day, styled as a time of day."""


class XDateTime(float):
    """A date serial with a time fraction, styled as a datetime."""


class XFormula(str):
    """A formula cell with no cached value (what `data_only` reads as None)."""


_STYLE_OF = {XDate: 1, XTime: 2, XDateTime: 3}

XLSX_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm"/></numFmts>'
    '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
    '<borders count="1"><border/></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="14" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="20" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    '</styleSheet>')


def _xml_escape(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _num(v) -> str:
    f = float(v)
    return str(int(f)) if f.is_integer() and abs(f) < 1e15 else repr(f)


def xlsx_parts(sheets, *, dimension: str | None = None) -> dict:
    """{part name: bytes} for a workbook of `sheets` = [(name, rows)], each
    row a list of cells: str, int/float, None, XDate, XTime, XDateTime or
    XFormula. Strings go to the shared-strings table."""
    strings: list[str] = []
    index: dict[str, int] = {}

    def sst(s):
        if s not in index:
            index[s] = len(strings)
            strings.append(s)
        return index[s]

    parts = {}
    for n, (_name, rows) in enumerate(sheets, 1):
        out = []
        width = max((len(r) for r in rows), default=1)
        dim = dimension or f"A1:{_col(max(width, 1) - 1)}{max(len(rows), 1)}"
        for i, row in enumerate(rows, 1):
            cells = []
            for j, v in enumerate(row):
                ref = f"{_col(j)}{i}"
                if v is None:
                    continue
                if isinstance(v, XFormula):
                    cells.append(f'<c r="{ref}"><f>{_xml_escape(v.lstrip("="))}</f></c>')
                elif isinstance(v, str):
                    cells.append(f'<c r="{ref}" t="s"><v>{sst(v)}</v></c>')
                elif isinstance(v, bool):
                    cells.append(f'<c r="{ref}" t="b"><v>{int(v)}</v></c>')
                else:
                    style = _STYLE_OF.get(type(v))
                    s = f' s="{style}"' if style else ""
                    cells.append(f'<c r="{ref}"{s}><v>{_num(v)}</v></c>')
            out.append(f'<row r="{i}">{"".join(cells)}</row>')
        parts[f"xl/worksheets/sheet{n}.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<dimension ref="{dim}"/><sheetData>{"".join(out)}</sheetData></worksheet>').encode()
    parts["xl/sharedStrings.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(strings)}" uniqueCount="{len(strings)}">'
        + "".join(f'<si><t xml:space="preserve">{_xml_escape(s)}</t></si>' for s in strings)
        + "</sst>").encode()
    sheet_entries = "".join(f'<sheet name="{_xml_escape(name)}" sheetId="{n}" r:id="rId{n}"/>'
                            for n, (name, _r) in enumerate(sheets, 1))
    parts["xl/workbook.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{sheet_entries}</sheets></workbook>').encode()
    k = len(sheets)
    rels = "".join(f'<Relationship Id="rId{n}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                   f'relationships/worksheet" Target="worksheets/sheet{n}.xml"/>' for n in range(1, k + 1))
    rels += (f'<Relationship Id="rId{k + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
             f'relationships/sharedStrings" Target="sharedStrings.xml"/>'
             f'<Relationship Id="rId{k + 2}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
             f'relationships/styles" Target="styles.xml"/>')
    parts["xl/_rels/workbook.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{rels}</Relationships>').encode()
    parts["xl/styles.xml"] = XLSX_STYLES.encode()
    parts["_rels/.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
        'officeDocument" Target="xl/workbook.xml"/></Relationships>').encode()
    parts["[Content_Types].xml"] = content_types(k).encode()
    return parts


def content_types(n_sheets: int, extra: str = "",
                  main: str = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml") -> str:
    ov = "".join(f'<Override PartName="/xl/worksheets/sheet{n}.xml" ContentType="application/'
                 f'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                 for n in range(1, n_sheets + 1))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{main}"/>{ov}'
            '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.spreadsheetml.sharedStrings+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-'
            f'officedocument.spreadsheetml.styles+xml"/>{extra}</Types>')


XLSX_ORDER = ("[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels",
              "xl/styles.xml", "xl/sharedStrings.xml")


def xlsx_from_parts(parts: dict) -> bytes:
    names = [n for n in XLSX_ORDER if n in parts] + sorted(n for n in parts if n not in XLSX_ORDER)
    return zip_bytes([(n, parts[n]) for n in names])


def xlsx_bytes(sheets, **kw) -> bytes:
    return xlsx_from_parts(xlsx_parts(sheets, **kw))


def is_xlsx(raw: bytes) -> bool:
    if raw[:4] != b"PK\x03\x04":
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            return "[Content_Types].xml" in z.namelist() and any(n.startswith("xl/") for n in z.namelist())
    except Exception:  # noqa: BLE001
        return False
