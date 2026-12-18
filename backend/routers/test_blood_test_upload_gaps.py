#!/usr/bin/env python3
"""Two ways a blood-test upload can store something other than what it
showed (HUD-28 QA):

  * The flag. The upload result counts a value outside its printed range as
    flagged even when the lab (or the AI read) gave no H/L, but storage keeps
    only the lab's own flag. So an AI read of "Hemoglobin 13.1, range
    13.5-17.5" says "1 outside the lab's range" on the result screen and is
    missing from /api/blood/flagged and from the result screen's own
    flagged list. What is stored must be what was shown.
  * The pages. The AI read is sent at most BLOOD_TEST_VISION_MAX_PAGES (10)
    pages, while the sandbox accepts 30. A 15-page report was stored from
    its first 10 pages with nothing said, and the prompt told the model to
    "read all of them". A partial read must fail loudly or say so.

`python backend/routers/test_blood_test_upload_gaps.py`. No database and no
Claude: the existing upload harness, plus the real PDF sandbox for the page
count.
"""

import asyncio
import contextlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from fastapi import HTTPException  # noqa: E402

from backend.routers import test_blood_test_upload as base  # noqa: E402
from backend.routers import upload as up  # noqa: E402
from backend.services import claude_extract as cx  # noqa: E402
from backend.middleware import rate_limit  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def test_stored_flag_is_the_flag_shown():
    rows = base._rows(10)
    rows[2] = dict(name="Haemoglobin", value=131, unit="g/L", range_low=135, range_high=175)
    with base.harness([], rows) as (conn, _):
        res = base.upload()
    shown = {m.name: m.flag for m in res.results}
    stored = {p[1]: p[7] for _, p in conn.inserts("blood_test_results")}
    check("flag: result shows Hemoglobin low", shown.get("Hemoglobin") == "L", shown)
    check("flag: stored flag matches the result", stored.get("Hemoglobin") == shown.get("Hemoglobin"),
          f"shown {shown.get('Hemoglobin')!r}, stored {stored.get('Hemoglobin')!r}")
    check("flag: flagged_count agrees with stored flags",
          res.flagged_count == sum(1 for f in stored.values() if f), (res.flagged_count, stored))


def test_numeric_rows_store_no_value_text():
    """HUD-389: m236's value_text is written (NULL) with every row. The
    validator drops a result with no number before storage, so a text-only
    row can't reach the insert yet (follow-up HUD-401); the helper's own
    cases are in migrations/test_m236_blood_result_value_text.py."""
    with base.harness(base._rows(10)) as (conn, _):
        base.upload()
    rows = conn.inserts("blood_test_results")
    check("value_text: rows were stored", len(rows) == 10, len(rows))
    for sql, p in rows:
        cols = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
        if "value_text" not in cols:
            check("value_text: column is in the insert", False, cols)
            return
        check("value_text: NULL on a numeric row", p[cols.index("value_text")] is None, p)


def _insert_of(conn, name):
    for sql, p in conn.inserts("blood_test_results"):
        cols = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
        if p[cols.index("biomarker_name")] == name or p[cols.index("original_name")] == name:
            return dict(zip(cols, p))
    return None


def test_qualitative_rows_are_stored_with_their_words():
    """HUD-401: a serology result printed in words reaches blood_test_results
    as value NULL with the words in value_text, on both read paths."""
    for path in ("rules", "ai"):
        rows = base._rows(10)
        # The AI read returns the words as the value; the rule parser as value_text.
        rows.append(dict(name="HIV Ag/Ab", value=None if path == "rules" else "Non Reactive",
                         value_text="Non Reactive" if path == "rules" else None, unit=None))
        rows.append(dict(name="Hep B Surface Ag", value="Reactive", value_text=None, unit=None, flag="A"))
        rows.append(dict(name="HBsAg", value="Reactive", value_text=None, unit=None, flag="H"))
        args = (rows, None) if path == "rules" else ([], rows)
        with base.harness(*args) as (conn, _):
            res = base.upload()
        hiv, hep = _insert_of(conn, "HIV Ag/Ab"), _insert_of(conn, "Hep B Surface Ag")
        check(f"qualitative {path}: both rows stored", hiv is not None and hep is not None, [
            p[1] for _, p in conn.inserts("blood_test_results")])
        if hiv is None or hep is None:
            continue
        check(f"qualitative {path}: no value, words kept",
              hiv["value"] is None and hiv["value_text"] == "Non Reactive", hiv)
        check(f"qualitative {path}: AI-style string value kept as words",
              hep["value"] is None and hep["value_text"] == "Reactive" and hep["flag"] == "A", hep)
        check(f"qualitative {path}: a lab H on words is stored as abnormal, not High",
              _insert_of(conn, "HBsAg")["flag"] == "A", _insert_of(conn, "HBsAg"))
        check(f"qualitative {path}: not counted as dropped", not res.dropped_count, res.dropped_count)


def _pdf(pages: int) -> bytes:
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", None,
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for i in range(pages):
        s = b"BT /F1 12 Tf 72 720 Td (Screening page %d) Tj ET" % (i + 1)
        objs.append(b"<< /Length %d >>\nstream\n" % len(s) + s + b"\nendstream")
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                    b"/Resources << /Font << /F1 3 0 R >> >> >>" % len(objs))
        kids.append(len(objs))
    objs[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), pages)
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out)); out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)
    return bytes(out)


def test_ai_read_of_a_long_report_is_not_silently_partial():
    pages_sent = []

    async def fake_extract(prompt, images, **kw):
        pages_sent.append(len(images))
        return json.dumps({"lab_name": "X", "test_date": "2026-09-01", "biomarkers": base._rows(10)})

    conn = base.FakeConn()
    saved = (cx.extract_with_images, up.get_db_context)
    cx.extract_with_images = fake_extract
    up.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    rate_limit._counter._hits.clear()
    try:
        f = base.FakeFile(); f.filename = "long.pdf"; f.content = _pdf(15)
        try:
            res = asyncio.run(up.upload_blood_test(file=f, user=base.FakeUser()))
        except HTTPException:
            res = None
    finally:
        cx.extract_with_images, up.get_db_context = saved
    read_all = bool(pages_sent) and pages_sent[0] == 15
    refused = res is None and not conn.inserts("blood_test_reports")
    said_so = res is not None and any("page" in k for k in type(res).model_fields if getattr(res, k, None))
    check("pages: a 15-page report is read in full, refused, or labeled as partial",
          read_all or refused or said_so, f"pages sent to the AI: {pages_sent}; stored: {res is not None}")


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
