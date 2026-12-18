#!/usr/bin/env python3
"""The xlsx guards (HUD-27 N-X2–X4): defusedxml is active under openpyxl,
and entity tricks, macros and external links are refused before or while a
workbook is read.

    .venv/bin/python backend/services/imports/nutrition/test_xlsx_guard.py
"""

import io
import sys
import tempfile
import traceback
import zipfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from backend.testing.importkit import bootstrap  # noqa: E402,F401
from backend.services.imports import nutrition as N  # noqa: E402
from backend.services.imports.contract import ImportContext, ImportError as CErr  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="xlsx-guard-"))
HEADER = ["Date", "Time", "Food Name", "Serving Size", "Serving Qty", "Calories (kcal)", "Protein (g)"]


def _workbook() -> bytes:
    """A MacroFactor-shaped workbook whose strings live in
    xl/sharedStrings.xml (the kit's writer), so that part can be poisoned."""
    from backend.testing.importkit import synth
    data = synth.xlsx_bytes([("Food Log", [HEADER, [synth.XDate(46085), "08:00", "Oats", "1 cup", 1, 300, 10]])])
    assert "xl/sharedStrings.xml" in zipfile.ZipFile(io.BytesIO(data)).namelist()
    return data


def _rewrite(name, replace=None, add=None) -> Path:
    src = zipfile.ZipFile(io.BytesIO(_workbook()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            data = src.read(info)
            if replace and info.filename in replace:
                data = replace[info.filename](data)
            z.writestr(info.filename, data)
        for n, d in (add or {}).items():
            z.writestr(n, d)
    p = TMP / name
    p.write_bytes(out.getvalue())
    return p


def _code(p):
    try:
        N.parse(p, ImportContext(user_id=1, filename="x.xlsx", now=datetime(2026, 10, 10)))
    except CErr as e:
        return e.code
    return "ok"


def test_defusedxml_is_active():
    import openpyxl.reader.strings as S
    import openpyxl.worksheet._reader as W
    import openpyxl.xml as X
    import openpyxl.xml.functions as F
    assert X.DEFUSEDXML, "openpyxl is not using defusedxml: install requirements-hashed.txt"
    # lxml would bypass defusedxml's ElementTree wrappers entirely.
    assert X.LXML is False, "lxml is installed: openpyxl would parse with it, not defusedxml"
    for name, fn in (("functions.fromstring", F.fromstring), ("functions.iterparse", F.iterparse),
                     ("worksheet reader iterparse", W.iterparse),
                     ("shared strings iterparse", S.iterparse)):
        assert fn.__module__.startswith("defusedxml"), f"{name} comes from {fn.__module__}"


def _raw_error(p):
    """What openpyxl itself raises on the file, under our read options."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True, keep_links=False)
        for ws in wb.worksheets:
            for _ in ws.iter_rows(values_only=True):
                pass
        wb.close()
    except Exception as e:  # noqa: BLE001
        return e
    return None


def test_plain_workbook_reads():
    assert _code(_rewrite("ok.xlsx")) == "ok"


def _with_doctype(entity: str):
    def f(data: bytes) -> bytes:
        if b"?>" in data[:200]:
            head, rest = data.split(b"?>", 1)
            return head + b"?>" + entity.encode() + rest
        return entity.encode() + data
    return f


def test_xxe_and_billion_laughs_refused():
    xxe = '<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
    laughs = '<!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
    from defusedxml import EntitiesForbidden
    for name, ent in (("xxe", xxe), ("laughs", laughs)):
        for part in ("xl/worksheets/sheet1.xml", "xl/workbook.xml", "xl/sharedStrings.xml"):
            p = _rewrite(f"{name}.xlsx", replace={part: _with_doctype(ent)})
            raw, chain = _raw_error(p), []
            while raw is not None and len(chain) < 10:
                chain.append(raw)
                raw = raw.__cause__ or raw.__context__
            assert any(isinstance(x, EntitiesForbidden)
                       for x in chain), (name, part, [type(x).__name__ for x in chain])
            assert _code(p) == "forbidden_content", (name, part, _code(p))


def test_macros_and_links_refused():
    assert _code(_rewrite("vba.xlsx", add={"xl/vbaProject.bin": b"\x00" * 64})) == "forbidden_content"
    assert _code(_rewrite("link.xlsx", add={"xl/externalLinks/externalLink1.xml": b"<x/>"})) == "forbidden_content"
    assert _code(_rewrite("ole.xlsx", add={"xl/embeddings/oleObject1.bin": b"x"})) == "forbidden_content"
    assert _code(_rewrite("odd.xlsx", add={"xl/media/image1.png": b"x"})) == "unknown_member"


def _run():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
