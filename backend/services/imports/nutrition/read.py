"""Reading a nutrition export into header + rows, under the caps (§2, §7).

  plain CSV         one table
  zip of CSVs       MyFitnessPal's Download Your Data: 1–8 `.csv` members,
                    at most one folder deep (N-C3); each member is a table
  .xlsx             MacroFactor's Data Export, only (N-X1–X4); any other
                    workbook is refused as unsupported

Everything goes through the shared container checks
(`imports/container.py`) with this importer's policies: 32 MB raw, 64 MB
decompressed in total across members, 100:1, 120 s (N-C4). CSV records are
capped by record, not line (N-P2): 16 KB per record across quoted newlines,
256 columns, an 8 KB header, 1 KB per field, 500,000 rows.
`csv.field_size_limit` is process-global and is never raised here; the
field cap is checked on each value instead.

The 1 KB field cap binds only on the columns parse reads (HUD-117): those
`formats.map_columns` maps, the same call parse makes. A row with an
oversized read cell is an invalid row. Any other oversized cell (a day
note, a duplicate of a read column, a column past the header) is blanked
to "" and counted in `Table.blanked_fields`, so one long MyFitnessPal note
no longer fails the file. The 16 KB record cap still refuses a record
outright, read or not.

A workbook is at most MAX_SHEETS sheets (a MacroFactor granular export has
more than 8). A workbook, or a zip of CSVs, has at most one table per
layout: a second Food Log or Nutrition Summary would count every food
twice, so it is refused as `duplicate_table`. openpyxl's read-only mode
fills a row-number gap with one blank row per missing number, so a single
`<row r="1048576">`, or data rows spaced 1,000 numbers apart, would cost
seconds of CPU per sheet: more than MAX_BLANK_ROWS blank rows after the
headers, summed over every sheet, refuses the file as damaged (HUD-117).

Nothing from the file reaches an error message (N-P4, D5).
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .. import container as K
from . import formats as F
from .errors import duplicate, fail, from_container

MB = 1024 * 1024
MAX_RAW_BYTES = 32 * MB
MAX_DECOMPRESSED_BYTES = 64 * MB
MAX_RATIO = 100
MAX_SECONDS = 120.0
MAX_RECORD_CHARS = 16 * 1024
MAX_HEADER_CHARS = 8 * 1024
MAX_COLUMNS = 256
MAX_FIELD_CHARS = 1024
MAX_ROWS = 500_000
MAX_PREAMBLE = 5               # records before the header row (a title, a marker)
MAX_SHEETS = 32
MAX_BLANK_ROWS = 10_000        # blank rows after the headers, across all sheets (HUD-117)
# Per xlsx part. A five-year MacroFactor Food Log sheet is ~21 MB of XML,
# so a part may use the whole decompressed budget (S5); the 64 MB total
# across parts and the 100:1 ratio still bind.
MAX_SHEET_PART_BYTES = 64 * MB
MAX_CELLS = 5_000_000          # rows × columns, across every table (S1)

CSV_POLICY = K.ContainerPolicy(
    max_raw_bytes=MAX_RAW_BYTES, max_decompressed_bytes=MAX_DECOMPRESSED_BYTES,
    max_ratio=MAX_RATIO, max_seconds=MAX_SECONDS)

ZIP_POLICY = K.ContainerPolicy(
    max_raw_bytes=MAX_RAW_BYTES, max_decompressed_bytes=MAX_DECOMPRESSED_BYTES,
    max_ratio=MAX_RATIO, max_zip_entries=8, min_members=1, max_members=8,
    max_member_depth=1, member_suffixes=(".csv",), max_seconds=MAX_SECONDS)

# An .xlsx is a zip of XML parts. The allowlist is the parts a plain
# workbook has; macros, external links, embedded objects and ActiveX are
# refused by name first (N-X3), so they read as forbidden, not unknown.
_XLSX_FORBIDDEN = re.compile(
    r"(^|/)(vbaproject\.bin|vbadata\.xml)$|^xl/externallinks/|^xl/embeddings/|^xl/activex/"
    r"|^xl/ctrlprops/|\.(bin|xlsm|xlsb|docm|exe|dll|ole)$")
_XLSX_ALLOWED = re.compile(
    r"^(\[content_types\]\.xml|_rels/\.rels|docprops/[a-z0-9_]+\.xml|customxml/[a-z0-9_/.]+\.(xml|rels)"
    r"|xl/[a-z0-9_]+\.xml|xl/_rels/[a-z0-9_]+\.xml\.rels|xl/worksheets/sheet[0-9]{1,2}\.xml"
    r"|xl/worksheets/_rels/sheet[0-9]{1,2}\.xml\.rels|xl/theme/theme[0-9]{1,2}\.xml"
    r"|xl/printersettings/[a-z0-9_]+\.bin)$")

XLSX_POLICY = K.ContainerPolicy(
    max_raw_bytes=MAX_RAW_BYTES, max_decompressed_bytes=MAX_DECOMPRESSED_BYTES,
    max_member_bytes=MAX_SHEET_PART_BYTES, max_ratio=MAX_RATIO, max_zip_entries=80,
    min_members=3, max_members=80, max_member_depth=3,
    member_ok=lambda n: bool(_XLSX_ALLOWED.match(n)),
    max_seconds=MAX_SECONDS)


@dataclass
class Table:
    """One header row and its data rows, with the physical line (CSV) or
    sheet row (xlsx) each started on. `member` is the zip member or sheet
    index, never its name (names are file content)."""
    header: list
    rows: list                        # [(line, [cells])]
    member: int = 0
    container: str = "csv"            # csv | zip | xlsx
    encoding: str = "utf-8"
    delimiter: str = ","
    first_line: int = 1               # the header's line
    oversize_fields: int = 0          # rows dropped for a read field over the cap
    blanked_fields: int = 0           # unread fields over the cap, blanked to ""
    layout: Optional[str] = None
    preamble: list = field(default_factory=list)


@dataclass
class Read:
    tables: list = field(default_factory=list)
    container: str = "csv"
    other_members: int = 0            # zip members that aren't a known table


def kind_of(path: Path) -> str:
    """`csv`, `zip`, `xlsx` or `other`, from the bytes (R1)."""
    with Path(path).open("rb") as f:
        head = f.read(8)
    c = K.container_of(head)
    if c == "gzip":
        return "other"
    if c == "zip":
        try:
            K.check_zip_entry_count(path, XLSX_POLICY.max_zip_entries)
            with zipfile.ZipFile(path) as zf:
                names = {i.filename.lower() for i in zf.infolist()}
        except Exception:  # noqa: BLE001 — judged properly by read()
            return "zip"
        return "xlsx" if "[content_types].xml" in names else "zip"
    return "csv"


# ------------------------------------------------------------------ CSV --

def _delimiter(text: str) -> str:
    """`,`, `;` or tab, from the first lines: the one that splits the most
    plausible header. Decided once per file."""
    best, score = ",", -1
    lines = text[:MAX_HEADER_CHARS * (MAX_PREAMBLE + 1)].splitlines()[:MAX_PREAMBLE + 1]
    for d in (",", ";", "\t"):
        n = max((ln.count(d) for ln in lines), default=0)
        if n > score:
            best, score = d, n
    return best


def read_columns(header: list) -> set:
    """The column indexes parse reads for this header: exactly the ones
    `formats.map_columns` maps, the same call `parse.parse` makes."""
    return set(F.map_columns(header).index.values())


def _cap_fields(cells: list, read_cols: set) -> int:
    """Apply the 1 KB field cap in place. Returns -1 when a read column is
    over the cap (the row is invalid), else the number of unread cells that
    were over it and are now ""."""
    over = [i for i, c in enumerate(cells) if isinstance(c, str) and len(c) > MAX_FIELD_CHARS]
    if not over:
        return 0
    if any(i in read_cols for i in over):
        return -1
    for i in over:
        cells[i] = ""
    return len(over)


def csv_tables(text: str, *, budget: K.Budget, member: int = 0, container: str = "csv",
               encoding: str = "utf-8") -> Table:
    """Header row and data rows from decoded CSV text, under N-P2's caps.
    The header is the first of the first few records that a layout
    recognizes; records before it (a title, a marker line) are preamble."""
    delim = _delimiter(text)
    sio = io.StringIO(text, newline="")
    state = {"chars": 0}

    def feed():
        for line in sio:
            if len(line) > MAX_RECORD_CHARS:
                raise fail("damaged")
            state["chars"] += len(line)
            if state["chars"] > MAX_RECORD_CHARS:
                raise fail("damaged")
            yield line

    reader = csv.reader(feed(), delimiter=delim, strict=False)
    header, header_line, layout = None, 0, None
    read_cols: set = set()
    rows: list = []
    preamble: list = []
    oversize = blanked = 0
    last_line = 0
    n = 0
    try:
        for rec in reader:
            start = last_line + 1
            last_line = reader.line_num
            chars = state["chars"]
            state["chars"] = 0
            if len(rec) > MAX_COLUMNS:
                raise fail("damaged")
            n += 1
            if n % 2048 == 0:
                budget.check_time()
            if header is None:
                if chars > MAX_HEADER_CHARS and len(preamble) >= MAX_PREAMBLE:
                    raise fail("damaged")
                lay = F.classify_csv(rec) if chars <= MAX_HEADER_CHARS else None
                if lay:
                    header, header_line, layout = rec, start, lay
                    read_cols = read_columns(rec)
                    continue
                preamble.append(rec)
                if len(preamble) > MAX_PREAMBLE:
                    break
                continue
            if not any(c.strip() for c in rec):
                continue                      # blank line: not a row
            capped = _cap_fields(rec, read_cols)
            if capped < 0:
                oversize += 1
                rows.append((start, None))    # counted as an invalid row
                continue
            blanked += capped
            rows.append((start, rec))
            _count_cells(budget, len(rec))
            if len(rows) > MAX_ROWS:
                raise fail("too_large_expanded")
    except csv.Error:
        raise fail("damaged") from None
    if header is None:
        # Not a layout we know: the first record decides which refusal.
        first = preamble[0] if preamble else []
        return Table(header=first, rows=[], member=member, container=container, encoding=encoding,
                     delimiter=delim, preamble=preamble)
    return Table(header=header, rows=rows, member=member, container=container, encoding=encoding,
                 delimiter=delim, first_line=header_line, oversize_fields=oversize,
                 blanked_fields=blanked, layout=layout)


def _count_cells(budget, n: int) -> None:
    """Rows × columns across every table one upload yields (S1)."""
    budget.cells = getattr(budget, "cells", 0) + n
    if budget.cells > MAX_CELLS:
        raise fail("too_large_expanded")


def _cp1252_ok(text: str) -> bool:
    delim = _delimiter(text)
    try:
        for i, rec in enumerate(csv.reader(io.StringIO(text[:MAX_HEADER_CHARS * (MAX_PREAMBLE + 1)],
                                                      newline=""), delimiter=delim)):
            if F.exact_known_header(rec):
                return True
            if i >= MAX_PREAMBLE:
                break
    except csv.Error:
        return False
    return False


def decode(data: bytes) -> tuple[str, str]:
    try:
        return K.decode_text(data, cp1252_ok=_cp1252_ok)
    except Exception as e:  # noqa: BLE001 — a container refusal, re-copied
        if getattr(e, "container_reason", None):
            raise from_container(e) from None
        raise


# ----------------------------------------------------------------- xlsx --

def _xlsx_tables(path: Path, budget: K.Budget) -> list:
    """Sheets that a MacroFactor layout recognizes, finest first. Formulas
    are never evaluated: with `data_only` a formula cell without a cached
    value is None (N-X4)."""
    try:
        import openpyxl
        from openpyxl.xml import DEFUSEDXML
    except Exception:  # noqa: BLE001 — the dependency is missing: refuse, don't parse unsafely
        raise fail("unsupported_format") from None
    if not DEFUSEDXML:
        raise fail("unsupported_format")
    try:
        import defusedxml
        forbidden_exc: tuple = (defusedxml.DefusedXmlException,)
    except Exception:  # noqa: BLE001
        forbidden_exc = ()
    out = []
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True, keep_links=False)
        # A formula cell with no cached value reads as None under data_only,
        # indistinguishable from a blank. When the workbook has formulas at
        # all, a second read without data_only runs in lockstep to tell them
        # apart, and such a row is invalid (N-X4). Neither read evaluates.
        wb_f = (openpyxl.load_workbook(path, read_only=True, data_only=False, keep_links=False)
                if _has_formulas(path) else None)
    except Exception as e:  # noqa: BLE001
        raise fail("forbidden_content" if _defused(e, forbidden_exc) else "damaged") from None
    try:
        sheets = wb.worksheets
        sheets_f = wb_f.worksheets if wb_f is not None else None
        if len(sheets) > MAX_SHEETS:
            raise fail("too_many_sheets", max_sheets=MAX_SHEETS)
        seen_layouts: set = set()
        blank_rows = 0                         # across every sheet, after its header
        for idx, ws in enumerate(sheets):
            if not hasattr(ws, "iter_rows"):
                continue
            try:
                ws.reset_dimensions()          # ignore the declared <dimension>
            except Exception:  # noqa: BLE001
                pass
            header, layout, rows = None, None, []
            read_cols: set = set()
            blanked = oversize = 0
            rows_f = None
            if sheets_f is not None and idx < len(sheets_f):
                try:
                    sheets_f[idx].reset_dimensions()
                except Exception:  # noqa: BLE001
                    pass
                rows_f = sheets_f[idx].iter_rows(max_col=MAX_COLUMNS, values_only=True)
            for rno, row in enumerate(ws.iter_rows(max_col=MAX_COLUMNS, values_only=True), start=1):
                frow = next(rows_f, None) if rows_f is not None else None
                if rno % 2048 == 0:
                    budget.check_time()
                cells = list(row)
                if header is None:
                    texts = ["" if c is None else str(c) for c in cells]
                    while texts and not texts[-1].strip():
                        texts.pop()               # read_only pads to max_col
                    lay = F.classify_sheet(texts)
                    if lay:
                        if lay in seen_layouts:
                            # Two Food Log sheets would import every food twice.
                            raise duplicate(lay)
                        seen_layouts.add(lay)
                        header, layout = texts, lay
                        read_cols = read_columns(texts)
                    elif rno > MAX_PREAMBLE + 1:
                        break
                    continue
                if all(c is None or (isinstance(c, str) and not c.strip()) for c in cells):
                    # read_only fills a row-number gap with blank rows, one
                    # per missing number. A cap on the run alone is dodged by
                    # spacing data rows, so the total across sheets is capped.
                    blank_rows += 1
                    if blank_rows > MAX_BLANK_ROWS:
                        raise fail("damaged")
                    continue
                # read_only pads every row to max_col (256). Cells past the
                # header are not data: an oversized one is blanked like any
                # unread cell, never a reason to reject the row.
                capped = _cap_fields(cells, read_cols)
                if capped < 0:
                    oversize += 1
                    rows.append((rno, None))
                    continue
                if frow is not None and any(c is None and _is_formula(f) for c, f in zip(cells, frow)):
                    rows.append((rno, None))          # an uncached formula: invalid
                    continue
                blanked += capped
                cells = cells[:len(header)]       # only the header's columns are kept and counted
                rows.append((rno, cells))
                _count_cells(budget, len(cells))
                if len(rows) > MAX_ROWS:
                    raise fail("too_large_expanded")
            if header is not None:
                out.append(Table(header=header, rows=rows, member=idx, container="xlsx",
                                 encoding="xlsx", first_line=1, layout=layout,
                                 oversize_fields=oversize, blanked_fields=blanked))
    except Exception as e:  # noqa: BLE001
        if _defused(e, forbidden_exc):
            raise fail("forbidden_content") from None
        if getattr(e, "code", None) in ("too_large", "timeout", "unsupported_format", "too_many_sheets",
                                        "duplicate_table"):
            raise
        if getattr(e, "container_reason", None) == "timeout":
            raise fail("timeout") from None
        raise fail("damaged") from None
    finally:
        for w in (wb, wb_f):
            try:
                if w is not None:
                    w.close()
            except Exception:  # noqa: BLE001
                pass
    return out


def _defused(e: BaseException, kinds: tuple) -> bool:
    """Whether defusedxml refused something anywhere in the exception's
    chain. openpyxl re-raises a parse failure as a plain ValueError with the
    original as its cause."""
    seen = 0
    while e is not None and seen < 10:
        if kinds and isinstance(e, kinds):
            return True
        e = e.__cause__ or e.__context__
        seen += 1
    return False


_FORMULA_TAG = re.compile(rb"<(?:[A-Za-z0-9_]+:)?f[ >/]")


def _has_formulas(path: Path) -> bool:
    """Whether any worksheet part holds a formula element. Reads members
    already capped by XLSX_POLICY (16 MB each)."""
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            if info.filename.lower().startswith("xl/worksheets/sheet"):
                with zf.open(info) as f:
                    tail = b""
                    while chunk := f.read(1 << 20):
                        if _FORMULA_TAG.search(tail + chunk):
                            return True
                        tail = chunk[-16:]
    return False


def _is_formula(v) -> bool:
    if isinstance(v, str):
        return v.startswith("=")
    return type(v).__name__ in ("ArrayFormula", "DataTableFormula")


def _check_xlsx_members(path: Path) -> None:
    zf = K.open_zip(path, XLSX_POLICY)
    with zf:
        for info in zf.infolist():
            low = info.filename.lower()
            if _XLSX_FORBIDDEN.search(low) and not low.startswith("xl/printersettings/"):
                raise fail("forbidden_content")
        try:
            ct = zf.read("[Content_Types].xml") if "[Content_Types].xml" in zf.namelist() else b""
        except Exception:  # noqa: BLE001
            raise fail("damaged") from None
        if len(ct) > 256 * 1024:
            raise fail("damaged")
        low = ct.lower()
        if b"macroenabled" in low or b"vbaproject" in low or b"externallink" in low:
            raise fail("forbidden_content")
        K.zip_members(zf, XLSX_POLICY)


# ----------------------------------------------------------------- read --

def read(path: Path) -> Read:
    """Every table in the upload, or a refusal with §4's copy."""
    path = Path(path)
    try:
        raw_size = K.check_raw_size(path, CSV_POLICY)
    except Exception as e:  # noqa: BLE001
        if getattr(e, "container_reason", None):
            raise from_container(e) from None
        raise
    kind = kind_of(path)
    try:
        if kind == "other":
            raise fail("unsupported_format")
        if kind == "csv":
            budget = K.Budget(raw_size, compressed=False, policy=CSV_POLICY)
            data = path.read_bytes()
            budget.add(len(data))
            text, enc = decode(data)
            return Read(tables=[csv_tables(text, budget=budget, encoding=enc)], container="csv")
        if kind == "xlsx":
            _check_xlsx_members(path)
            budget = K.Budget(raw_size, compressed=True, policy=XLSX_POLICY)
            return Read(tables=_xlsx_tables(path, budget), container="xlsx")
        # A zip of CSVs.
        zf = K.open_zip(path, ZIP_POLICY)
        out = Read(container="zip")
        with zf:
            members = K.zip_members(zf, ZIP_POLICY)
            budget = K.Budget(raw_size, compressed=True, policy=ZIP_POLICY)
            seen_layouts: set = set()
            for i, info in enumerate(members):
                data = K.read_member(zf, info, budget)
                text, enc = decode(data)
                t = csv_tables(text, budget=budget, member=i, container="zip", encoding=enc)
                if t.layout is None:
                    out.other_members += 1
                    continue
                if t.layout in seen_layouts:
                    # Two Nutrition Summary files would count every meal twice.
                    raise duplicate(t.layout)
                seen_layouts.add(t.layout)
                out.tables.append(t)
        return out
    except Exception as e:  # noqa: BLE001
        if getattr(e, "container_reason", None):
            raise from_container(e) from None
        raise
