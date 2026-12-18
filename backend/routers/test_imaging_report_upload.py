#!/usr/bin/env python3
"""Imaging-report PDFs are parsed in the PDF sandbox, never in uvicorn (HUD-75).

POST /api/upload/imaging used to hand a report PDF to pdfplumber inside the
web process: the decompression bomb, the 20,000-page file and the huge page
that HUD-28 moved out of the blood-test path were all still reachable here.
These pin the same treatment as a blood test: the %PDF- check, the size cap,
the page cap, one in flight and ten an hour per person, and the parse in the
sandbox's child, with nothing written to disk for a refused file.

`python backend/routers/test_imaging_report_upload.py`. No database, no
network: the database is a stub and the sandbox runs its local child.
"""

import asyncio
import contextlib
import os
import resource
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ["PDF_SANDBOX_MODE"] = "local"

from backend.middleware import rate_limit  # noqa: E402
from backend.routers import upload as up  # noqa: E402
from backend.services import pdf_sandbox as ps  # noqa: E402
from backend.services import test_pdf_sandbox as sb  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def report_pdf(text=b"CT CHEST WITHOUT CONTRAST") -> bytes:
    """A one-page report pdfplumber can read text from."""
    content = b"BT /F1 12 Tf 72 720 Td (" + text + b") Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


class FakeFile:
    def __init__(self, content, filename="report.pdf"):
        self.content = content
        self.filename = filename
        self.reads = []

    async def read(self, size=-1):
        self.reads.append(size)
        return self.content if size is None or size < 0 else self.content[:size]


class FakeUser:
    user_id = 7
    email = "person@example.com"


class FakeConn:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append((" ".join(sql.split()), params))

        class R:
            def fetchone(_):
                return (41,)
        return R()

    def commit(self):
        pass


@contextlib.contextmanager
def harness():
    """A temporary upload directory, a stub database, the test limits, and a
    record of every sandbox call."""
    tmp = tempfile.mkdtemp()
    conn = FakeConn()
    modes = []
    real_run = ps._run

    async def recording_run(mode, data, limits, *a, **k):
        modes.append(mode)
        return await real_run(mode, data, limits, *a, **k)

    # The parser in this process must never be called.
    import pipeline.imaging_report_parser as irp

    def in_process(*a, **k):
        raise AssertionError("imaging report parsed inside the web process")

    saved = (up.UPLOAD_DIR, up.get_db_context, ps.DEFAULT_LIMITS, ps._run,
             irp.parse_imaging_report_pdf)
    up.UPLOAD_DIR = up.Path(tmp)
    up.get_db_context = contextlib.contextmanager(lambda: (yield conn))
    ps.DEFAULT_LIMITS = sb.TEST_LIMITS
    ps._run = recording_run
    irp.parse_imaging_report_pdf = in_process
    rate_limit._counter._hits.clear()
    up._IMAGING_REPORT_IN_FLIGHT.clear()
    try:
        yield tmp, conn, modes
    finally:
        (up.UPLOAD_DIR, up.get_db_context, ps.DEFAULT_LIMITS, ps._run,
         irp.parse_imaging_report_pdf) = saved
        shutil.rmtree(tmp, ignore_errors=True)


def upload(report=None, dicom=None, file=None):
    t = time.monotonic()
    try:
        res = asyncio.run(up.upload_imaging(dicom_file=dicom, report_file=report, file=file,
                                            study_type=None, user=FakeUser()))
        return res, None, time.monotonic() - t
    except Exception as e:
        return None, e, time.monotonic() - t


def files_under(tmp):
    return [os.path.join(d, f) for d, _, fs in os.walk(tmp) for f in fs]


def _maxrss_mb():
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / (1024 * 1024) if sys.platform == "darwin" else r / 1024


# -----------------------------------------------------------------------------

def test_a_report_is_parsed_in_the_sandbox():
    with harness() as (tmp, conn, modes):
        res, err, _ = upload(FakeFile(report_pdf()))
        check("report: stored", err is None and res.study_id == 41, repr(err))
        check("report: study type read by the child's parser", res and res.study_type == "ct",
              res and res.study_type)
        check("report: went through the sandbox as an imaging parse", modes == ["imaging"], modes)
        inserts = [p for s, p in conn.sql if s.startswith("INSERT INTO imaging_studies")]
        check("report: one study row", len(inserts) == 1, conn.sql)
        stored = files_under(tmp)
        check("report: the PDF kept as the study's report",
              len(stored) == 1 and stored[0].endswith("report_41.pdf"), stored)


def test_the_legacy_file_field_takes_the_same_path():
    with harness() as (_, _, modes):
        res, err, _ = upload(file=FakeFile(report_pdf()))
        check("legacy field: parsed in the sandbox", err is None and modes == ["imaging"],
              (repr(err), modes))


def test_a_bomb_is_refused_through_the_sandbox():
    with harness() as (tmp, conn, modes):
        before = _maxrss_mb()
        _, err, secs = upload(FakeFile(sb.bomb_pdf(1024)))
        check("bomb: refused 400", getattr(err, "status_code", None) == 400, repr(err))
        check("bomb: coded too_complex", getattr(err, "code", None) == "too_complex", repr(err))
        check("bomb: the plain message", getattr(err, "detail", None) == ps.TOO_COMPLEX,
              getattr(err, "detail", None))
        check("bomb: by the sandbox", modes == ["imaging"], modes)
        check("bomb: in under 10 s", secs < 10, f"{secs:.1f}s")
        check("bomb: this process did not grow by 100 MB", _maxrss_mb() - before < 100)
        check("bomb: nothing written", files_under(tmp) == [], files_under(tmp))
        check("bomb: no study row", conn.sql == [], conn.sql)


def test_too_many_pages_is_refused_through_the_sandbox():
    with harness() as (tmp, conn, modes):
        _, err, secs = upload(FakeFile(sb.many_pages_pdf(31)))
        detail = getattr(err, "detail", "") or ""
        check("pages: refused 400 too_complex", getattr(err, "status_code", None) == 400
              and getattr(err, "code", None) == "too_complex", repr(err))
        check("pages: says the count and the cap", "31 pages" in detail and "30" in detail, detail)
        check("pages: not the blood-test wording", "lab report" not in detail, detail)
        check("pages: by the sandbox", modes == ["imaging"], modes)
        check("pages: quickly", secs < 5, f"{secs:.1f}s")
        check("pages: nothing written", files_under(tmp) == [])
        _, err, _ = upload(FakeFile(sb.many_pages_pdf(20000)))
        check("pages: 20,000 pages refused for the count", "20000 pages" in (getattr(err, "detail", "") or ""),
              repr(err))


def test_with_dicom_the_report_is_refused_before_the_zip_is_touched():
    with harness() as (tmp, conn, modes):
        _, err, _ = upload(FakeFile(sb.bomb_pdf(1024)), dicom=FakeFile(b"PK\x03\x04junk", "scan.zip"))
        check("dicom+bomb: refused too_complex", getattr(err, "code", None) == "too_complex", repr(err))
        check("dicom+bomb: no ZIP or PDF left on disk", files_under(tmp) == [], files_under(tmp))
        check("dicom+bomb: no study row", conn.sql == [], conn.sql)


def test_not_a_pdf_and_too_large_are_refused_before_the_sandbox():
    with harness() as (tmp, _, modes):
        _, err, _ = upload(FakeFile(b"\x89PNG\r\n\x1a\n" + b"%PDF-"))
        check("magic: not a PDF refused", getattr(err, "code", None) == "not_a_pdf", repr(err))
        saved = up.IMAGING_REPORT_MAX_UPLOAD_SIZE
        up.IMAGING_REPORT_MAX_UPLOAD_SIZE = 1000
        try:
            f = FakeFile(report_pdf() + b" " * 2000)
            _, err, _ = upload(f)
        finally:
            up.IMAGING_REPORT_MAX_UPLOAD_SIZE = saved
        check("size: over the cap refused", getattr(err, "code", None) == "too_large", repr(err))
        check("size: read at most one byte past the cap", f.reads == [1001], f.reads)
        check("cheap checks: the sandbox never ran", modes == [], modes)
        check("cheap checks: nothing written", files_under(tmp) == [])
    check("size: the cap is the blood test's",
          up.IMAGING_REPORT_MAX_UPLOAD_SIZE == up.BLOOD_TEST_MAX_UPLOAD_SIZE)


def test_rate_limit_and_one_in_flight():
    key = ("user:7", "/api/upload/imaging")
    with harness() as (_, _, modes):
        up._IMAGING_REPORT_IN_FLIGHT.add(7)
        _, err, _ = upload(FakeFile(report_pdf()))
        check("in flight: a second is busy", getattr(err, "code", None) == "busy"
              and getattr(err, "status_code", None) == 429, repr(err))
        check("in flight: busy doesn't use up an hourly upload", key not in rate_limit._counter._hits)
        up._IMAGING_REPORT_IN_FLIGHT.discard(7)
        codes = []
        for _ in range(11):
            _, err, _ = upload(FakeFile(b"not a pdf at all"))
            codes.append(getattr(err, "code", None))
        check("rate: ten an hour per person, then refused",
              codes[:10] == ["not_a_pdf"] * 10 and codes[10] == "rate_limited", codes)
        check("rate: in-flight set emptied after each", not up._IMAGING_REPORT_IN_FLIGHT)
    with harness():
        _, err, _ = upload(dicom=FakeFile(b"PK\x03\x04", "scan.zip"))
        check("rate: a DICOM-only upload isn't counted", key not in rate_limit._counter._hits,
              rate_limit._counter._hits.get(key))


def test_no_broker_on_fly_is_unavailable_not_in_process():
    with harness() as (tmp, _, _):
        saved = ps.BROKER_SOCKET
        ps.BROKER_SOCKET = os.path.join(tmp, "absent.sock")
        old = {k: os.environ.get(k) for k in ("PDF_SANDBOX_MODE", "FLY_APP_NAME")}
        os.environ.pop("PDF_SANDBOX_MODE", None)
        os.environ["FLY_APP_NAME"] = "autome-app"
        try:
            _, err, _ = upload(FakeFile(report_pdf()))
        finally:
            ps.BROKER_SOCKET = saved
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        check("no broker: 503 reader_unavailable", getattr(err, "status_code", None) == 503
              and getattr(err, "code", None) == "reader_unavailable", repr(err))


def test_refusals_carry_no_exception_text():
    with harness():
        _, err, _ = upload(FakeFile(b"%PDF-1.4\nthis is not a pdf at all\n"))
        check("junk: refused as unreadable", getattr(err, "code", None) == "nothing_found", repr(err))
        check("junk: plain wording", getattr(err, "detail", None) == "This PDF couldn't be read.",
              getattr(err, "detail", None))


def test_the_childs_reply_is_checked_field_by_field():
    hostile = {"study_type": "ct; DROP TABLE", "study_date": "2026-02-30",
               "body_part": ["not", "text"], "facility_name": "F" * 5000,
               "summary": "s\x00" * 10, "findings": "x" * 100000, "impression": 42,
               "raw_text": "the whole report", "extra": {"a": 1}}
    c = up._clean_imaging_result(hostile)
    check("clean: an unknown study type becomes xray", c["study_type"] == "xray", c["study_type"])
    check("clean: an impossible date is dropped", c["study_date"] is None)
    check("clean: a non-string field is dropped", c["body_part"] is None and c["impression"] is None)
    check("clean: text is cut to length", len(c["facility_name"]) == 300 and len(c["findings"]) == 20000)
    check("clean: NUL bytes removed", "\x00" not in c["summary"])
    check("clean: only the stored fields", set(c) == {"study_type", "study_date", "body_part",
                                                     "facility_name", "summary", "findings",
                                                     "impression"}, sorted(c))
    good = up._clean_imaging_result({"study_type": "mri", "study_date": "2026-08-16"})
    check("clean: good values pass", good["study_type"] == "mri" and good["study_date"] == "2026-08-16")
    check("clean: not a dict at all", up._clean_imaging_result(["x"])["study_type"] == "xray")

    async def fake(content, limits):
        return hostile
    with harness() as (_, conn, _):
        saved = ps.parse_imaging
        ps.parse_imaging = fake
        try:
            res, err, _ = upload(FakeFile(report_pdf()))
        finally:
            ps.parse_imaging = saved
        params = [p for s_, p in conn.sql if s_.startswith("INSERT INTO imaging_studies")]
        check("clean: the route stores the cleaned values", err is None and params
              and params[0][2] is None and len(params[0][4]) == 300 and params[0][7] is not None
              and len(params[0][7]) == 20000, repr(err))


def test_an_unexpected_failure_carries_no_exception_text():
    with harness() as (_, conn, _):
        def boom(*a, **k):
            raise RuntimeError("SECRET-PATH /data/uploads/abc and a value 13.2")
        conn.execute = boom
        _, err, _ = upload(FakeFile(report_pdf()))
        detail = getattr(err, "detail", "") or ""
        check("failure: 500 upload_failed", getattr(err, "status_code", None) == 500
              and getattr(err, "code", None) == "upload_failed", repr(err))
        check("failure: fixed copy, no exception text", "SECRET" not in detail and "13.2" not in detail,
              detail)
    src = open(os.path.join(ROOT, "backend", "routers", "upload_imaging.py")).read()
    check("source: no exception text in an imaging error", "{e}" not in src)


def test_the_route_module_no_longer_parses_pdfs():
    src = (
        open(os.path.join(ROOT, "backend", "routers", "upload.py")).read()
        + open(os.path.join(ROOT, "backend", "routers", "upload_imaging.py")).read()
    )
    check("source: upload modules never import the imaging parser",
          "from pipeline.imaging_report_parser" not in src)
    check("source: nor any PDF library", not any(lib in src for lib in
                                                    ("import pdfplumber", "import pypdfium2",
                                                     "import PyPDF2")))


def _run():
    started = time.monotonic()
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}"
          f" ({time.monotonic() - started:.1f}s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
