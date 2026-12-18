#!/usr/bin/env python3
"""HUD-117: the blank-row run cap, the field cap on read columns only, and
the workbook sheet cap.

  1. openpyxl's read-only mode fills a row-number gap with blank rows. One
     `<row r="1048576">` after a header, or data rows spaced 1,000 numbers
     apart, cost ~5 s of CPU per sheet; now more than MAX_BLANK_ROWS blank
     rows after the headers, across every sheet, refuses the file as damaged.
  2. The 1 KB field cap binds on the columns parse reads (the ones
     `formats.map_columns` maps). Any other oversized cell (a long MFP day
     note) is blanked and counted, never stored and never a refusal.
  3. A workbook may have MAX_SHEETS sheets; one more is refused with its own
     code. A workbook or an MFP zip has at most one table per layout
     (`duplicate_table`).

    .venv/bin/python backend/services/imports/nutrition/test_caps_hud117.py
"""

import csv
import dataclasses
import importlib
import io
import json
import re
import sys
import tempfile
import time
import traceback
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
from backend.testing.importkit import bootstrap  # noqa: E402,F401 — hermetic first
from backend.testing.importkit import synth  # noqa: E402
from backend.services.imports import nutrition as N  # noqa: E402
from backend.services.imports.contract import (  # noqa: E402
    ImportContext, ImportError as CErr, MalformedInput, UnsupportedFormat)

R = importlib.import_module("backend.services.imports.nutrition.read")
P = importlib.import_module("backend.services.imports.nutrition.parse")
F = importlib.import_module("backend.services.imports.nutrition.formats")

TMP = Path(tempfile.mkdtemp(prefix="nutrition-hud117-"))
NOW = datetime(2026, 10, 10, 12, 0)
SENTINEL = "SENTINEL-NOTE-" + "q" * (1500 - len("SENTINEL-NOTE-"))
assert len(SENTINEL) == 1500
WALL_LIMIT = 2.0
TIMINGS: dict = {}


def ctx():
    return ImportContext(user_id=4242, filename="upload", now=NOW, options={})


def put(name, text=None, data=None) -> Path:
    p = TMP / name
    p.write_bytes(data if data is not None else text.encode("utf-8"))
    return p


def parse(p):
    return N.parse(p, ctx())


def refusal(p):
    try:
        parse(p)
    except CErr as e:
        return e
    return None


def serialized(res) -> str:
    return json.dumps(dataclasses.asdict(res), default=str) + repr(res)


def _csv(rows) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


# ------------------------------------------------------------------ CSV --

SUMMARY_HEADER = ["Date", "Meal", "Calories", "Fat (g)", "Protein (g)", "Carbohydrates (g)", "Note"]
DIARY_HEADER = ["Date", "Meal", "Time", "Food Name", "Serving", "Calories", "Fat (g)", "Protein (g)",
                "Carbohydrates (g)", "Note"]
MEALS = ("Breakfast", "Lunch", "Dinner", "Snacks")


def summary_rows(days: int, note_day: int = -1):
    rows = []
    for d in range(days):
        day = f"2026-{1 + d // 28:02d}-{1 + d % 28:02d}"
        for i, m in enumerate(MEALS):
            note = SENTINEL if (d == note_day and i == 0) else "ok"
            rows.append([day, m, str(300 + i * 100), "10", "20", "30", note])
    return rows


def diary_rows(days: int, note_day: int = -1):
    rows = []
    for d in range(days):
        day = f"2026-{1 + d // 28:02d}-{1 + d % 28:02d}"
        for i, m in enumerate(MEALS):
            note = SENTINEL if (d == note_day and i == 0) else ""
            rows.append([day, m, f"{8 + i * 3:02d}:00", f"Food {i}", "1 serving", str(200 + i * 50), "5", "10",
                         "20", note])
    return rows


def test_mfp_summary_long_note_imports():
    rows = summary_rows(5, note_day=2)
    res = parse(put("summary_note.csv", _csv([SUMMARY_HEADER] + rows)))
    assert res.summary.stored == len(rows) and not res.summary.skipped, (res.summary.stored, res.summary.skipped)
    assert res.summary.detected["blanked_fields"] == 1, res.summary.detected.get("blanked_fields")
    assert SENTINEL[:40] not in serialized(res)


def test_mfp_food_diary_long_note_imports():
    rows = diary_rows(5, note_day=0)
    res = parse(put("diary_note.csv", _csv([DIARY_HEADER] + rows)))
    assert res.summary.stored == len(rows) and not res.summary.skipped, (res.summary.stored, res.summary.skipped)
    assert res.summary.detected["blanked_fields"] == 1
    assert SENTINEL[:40] not in serialized(res)


def test_mfp_zip_long_note_imports():
    rows = summary_rows(5, note_day=1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Nutrition-Summary-2026-01-01-to-2026-01-05.csv", _csv([SUMMARY_HEADER] + rows))
    res = parse(put("note.zip", data=buf.getvalue()))
    assert res.summary.stored == len(rows) and res.summary.detected["blanked_fields"] == 1
    assert SENTINEL[:40] not in serialized(res)


def test_no_blanked_key_without_blanking():
    res = parse(put("plain.csv", _csv([SUMMARY_HEADER] + summary_rows(3))))
    assert "blanked_fields" not in res.summary.detected


def test_oversized_read_column_is_still_invalid():
    for col in ("Date", "Meal", "Food Name", "Calories"):
        ci = DIARY_HEADER.index(col)
        # 30 days × 4 = 120 rows: one invalid row is under 1%, so it imports.
        rows = diary_rows(30)
        rows[5][ci] = "x" * 1500
        res = parse(put(f"big_{ci}.csv", _csv([DIARY_HEADER] + rows)))
        assert res.summary.skipped == {"invalid_row": 1}, (col, res.summary.skipped)
        assert res.summary.stored == len(rows) - 1, col
        assert "blanked_fields" not in res.summary.detected, col
        assert "x" * 1100 not in serialized(res), col
        # 5 days × 4 = 20 rows: one invalid row is 5%, so the file fails.
        rows = diary_rows(5)
        rows[3][ci] = "x" * 1500
        e = refusal(put(f"small_{ci}.csv", _csv([DIARY_HEADER] + rows)))
        assert isinstance(e, MalformedInput) and e.code == "invalid_rows", (col, e and e.code)


def test_duplicate_read_column():
    header = ["Date", "Meal", "Calories", "Fat (g)", "Protein (g)", "Carbohydrates (g)", "Calories"]
    assert R.read_columns(header) == {0, 1, 2, 3, 4, 5}, R.read_columns(header)
    rows = [r[:6] + ["1"] for r in summary_rows(30)]
    rows[0][6] = "9" * 1500                      # the duplicate: blanked
    res = parse(put("dup_second.csv", _csv([header] + rows)))
    assert res.summary.stored == len(rows) and res.summary.detected["blanked_fields"] == 1
    rows = [r[:6] + ["1"] for r in summary_rows(30)]
    rows[0][2] = "9" * 1500                      # the first, which is read: rejected
    res = parse(put("dup_first.csv", _csv([header] + rows)))
    assert res.summary.skipped == {"invalid_row": 1}, res.summary.skipped


def test_unaccepted_unit_column_is_unread():
    # "Protein (oz)" is not a unit parse accepts, so it is not read (W4).
    header = ["Date", "Meal", "Calories", "Fat (g)", "Protein (oz)", "Carbohydrates (g)"]
    rows = [r[:6] for r in summary_rows(30)]
    rows[0][4] = "7" * 1500
    res = parse(put("unit.csv", _csv([header] + rows)))
    assert res.summary.stored == len(rows) and res.summary.detected["blanked_fields"] == 1


def test_oversized_past_header_width_is_blanked():
    rows = [r[:6] for r in summary_rows(5)]
    rows[2] = rows[2] + [SENTINEL]
    res = parse(put("past.csv", _csv([SUMMARY_HEADER[:6]] + rows)))
    assert res.summary.stored == len(rows) and res.summary.detected["blanked_fields"] == 1
    assert SENTINEL[:40] not in serialized(res)


def test_unread_record_over_16kb_is_damaged():
    rows = summary_rows(5)
    rows[0][6] = "n" * (17 * 1024)
    e = refusal(put("huge_note.csv", _csv([SUMMARY_HEADER] + rows)))
    assert isinstance(e, MalformedInput) and e.code == "damaged", e and e.code
    assert R.MAX_RECORD_CHARS == 16 * 1024 and R.MAX_FIELD_CHARS == 1024


def test_field_size_limit_unchanged():
    before = csv.field_size_limit()
    parse(put("fsl.csv", _csv([SUMMARY_HEADER] + summary_rows(5, note_day=1))))
    refusal(put("fsl_big.csv", _csv([SUMMARY_HEADER] + [r[:6] + ["n" * 17000] for r in summary_rows(2)])))
    assert csv.field_size_limit() == before, (before, csv.field_size_limit())


class _Recording(list):
    """A row that records every index read from it. Iterating reads every
    cell, so it records them all."""
    seen: set = set()

    def __getitem__(self, i):
        if isinstance(i, slice):
            _Recording.seen.update(range(*i.indices(len(self))))
        else:
            _Recording.seen.add(i if i >= 0 else len(self) + i)
        return list.__getitem__(self, i)

    def __iter__(self):
        _Recording.seen.update(range(len(self)))
        return list.__iter__(self)


def test_parse_reads_only_read_columns():
    """The proof that blanking an unread cell can't change a result: run
    parse on every committed layout fixture with each row recording the
    indexes parse reads, and check they are a subset of read_columns."""
    real_read = P.read
    layouts, violations, files = set(), [], 0

    def recording_read(path):
        r = real_read(path)
        for t in r.tables:
            if not t.layout:
                continue
            allowed = R.read_columns(t.header)
            assert allowed == set(F.map_columns(t.header).index.values())
            t.rows = [(ln, None if cells is None else _Recording(cells)) for ln, cells in t.rows]
            t._allowed = allowed
        recording_read.last = r
        return r

    fixtures = sorted(p for p in (ROOT / "fixtures/imports/nutrition").glob("*/input.*")
                      if not p.parent.name.startswith("real_"))
    assert fixtures, "no fixtures found"
    P.read = recording_read
    try:
        for f in fixtures:
            _Recording.seen = set()
            recording_read.last = None
            try:
                N.parse(f, ctx())
            except CErr:
                pass
            r = recording_read.last
            if r is None:
                continue
            files += 1
            tables = [t for t in r.tables if t.layout]
            layouts.update(t.layout for t in tables)
            allowed = set().union(*(t._allowed for t in tables)) if tables else set()
            if not _Recording.seen <= allowed:
                violations.append((f.parent.name, sorted(_Recording.seen - allowed)))
    finally:
        P.read = real_read
    assert not violations, violations
    assert layouts == set(F.LAYOUTS), set(F.LAYOUTS) - layouts
    assert files >= 20, files


def test_parse_reads_only_read_columns_per_table():
    """Same proof, table by table, on a file with two layouts of different
    widths (an MFP zip with a food diary and a summary)."""
    real_read = P.read
    seen_by_table: dict = {}

    class Rec(list):
        def __init__(self, cells, key):
            super().__init__(cells)
            self.key = key

        def __getitem__(self, i):
            seen_by_table.setdefault(self.key, set()).add(i)
            return list.__getitem__(self, i)

        def __iter__(self):
            seen_by_table.setdefault(self.key, set()).update(range(len(self)))
            return list.__iter__(self)

    allowed: dict = {}

    def rec_read(path):
        r = real_read(path)
        for k, t in enumerate(r.tables):
            allowed[k] = R.read_columns(t.header)
            t.rows = [(ln, None if c is None else Rec(c, k)) for ln, c in t.rows]
        return r

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("food_diary.csv", _csv([DIARY_HEADER] + diary_rows(3)))
        z.writestr("Nutrition-Summary.csv", _csv([SUMMARY_HEADER] + summary_rows(5)))
    p = put("two.zip", data=buf.getvalue())
    P.read = rec_read
    try:
        N.parse(p, ctx())
    finally:
        P.read = real_read
    assert seen_by_table and all(seen_by_table[k] <= allowed[k] for k in seen_by_table), (seen_by_table, allowed)


# ----------------------------------------------------------------- xlsx --

MF_HEADER = ["Date", "Time", "Food Name", "Serving Size", "Serving Qty", "Calories (kcal)", "Protein (g)", "Notes"]


def mf_rows(n=5, note=None):
    return [[synth.XDate(46085 + i // 3), synth.XTime(0.3 + (i % 3) * 0.1), f"Food {i}", "1 cup", 1,
             300 + i, 10, note if (note and i == 0) else None] for i in range(n)]


def _with_gap(data: bytes, sheets=None, row=1048576, cells=None) -> bytes:
    """The probe's construction: a cell at row `row` in each sheet, so
    read-only openpyxl yields a blank row for every missing number.
    `cells` replaces the one inline-string cell."""
    cells = cells or f'<c r="A{row}" t="inlineStr"><is><t>x</t></is></c>'
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            d = src.read(info)
            m = re.match(r"xl/worksheets/sheet(\d+)\.xml$", info.filename)
            if m and (sheets is None or int(m.group(1)) in sheets):
                d = d.replace(b"</sheetData>", f'<row r="{row}">{cells}</row></sheetData>'.encode())
            z.writestr(info, d)
    return out.getvalue()


def _with_sheet_rels(data: bytes) -> bytes:
    """Add an (empty) relationships part for every worksheet, as Excel does
    when a sheet has comments, drawings or print settings."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    rels = (b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.'
            b'openxmlformats.org/package/2006/relationships"/>')
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            z.writestr(info, src.read(info))
            m = re.match(r"xl/worksheets/sheet(\d+)\.xml$", info.filename)
            if m:
                z.writestr(f"xl/worksheets/_rels/sheet{m.group(1)}.xml.rels", rels)
    return out.getvalue()


def _timed_refusal(name, data):
    p = put(name, data=data)
    # CPU time, not wall time: the refusal runs in this process, and a wall
    # limit failed the ship gate whenever other sessions loaded the box (HUD-152).
    t = time.process_time()
    e = refusal(p)
    dt = time.process_time() - t
    TIMINGS[name] = (dt, len(data), e.code if e else "accepted")
    return e, dt


def _other(i):
    return (f"Weight {i}", [["Date", "Weight (kg)"], [synth.XDate(46085), 80]])


def test_gap_row_one_sheet_refused_fast():
    data = _with_gap(synth.xlsx_bytes([("Food Log", [MF_HEADER] + mf_rows())]))
    e, dt = _timed_refusal("gap1.xlsx", data)
    assert e is not None and e.code == "damaged", e and e.code
    assert dt < WALL_LIMIT, dt


def test_gap_row_on_every_sheet_refused_fast():
    n = R.MAX_SHEETS
    # Every sheet a Food Log: the first is refused on its blank run.
    e, dt = _timed_refusal("gap_all_foodlog.xlsx", _with_gap(synth.xlsx_bytes(
        [(f"Food Log {i}", [MF_HEADER] + mf_rows()) for i in range(n)])))
    assert e is not None and e.code == "damaged" and dt < WALL_LIMIT, (e and e.code, dt)
    # Non-matching sheets first, each with a gap before any header, then a
    # Quick Export and a Food Log with gaps: the pre-header cap stops the
    # others after a few rows.
    quick = ("Quick Export", [["Date", "Calories (kcal)", "Protein (g)", "Expenditure", "Trend Weight (kg)"],
                              [synth.XDate(46085), 2000, 100, 2500, 80]])
    sheets = [_other(i) for i in range(n - 2)] + [quick, ("Food Log", [MF_HEADER] + mf_rows())]
    e, dt = _timed_refusal("gap_all_mixed.xlsx", _with_gap(synth.xlsx_bytes(sheets)))
    assert e is not None and e.code == "damaged" and dt < WALL_LIMIT, (e and e.code, dt)


def _late_row(r) -> str:
    """A valid Food Log row at row number `r`."""
    return (f'<c r="A{r}" s="1"><v>46090</v></c><c r="B{r}" s="2"><v>0.5</v></c>'
            f'<c r="C{r}" t="inlineStr"><is><t>Late</t></is></c><c r="F{r}"><v>100</v></c>')


def test_blank_rows_boundary():
    rows = mf_rows(5)
    base = synth.xlsx_bytes([("Food Log", [MF_HEADER] + rows)])
    last = len(rows) + 1                         # the last data row's number
    ok_row = last + R.MAX_BLANK_ROWS + 1         # exactly MAX_BLANK_ROWS blank rows before it
    res = parse(put("blank_ok.xlsx", data=_with_gap(base, row=ok_row, cells=_late_row(ok_row))))
    assert res.summary.parsed == len(rows) + 1 and res.summary.stored == len(rows) + 1, \
        (res.summary.parsed, res.summary.skipped)
    bad_row = ok_row + 1
    e = refusal(put("blank_bad.xlsx", data=_with_gap(base, row=bad_row, cells=_late_row(bad_row))))
    assert e is not None and e.code == "damaged", e and e.code


def _spaced(data: bytes, sheet: int, n: int, step: int, first: int) -> bytes:
    """probe3's construction: `n` one-cell rows `step` numbers apart, from
    row `first`, so each is preceded by `step - 1` filled-in blank rows."""
    spaced = "".join(f'<row r="{first + k * step}"><c r="A{first + k * step}" t="inlineStr"><is><t>x</t>'
                     f'</is></c></row>' for k in range(n)).encode()
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            d = src.read(info)
            if info.filename == f"xl/worksheets/sheet{sheet}.xml":
                d = d.replace(b"</sheetData>", spaced + b"</sheetData>")
            z.writestr(info, d)
    return out.getvalue()


def test_spaced_rows_refused_fast():
    """Data rows every 1,000 row numbers dodged a cap on the run alone:
    1,000 of them took 5 s and were accepted."""
    for n_sheets in (1, R.MAX_SHEETS):
        for n_rows in (1000, 30000):
            data = _spaced(synth.xlsx_bytes([("Food Log", [MF_HEADER])] + [_other(i) for i in range(n_sheets - 1)]),
                           1, n_rows, 1000, 2)
            e, dt = _timed_refusal(f"spaced_{n_sheets}x{n_rows}.xlsx", data)
            assert e is not None and e.code == "damaged" and dt < WALL_LIMIT, (n_sheets, n_rows, e and e.code, dt)


def test_blank_rows_are_summed_across_sheets():
    """A Food Log and a Quick Export, each under the cap alone, over it
    together."""
    quick = ("Quick Export", [["Date", "Calories (kcal)", "Protein (g)", "Expenditure", "Trend Weight (kg)"],
                              [synth.XDate(46090), 2000, 100, 2500, 80]])
    half = R.MAX_BLANK_ROWS // 2
    base = synth.xlsx_bytes([("Food Log", [MF_HEADER] + mf_rows(5)), quick])
    # Food Log: data ends at row 6, one row at 6 + half + 1 (half blanks).
    # Quick Export: data ends at row 2, one row at 2 + half + 1 (half blanks): exactly the cap.
    a = 6 + half + 1
    b = 2 + half + 1
    ok = _with_gap(_with_gap(base, sheets={1}, row=a, cells=_late_row(a)), sheets={2}, row=b,
                   cells=f'<c r="A{b}" s="1"><v>46091</v></c><c r="B{b}"><v>1900</v></c>'
                         f'<c r="C{b}"><v>90</v></c>')
    res = parse(put("sum_ok.xlsx", data=ok))
    assert res.summary.detected["layouts"] == ["macrofactor_food_log", "macrofactor_quick"], res.summary.detected
    b += 1
    bad = _with_gap(_with_gap(base, sheets={1}, row=a, cells=_late_row(a)), sheets={2}, row=b,
                    cells=f'<c r="A{b}" s="1"><v>46091</v></c><c r="B{b}"><v>1900</v></c>'
                          f'<c r="C{b}"><v>90</v></c>')
    e = refusal(put("sum_bad.xlsx", data=bad))
    assert e is not None and e.code == "damaged", e and e.code


def test_xlsx_unread_oversized_cell_is_blanked():
    res = parse(put("mf_note.xlsx", data=synth.xlsx_bytes([("Food Log", [MF_HEADER] + mf_rows(5, SENTINEL))])))
    assert res.summary.stored == 5 and res.summary.detected["blanked_fields"] == 1, \
        (res.summary.stored, res.summary.skipped, res.summary.detected.get("blanked_fields"))
    assert SENTINEL[:40] not in serialized(res)


def test_xlsx_padded_column_past_header_is_blanked():
    rows = mf_rows(5)
    rows[1] = rows[1] + [None, None, SENTINEL]   # column K, past the 8-column header
    res = parse(put("mf_past.xlsx", data=synth.xlsx_bytes([("Food Log", [MF_HEADER] + rows)])))
    assert res.summary.stored == 5 and res.summary.detected["blanked_fields"] == 1, \
        (res.summary.stored, res.summary.skipped)
    assert SENTINEL[:40] not in serialized(res)


def test_xlsx_oversized_read_cell_is_invalid():
    rows = mf_rows(120)
    rows[3][2] = "F" * 1500                       # Food Name
    res = parse(put("mf_bigname.xlsx", data=synth.xlsx_bytes([("Food Log", [MF_HEADER] + rows)])))
    assert res.summary.skipped == {"invalid_row": 1} and res.summary.stored == 119, res.summary.skipped
    rows = mf_rows(5)
    rows[3][2] = "F" * 1500
    e = refusal(put("mf_bigname_small.xlsx", data=synth.xlsx_bytes([("Food Log", [MF_HEADER] + rows)])))
    assert e is not None and e.code == "invalid_rows", e and e.code


def test_max_sheets_with_rels_import():
    n = R.MAX_SHEETS
    assert n == 32
    data = _with_sheet_rels(synth.xlsx_bytes([("Food Log", [MF_HEADER] + mf_rows())]
                                             + [_other(i) for i in range(n - 1)]))
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert sum(1 for x in names if x.startswith("xl/worksheets/_rels/")) == n
    assert len(names) <= R.XLSX_POLICY.max_zip_entries, len(names)
    res = parse(put("sheets32.xlsx", data=data))
    assert res.summary.stored == 5 and res.summary.detected["layouts"] == ["macrofactor_food_log"]


def test_one_sheet_over_the_cap_refused_with_its_own_code():
    n = R.MAX_SHEETS + 1
    data = _with_sheet_rels(synth.xlsx_bytes([("Food Log", [MF_HEADER] + mf_rows())]
                                             + [_other(i) for i in range(n - 1)]))
    e = refusal(put("sheets33.xlsx", data=data))
    assert isinstance(e, UnsupportedFormat) and e.code == "too_many_sheets", e and e.code
    assert str(e) == N.COPY["too_many_sheets"].format(max_sheets=R.MAX_SHEETS), str(e)
    assert f"more than {R.MAX_SHEETS} sheets" in str(e) and "{" not in str(e), str(e)
    assert "too_many_sheets" in N.CODES


def test_two_food_log_sheets_refused():
    data = synth.xlsx_bytes([("Food Log", [MF_HEADER] + mf_rows()), ("Food Log 2", [MF_HEADER] + mf_rows())])
    e = refusal(put("two_logs.xlsx", data=data))
    assert isinstance(e, MalformedInput) and e.code == "duplicate_table", e and e.code
    assert str(e) == "This file has two Food Logs. Export the Food Log once and upload that file.", str(e)


def test_two_quick_export_sheets_refused_by_name():
    def quick(name):
        return (name, [["Date", "Calories (kcal)", "Protein (g)", "Expenditure", "Trend Weight (kg)"],
                       [synth.XDate(46090), 2000, 100, 2500, 80]])
    e = refusal(put("two_quick.xlsx", data=synth.xlsx_bytes([quick("Quick Export"), quick("Quick Export 2")])))
    assert isinstance(e, MalformedInput) and e.code == "duplicate_table", e and e.code
    assert str(e) == "This file has two Quick Exports. Export the Quick Export once and upload that file.", str(e)


def _zip_of(members, name) -> Path:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, text in members:
            z.writestr(n, text)
    return put(name, data=buf.getvalue())


def test_mfp_zip_with_two_food_diaries_refused_by_name():
    diary = _csv([DIARY_HEADER] + diary_rows(3))
    e = refusal(_zip_of([("food_diary.csv", diary), ("food_diary (1).csv", diary)], "two_diaries.zip"))
    assert isinstance(e, MalformedInput) and e.code == "duplicate_table", e and e.code
    assert str(e) == "This zip has two food diaries. Upload each MyFitnessPal export on its own.", str(e)


def test_other_duplicate_layout_gets_the_plain_sentence():
    crono = ("Date,Group,Energy (kcal),Protein (g),Carbs (g),Fat (g),Completed\n"
             "2026-02-01,Breakfast,500,20,60,10,true\n2026-02-01,Lunch,700,30,80,20,true\n")
    e = refusal(_zip_of([("dailysummary.csv", crono), ("dailysummary (1).csv", crono)], "two_crono.zip"))
    assert isinstance(e, MalformedInput) and e.code == "duplicate_table", e and e.code
    assert str(e) == "This file has the same table twice. Export it once and upload that file.", str(e)
    from backend.services.imports.nutrition import errors as E
    assert set(E.DUPLICATE_COPY_OF) <= set(F.LAYOUTS)


REAL_MFP_SUMMARY = ROOT / "fixtures/imports/nutrition/real_mfp_summary/input.csv"
MFP_REAL_HEADER = ["Date", "Meal", "Calories", "Fat (g)", "Saturated Fat", "Polyunsaturated Fat",
                   "Monounsaturated Fat", "Trans Fat", "Cholesterol", "Sodium (mg)", "Potassium",
                   "Carbohydrates (g)", "Fiber", "Sugar", "Protein (g)", "Vitamin A", "Vitamin C", "Calcium",
                   "Iron", "Note"]


def _zip_twice(text: bytes, name: str) -> Path:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Nutrition-Summary-2025-09-01-to-2025-09-07.csv", text)
        z.writestr("Nutrition-Summary-2025-09-01-to-2025-09-07 (1).csv", text)
    return put(name, data=buf.getvalue())


def test_mfp_zip_with_two_summaries_refused():
    """Two copies of one Nutrition Summary imported as two tables and
    doubled every meal (21 rows became 42)."""
    rows = [[f"2025-09-0{1 + d}", m, "500", "20"] + ["0"] * 15 + ["SYNTHETIC FIXTURE"]
            for d in range(5) for m in MEALS]
    sources = [("synthetic", _csv([MFP_REAL_HEADER] + rows).encode())]
    # The HUD-64 real-layout fixture, once it is on main.
    if REAL_MFP_SUMMARY.exists():
        sources.append(("real_mfp_summary", REAL_MFP_SUMMARY.read_bytes()))
    for label, text in sources:
        once = put(f"once_{label}.csv", data=text)
        assert parse(once).summary.stored > 0, label
        e = refusal(_zip_twice(text, f"twice_{label}.zip"))
        assert isinstance(e, MalformedInput) and e.code == "duplicate_table", (label, e and e.code)
        assert str(e) == "This zip has two nutrition summaries. Upload each MyFitnessPal export on its own.", \
            str(e)
        assert N.detect(_zip_twice(text, f"twice_{label}_d.zip"), b"") is None


def test_mfp_zip_summary_and_diary_still_import():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("food_diary.csv", _csv([DIARY_HEADER] + diary_rows(3)))
        z.writestr("Nutrition-Summary.csv", _csv([SUMMARY_HEADER] + summary_rows(5)))
    res = parse(put("diary_and_summary.zip", data=buf.getvalue()))
    assert res.summary.detected["layouts"] == ["mfp_food_diary", "mfp_nutrition_summary"], \
        res.summary.detected["layouts"]


def test_food_log_and_quick_export_still_import():
    quick = ("Quick Export", [["Date", "Calories (kcal)", "Protein (g)", "Expenditure", "Trend Weight (kg)"],
                              [synth.XDate(46090), 2000, 100, 2500, 80]])
    res = parse(put("both.xlsx", data=synth.xlsx_bytes([("Food Log", [MF_HEADER] + mf_rows()), quick])))
    assert res.summary.detected["layouts"] == ["macrofactor_food_log", "macrofactor_quick"], \
        res.summary.detected["layouts"]


def test_funnel_takes_the_new_code_and_bucket():
    from backend.services import funnel
    assert "too_many_sheets" in funnel.NUTRITION_REASONS and "duplicate_table" in funnel.NUTRITION_REASONS
    assert "duplicate_table" in N.CODES and not any(c.startswith("duplicate_") and c != "duplicate_table"
                                                     for c in N.CODES)
    assert "blanked_bucket" in funnel.EVENT_PROPS["nutrition_import_completed"]
    sent = []
    real = funnel.track
    funnel.track = lambda uid, event, **props: sent.append((event, props))
    try:
        funnel.nutrition_import_event(1, "nutrition_import_completed", vendor="myfitnesspal", container="csv",
                                      rows_bucket="6-20", blanked_bucket=funnel.count_bucket(3))
        funnel.nutrition_import_event(1, "nutrition_import_completed", vendor="myfitnesspal", container="csv",
                                      blanked_bucket=SENTINEL)
    finally:
        funnel.track = real
    assert sent[0][1]["blanked_bucket"] == "1-5", sent
    assert "blanked_bucket" not in sent[1][1], "a value outside the buckets must be dropped"


def _run():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}")
            traceback.print_exc()
    for name, (dt, size, code) in TIMINGS.items():
        print(f"  timing {name}: {dt:.3f}s cpu, {size:,} bytes, {code}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
