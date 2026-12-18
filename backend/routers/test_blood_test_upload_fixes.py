#!/usr/bin/env python3
"""HUD-28 final fixes to the blood-test upload handler and the PDF sandbox.

  * The parse check is a coverage check: unparsed candidate rows count, and
    only the corpus-checked US layouts may be thin (columnar no longer is).
  * Rule-parsed rows get unit resolution before storage, and the m162
    columns (value_comparator, unit_inferred) are written only when they exist.
  * One malformed AI row costs that row, not the read (security F3).
  * One upload in flight per person, and a bounded wait for a sandbox slot
    (security F4).
  * The body size is checked from Content-Length before the body is read
    (security F5).
  * A PDF whose pages can't be loaded is unreadable, not an outage (F2).
  * A PDF too long for one AI read is refused, not read in part.

`python backend/routers/test_blood_test_upload_fixes.py`. No database and no
Claude: the existing upload harness, plus the real sandbox where a test says.
"""

import asyncio
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import test_blood_test_upload as base  # noqa: E402
from backend.routers import upload as up  # noqa: E402
from backend.services import blood_test_validation as btv  # noqa: E402
from backend.services import pdf_sandbox as ps  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def _code(err):
    return getattr(err, "code", None)


# --- 1. the parse check -------------------------------------------------------

def test_parse_check_is_a_coverage_check():
    wrong = up._text_parse_looks_wrong
    check("thin columnar parse is wrong", wrong(base._rows(3), "columnar"))
    check("thin alderley parse is wrong", wrong(base._rows(5), "alderley"))
    check("thin unknown parse is wrong", wrong(base._rows(5), "unknown"))
    check("thin parse with no layout is wrong", wrong(base._rows(5), None))
    check("3-row Quest panel, nothing unparsed, is fine", not wrong(base._rows(3), "quest", 0))
    check("Quest with 20 unparsed rows is wrong", wrong(base._rows(10), "quest", 20))
    check("2 unparsed beside 3 parsed is tolerated", not wrong(base._rows(3), "quest", 2))
    check("3 unparsed beside 10 parsed is wrong", wrong(base._rows(10), "quest", 3))
    many = base._rows(10) * 4      # 40 rows: 10% is 4
    check("4 unparsed beside 40 parsed is tolerated", not wrong(many, "labcorp_v2", 4))
    check("5 unparsed beside 40 parsed is wrong", wrong(many, "labcorp_v2", 5))
    check("unparsed counts in a full columnar parse", wrong(base._rows(10), "columnar", 5))
    check("a bad unparsed value reads as 0", not wrong(base._rows(10), "quest", "x"))
    for layout in ("quest", "labcorp_v1", "labcorp_v2", "labcorp_doc1", "function_health", "mychart"):
        check(f"{layout} is corpus-checked", layout in up._CORPUS_CHECKED_LAYOUTS)
    check("columnar is not corpus-checked", "columnar" not in up._CORPUS_CHECKED_LAYOUTS)
    from pipeline import blood_test_parser as bp
    check("every allowlisted layout is a parser layout",
          up._CORPUS_CHECKED_LAYOUTS <= set(bp._PARSERS), up._CORPUS_CHECKED_LAYOUTS - set(bp._PARSERS))


def test_handler_passes_unparsed_rows_through():
    with base.harness(base._rows(10), base._rows(10) * 3, layout="quest") as (conn, _):
        real = up._parse_pdf_text

        async def with_unparsed(pdf):
            r = await real(pdf)
            r["unparsed_rows"] = 20
            return r
        up._parse_pdf_text = with_unparsed
        res = base.upload()
    check("unparsed: a Quest parse that left 20 rows goes to the AI read",
          conn.vision_calls and res.parser == "ai", (conn.vision_calls, res.parser))
    with base.harness(base._rows(3), base._rows(10), layout="quest") as (conn, _):
        res = base.upload()
    check("unparsed: absent key reads as 0, 3-row Quest kept", not conn.vision_calls and res.parser == "rules")


# --- 2. rule rows: unit resolution and the m162 columns ------------------------

def test_rule_rows_are_resolved_before_storage():
    """Against the contract of blood_test_validation.resolve_rule_rows (the
    clinical branch): rows marked in place, returned in .rows, rows with no
    number in .dropped."""
    from types import SimpleNamespace
    seen = []

    def fake_resolve_rule_rows(rows, resolver=None):
        seen.append((len(rows), callable(resolver)))
        rows[0]["unresolved"] = btv.UNRESOLVED_NO_UNIT
        rows[1].update(unit_inferred=True, printed_unit=None)
        rows[2]["value_comparator"] = "<"
        rows[3]["value_comparator"] = "approx"   # not a comparator: stored as NULL
        return SimpleNamespace(rows=rows[:9], dropped=[(rows[9]["name"], "value is not a number")])

    had = getattr(btv, "resolve_rule_rows", None)
    btv.resolve_rule_rows = fake_resolve_rule_rows
    try:
        with base.harness(base._rows(10), layout="quest") as (conn, _):
            res = base.upload()
    finally:
        if had is None:
            del btv.resolve_rule_rows
        else:
            btv.resolve_rule_rows = had
    check("rules: resolve_rule_rows sees every rule row, with a resolver", seen == [(10, True)], seen)
    rows = base._result_rows(conn)
    first = rows[0]
    check("rules: an unresolved rule row is stored as printed",
          first["unresolved"] == btv.UNRESOLVED_NO_UNIT and first["canonical_id"] is None, first)
    check("rules: unit_inferred stored", rows[1].get("unit_inferred") is True and rows[0].get("unit_inferred") is False,
          [r.get("unit_inferred") for r in rows[:2]])
    check("rules: an inferred unit's original_unit is NULL", rows[1].get("original_unit") is None, rows[1])
    check("rules: a printed unit is kept as original_unit", rows[0].get("original_unit") == "mmol/L", rows[0])
    check("rules: value_comparator stored", rows[2].get("value_comparator") == "<", rows[2])
    check("rules: an unknown comparator is not stored", rows[3].get("value_comparator") is None, rows[3])
    check("rules: the response marks it", any(m.unresolved for m in res.results))
    check("rules: a row with no number is not stored", len(rows) == 9, len(rows))
    check("rules: and not counted as dropped", res.dropped_count == 0 and res.biomarkers_count == 9,
          (res.dropped_count, res.biomarkers_count))


def test_ai_rows_store_m162_columns():
    ai = base._rows(10)
    with base.harness([], ai) as (conn, _):
        base.upload()
    rows = base._result_rows(conn)
    check("ai: m162 columns written", all("value_comparator" in r and "unit_inferred" in r for r in rows))


class PreM162Conn(base.FakeConn):
    def execute(self, sql, params=()):
        if "value_comparator" in sql and sql.lstrip().startswith("SELECT"):
            self.sql.append((" ".join(sql.split()), ()))
            raise RuntimeError("column value_comparator does not exist")
        return super().execute(sql, params)


def test_store_without_m162_columns():
    import contextlib
    with base.harness([], base._rows(10)) as (_, __):
        conn = PreM162Conn()
        conn.vision_calls = []
        up.get_db_context = contextlib.contextmanager(lambda: (yield conn))
        res = base.upload()
    rows = base._result_rows(conn)
    check("pre-m162: stored", len(rows) == 10 and res.biomarkers_count == 10, len(rows))
    check("pre-m162: the new columns are not written",
          not any("value_comparator" in r or "unit_inferred" in r for r in rows))
    stmts = [s for s, _ in conn.sql]
    probe = next(i for i, s in enumerate(stmts) if "value_comparator" in s)
    first_insert = next(i for i, s in enumerate(stmts) if s.startswith("INSERT INTO blood_test_"))
    check("pre-m162: probed (and rolled back) before anything is written", probe < first_insert)


class PrincipalConn(base.FakeConn):
    """Each statement with the principal it ran under."""

    def __init__(self):
        super().__init__()
        self.under: list = []

    def execute(self, sql, params=()):
        from backend.services import db_context
        self.under.append((" ".join(sql.split()), db_context.current()))
        return super().execute(sql, params)


def test_registry_seed_is_never_the_persons_write():
    """HUD-438 (W1): the registry seed writes reference rows no person's
    transaction may write, so it runs on its own connection under
    upload.biomarker_names, before the person's work starts."""
    import contextlib
    with base.harness([], base._rows(10)) as (_, __):
        conn = PrincipalConn()
        conn.vision_calls = []
        up.get_db_context = contextlib.contextmanager(lambda: (yield conn))
        base.upload()
    seeds = [(s, who) for s, who in conn.under if s.startswith("INSERT INTO biomarker_registry")]
    check("W1: the upload seeds the registry", bool(seeds), len(conn.under))
    check("W1: every registry seed write runs under upload.biomarker_names",
          all(getattr(who, "reason", None) == "upload.biomarker_names" for _, who in seeds),
          {type(who).__name__ + ":" + str(getattr(who, "reason", who)) for _, who in seeds})
    stmts = [s for s, _ in conn.under]
    first_person = next(i for i, s in enumerate(stmts) if s.startswith("INSERT INTO blood_test_"))
    last_seed = max(i for i, s in enumerate(stmts) if s.startswith("INSERT INTO biomarker_registry"))
    check("W1: and all of it before the person's first write", last_seed < first_person, (last_seed, first_person))


# --- 3. the stored flag -------------------------------------------------------

def test_lab_flag_is_kept_and_range_flag_derived():
    rows = base._rows(10)
    rows[0] = dict(rows[0], value=5.2, range_low=3.0, range_high=5.0)            # H from range
    rows[1] = dict(rows[1], value=1.4, range_low=1.0, range_high=2.0, flag="L")  # the lab's own L
    rows[4] = dict(rows[4], value=2.1, range_low=0.4, range_high=4.0)            # in range
    with base.harness(rows, layout="quest") as (conn, _):
        res = base.upload()
    stored = {r["original_name"]: r["flag"] for r in base._result_rows(conn)}
    check("flag: H derived from the printed range is stored", stored["Total Cholesterol"] == "H", stored)
    check("flag: the lab's own flag wins", stored["HDL Cholesterol"] == "L", stored)
    check("flag: in range stays unflagged", stored["TSH"] is None, stored)
    check("flag: count agrees", res.flagged_count == sum(1 for f in stored.values() if f))


# --- 4. pages -----------------------------------------------------------------

def test_long_pdf_is_refused_for_the_ai_read():
    from backend.routers.test_blood_test_upload_gaps import _pdf
    try:
        asyncio.run(ps.render(_pdf(12), 10, all_pages=True))
        err = None
    except ps.PdfRefused as e:
        err = e
    check("pages: 12 pages refused for an AI read of 10", err is not None and err.code == "too_complex", err)
    check("pages: the refusal says it is the AI read's cap",
          err is not None and err.kind == "too_many_pages_to_read" and err.pages == 12, err)
    check("pages: the copy", err is not None and str(err) ==
          "This PDF has 12 pages. Claude can read up to 10. Upload only the pages with your results.", str(err))
    pages = asyncio.run(ps.render(_pdf(3), 10, all_pages=True))
    check("pages: 3 pages all rendered", len(pages) == 3, len(pages))
    pages = asyncio.run(ps.render(_pdf(12), 10))
    check("pages: without all_pages the old behavior stays", len(pages) == 10, len(pages))


def test_too_many_pages_copy():
    from backend.routers.test_blood_test_upload_gaps import _pdf
    try:
        asyncio.run(ps.parse(_pdf(4), ps.Limits(max_pages=3)))
        err = None
    except ps.PdfRefused as e:
        err = e
    check("sandbox page limit copy", err is not None and str(err) ==
          "This PDF has 4 pages. One upload can take up to 3. Upload the lab report on its own.",
          str(err))


# --- 5. a malformed PDF is unreadable, not an outage ---------------------------

def _pdf_with_no_kids() -> bytes:
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [] /Count 5 >>"]
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 3\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size 3 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % x
    return bytes(out)


def test_malformed_pdf_is_unreadable():
    try:
        asyncio.run(ps.render(_pdf_with_no_kids(), 10))
        err = None
    except Exception as e:
        err = e
    check("F2: /Count 5 /Kids [] is refused as unreadable",
          isinstance(err, ps.PdfRefused) and err.code == "nothing_found", repr(err))
    # Through the handler, with the real sandbox for parse and render.
    with base.harness([], base._rows(10)) as (conn, _):
        up._parse_pdf_text = _real_parse
        up._render_pdf_pages = _real_render
        err = base.upload_error(content=_pdf_with_no_kids())
    check("F2: the upload answers nothing_found, not 503",
          err is not None and _code(err) == "nothing_found" and err.status_code == 400, err)


_real_parse = up._parse_pdf_text
_real_render = up._render_pdf_pages


# --- 6. one malformed AI row ---------------------------------------------------

def test_malformed_ai_rows_cost_only_themselves():
    ai = base._rows(10) * 2  # 20 good rows, so 4 bad ones stay under the refusal share
    bad = [
        dict(name="Ferritin", value=10 ** 400, unit="ug/L"),
        dict(name="Ferritin", value=120, unit="ug/L", range_low=10 ** 400),
        dict(name="Sodium", value=140, unit={"x": 1}),
        dict(name="Sodium", value=140, unit=["mmol/L"]),
        dict(name="Sodium", value=140, unit=7),
    ]
    # json.dumps writes 10**400 as a bare integer, as a model could.
    reply = json.dumps({"lab_name": "X", "test_date": "2026-10-01", "biomarkers": ai + bad})
    with base.harness([], ai_reply=reply) as (conn, _):
        err = base.upload_error()
    check("F3: one bad row doesn't fail the whole read", err is None, err)
    with base.harness([], ai_reply=reply) as (conn, _):
        res = base.upload()
    check("F3: the bad rows are dropped and counted", res.dropped_count == 4, (res.dropped_count, res.dropped_names))
    # The row whose range_low overflowed keeps its value; only the bound goes.
    check("F3: the good rows are stored", res.biomarkers_count == 21, res.biomarkers_count)
    check("F3: _opt_float survives 10**400", up._opt_float(10 ** 400) is None)


# --- 7. one in flight, bounded slot wait ----------------------------------------

def test_one_upload_in_flight_per_person():
    with base.harness([], base._rows(10)) as (conn, _):
        up._BLOOD_TEST_IN_FLIGHT.add(base.FakeUser.user_id)
        try:
            err = base.upload_error()
        finally:
            up._BLOOD_TEST_IN_FLIGHT.discard(base.FakeUser.user_id)
    check("F4: a second upload is 429 busy", err is not None and err.status_code == 429 and _code(err) == "busy", err)
    check("F4: nothing stored for it", not conn.inserts("blood_test_reports"))
    with base.harness([], base._rows(10)) as (conn, _):
        base.upload()
        base.upload_error(content=b"not a pdf")
    check("F4: the slot is released after success and failure", not up._BLOOD_TEST_IN_FLIGHT, up._BLOOD_TEST_IN_FLIGHT)


def test_sandbox_slot_wait_is_bounded():
    async def go():
        saved = ps.SLOT_WAIT_SECONDS
        ps.SLOT_WAIT_SECONDS = 0.2
        sem = ps._semaphore()
        for _ in range(ps._MAX_CONCURRENT):
            await sem.acquire()
        try:
            await ps.parse(b"%PDF-1.4")
        except ps.PdfSandboxBusy:
            return "busy"
        except Exception as e:
            return repr(e)
        finally:
            ps.SLOT_WAIT_SECONDS = saved
            for _ in range(ps._MAX_CONCURRENT):
                sem.release()
        return "ran"
    check("F4: no slot in time -> PdfSandboxBusy", asyncio.run(go()) == "busy")
    with base.harness([], base._rows(10), parse_raises=ps.PdfSandboxBusy()) as (conn, _):
        err = base.upload_error()
    check("F4: busy sandbox on the parse -> 429 busy", _code(err) == "busy" and err.status_code == 429, err)
    with base.harness([], base._rows(10), render_raises=ps.PdfSandboxBusy()) as (conn, _):
        err = base.upload_error()
    check("F4: busy sandbox on the render -> 429 busy", _code(err) == "busy" and err.status_code == 429, err)


# --- 8. Content-Length precheck ----------------------------------------------

def test_content_length_is_checked_before_the_body():
    route = next(r for r in up.router.routes if getattr(r, "path", "") == "/api/upload/blood-test")
    sent, body_read = [], []

    async def receive():
        body_read.append(1)
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    def scope(length):
        return {"type": "http", "method": "POST", "path": "/api/upload/blood-test", "raw_path": b"",
                "root_path": "", "query_string": b"", "scheme": "https", "server": ("t", 443),
                "client": ("1.2.3.4", 1), "http_version": "1.1", "app": None,
                "headers": [(b"content-length", str(length).encode()),
                            (b"content-type", b"multipart/form-data; boundary=x")]}

    asyncio.run(route.handle(scope(up.BLOOD_TEST_MAX_REQUEST_SIZE + 1), receive, send))
    start = next((m for m in sent if m["type"] == "http.response.start"), {})
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    check("F5: refused with 400", start.get("status") == 400, start)
    check("F5: code too_large", json.loads(body or b"{}").get("code") == "too_large", body)
    check("F5: the body was never read", not body_read)
    check("F5: the limit is 21 MB", up.BLOOD_TEST_MAX_REQUEST_SIZE == 21 * 1024 * 1024)


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
