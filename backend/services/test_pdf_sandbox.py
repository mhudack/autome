#!/usr/bin/env python3
"""Hostile PDFs are refused quickly, in a child process, without the server's
own memory moving (HUD-28 phase 2).

`python backend/services/test_pdf_sandbox.py`. No database, no network. The
hostile files are built here, small on disk, and the sandbox runs with a
deliberately low memory ceiling so the bomb trips it in well under a second.
"""

import asyncio
import os
import resource
import sys
import time
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import pdf_sandbox as ps  # noqa: E402

FIXTURE = os.path.join(ROOT, "pipeline", "fixtures", "blood", "epic_mychart_printout.pdf")

# Low enough that a 1 GB bomb is far past it, high enough for the interpreter,
# pdfium and pdfplumber to start (about 100 MB peak RSS on macOS).
TEST_LIMITS = ps.Limits(memory_bytes=400 * 1024 * 1024, cpu_seconds=10, wall_seconds=15)

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


# ---------------------------------------------------------------------------
# Hostile PDF builders
# ---------------------------------------------------------------------------

def build_pdf(pages, *, deflated=False) -> bytes:
    """A minimal valid PDF. pages: list of (width_pt, height_pt, content_bytes).
    deflated=True: the content bytes are already zlib data, marked FlateDecode."""
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    catalog = add(b"")          # filled in below
    pages_obj = add(b"")
    kids = []
    for w, h, content in pages:
        data = content
        filt = b" /Filter /FlateDecode" if deflated else b""
        stream = add(b"<< /Length %d%s >>\nstream\n" % (len(data), filt) + data + b"\nendstream")
        kids.append(add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %d %d] /Contents %d 0 R >>"
                        % (pages_obj, w, h, stream)))
    objs[catalog - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages_obj
    objs[pages_obj - 1] = (b"<< /Type /Pages /Count %d /Kids [" % len(kids)
                           + b" ".join(b"%d 0 R" % k for k in kids) + b"] >>")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1, catalog, xref)
    return bytes(out)


def bomb_pdf(decompressed_mb: int = 1024) -> bytes:
    """One page whose content stream inflates to decompressed_mb of spaces.
    About 1 MB on disk per GB inflated, and built a megabyte at a time so the
    test process never holds the inflated form."""
    z = zlib.compressobj(9)
    mb = b" " * (1024 * 1024)
    data = b"".join(z.compress(mb) for _ in range(decompressed_mb)) + z.flush()
    return build_pdf([(612, 792, data)], deflated=True)


def many_pages_pdf(n: int) -> bytes:
    return build_pdf([(612, 792, b"BT /F1 12 Tf 72 720 Td (x) Tj ET")] * n)


def huge_page_pdf(side_pt: int = 14400) -> bytes:
    return build_pdf([(side_pt, side_pt, b"0 0 1 rg 0 0 100 100 re f")])


# ---------------------------------------------------------------------------

def _maxrss_mb() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / (1024 * 1024) if sys.platform == "darwin" else r / 1024


def _timed(coro):
    t = time.monotonic()
    try:
        return asyncio.run(coro), None, time.monotonic() - t
    except Exception as e:
        return None, e, time.monotonic() - t


def test_magic_bytes():
    check("magic: a PDF header passes", ps.looks_like_pdf(b"%PDF-1.7\n..."))
    check("magic: leading whitespace under 1 KB passes", ps.looks_like_pdf(b"\r\n  \n" + b"%PDF-1.4"))
    check("magic: more than 1 KB of whitespace fails", not ps.looks_like_pdf(b" " * 1100 + b"%PDF-1.4"))
    check("magic: a PNG fails", not ps.looks_like_pdf(b"\x89PNG\r\n\x1a\n" + b"%PDF-"))
    check("magic: text before the header fails", not ps.looks_like_pdf(b"hello %PDF-1.4"))
    check("magic: empty fails", not ps.looks_like_pdf(b""))
    check("magic: the fixture passes", ps.looks_like_pdf(open(FIXTURE, "rb").read()))


def test_normal_pdf_parses_in_the_sandbox():
    from pipeline.blood_test_parser import parse_blood_test_pdf
    import json
    expected = json.loads(json.dumps(parse_blood_test_pdf(FIXTURE), default=ps._json_default))
    got, err, secs = _timed(ps.parse(open(FIXTURE, "rb").read(), TEST_LIMITS))
    check("fixture: parses without error", err is None, repr(err))
    check("fixture: same result as parsing in process", got == expected)
    check("fixture: has biomarkers", bool(got and got.get("biomarkers")), got)
    check("fixture: under 5 s", secs < 5, f"{secs:.1f}s")


def test_normal_pdf_renders_within_the_pixel_cap():
    from PIL import Image
    import io
    pages, err, _ = _timed(ps.render(open(FIXTURE, "rb").read(), 10, TEST_LIMITS))
    check("render: no error", err is None, repr(err))
    check("render: at least one page", bool(pages))
    sizes = [Image.open(io.BytesIO(p)).size for p in pages or []]
    check("render: every side within the cap", all(max(s) <= TEST_LIMITS.max_render_px for s in sizes), sizes)


def test_render_respects_max_pages():
    pages, err, _ = _timed(ps.render(many_pages_pdf(12), 3, TEST_LIMITS))
    check("render cap: 3 of 12 pages rendered", err is None and len(pages) == 3, (err, pages and len(pages)))


def test_bomb_is_refused():
    before = _maxrss_mb()
    data = bomb_pdf(1024)
    _, err, secs = _timed(ps.parse(data, TEST_LIMITS))
    check("bomb: file is small on disk", len(data) < 2 * 1024 * 1024, len(data))
    check("bomb: refused as too complex", isinstance(err, ps.PdfTooComplex), repr(err))
    check("bomb: message is the plain one", str(err) == ps.TOO_COMPLEX, str(err))
    check("bomb: refused in under 10 s", secs < 10, f"{secs:.1f}s")
    _, err, secs = _timed(ps.render(data, 10, TEST_LIMITS))
    # pdfium inflates the stream to draw it; either it is refused or it
    # renders a blank page within the limits. Both are fine; a hang is not.
    check("bomb: render does not hang", secs < 12, f"{secs:.1f}s")
    check("bomb: render refused or empty", err is None or isinstance(err, ps.PdfTooComplex), repr(err))
    grew = _maxrss_mb() - before
    check("bomb: this process did not grow by 100 MB", grew < 100, f"{grew:.0f} MB")


def test_too_many_pages_is_refused():
    data = many_pages_pdf(31)
    for mode, coro in (("parse", ps.parse(data, TEST_LIMITS)), ("render", ps.render(data, 10, TEST_LIMITS))):
        _, err, secs = _timed(coro)
        check(f"pages ({mode}): refused", isinstance(err, ps.PdfRefused)
              and not isinstance(err, ps.PdfTooComplex), repr(err))
        check(f"pages ({mode}): says the count and the limit",
              err is not None and "31 pages" in str(err) and "30" in str(err), str(err))
        check(f"pages ({mode}): under 5 s", secs < 5, f"{secs:.1f}s")
    _, err, _ = _timed(ps.parse(many_pages_pdf(30), TEST_LIMITS))
    check("pages: exactly 30 is allowed", not isinstance(err, ps.PdfRefused), repr(err))


def test_twenty_thousand_pages_is_refused_quickly():
    data = many_pages_pdf(20000)
    _, err, secs = _timed(ps.parse(data, TEST_LIMITS))
    check("20k pages: refused for the page count", err is not None and "20000 pages" in str(err), repr(err))
    check("20k pages: under 5 s", secs < 5, f"{secs:.1f}s")


def test_huge_page_renders_small():
    from PIL import Image
    import io
    before = _maxrss_mb()
    pages, err, secs = _timed(ps.render(huge_page_pdf(14400), 10, TEST_LIMITS))
    check("huge page: renders", err is None and len(pages) == 1, repr(err))
    size = Image.open(io.BytesIO(pages[0])).size if pages else None
    check("huge page: clamped to the pixel cap", size is not None and max(size) <= 2500, size)
    check("huge page: under 10 s", secs < 10, f"{secs:.1f}s")
    check("huge page: this process did not grow by 100 MB", _maxrss_mb() - before < 100)


def test_cpu_and_wall_clock_overrun_is_killed():
    # A PDF that parses forever is hard to build on purpose, so point the
    # wall clock at something that takes longer than it: the bomb, with the
    # memory ceiling out of the way.
    tight = ps.Limits(memory_bytes=8 * 1024 ** 3, cpu_seconds=1, wall_seconds=1.0)
    _, err, secs = _timed(ps.parse(bomb_pdf(1024), tight))
    check("overrun: refused as too complex", isinstance(err, ps.PdfTooComplex), repr(err))
    check("overrun: killed near the limit", secs < 4, f"{secs:.1f}s")


def test_junk_is_a_parse_failure_not_a_refusal():
    # Not a PDF past the header: the caller falls through to the AI read,
    # which will then refuse it for being unrenderable.
    _, err, _ = _timed(ps.parse(b"%PDF-1.4\nthis is not a pdf at all\n", TEST_LIMITS))
    check("junk: parse raises PdfParseFailed", isinstance(err, ps.PdfParseFailed), repr(err))
    _, err, _ = _timed(ps.render(b"%PDF-1.4\nthis is not a pdf at all\n", 1, TEST_LIMITS))
    check("junk: render is refused", isinstance(err, ps.PdfRefused), repr(err))


def test_event_loop_keeps_running_during_a_parse():
    # The point of the subprocess: other requests are served meanwhile.
    data = bomb_pdf(1024)
    slow = ps.Limits(memory_bytes=8 * 1024 ** 3, cpu_seconds=10, wall_seconds=1.5)

    async def main():
        gaps, stop = [], asyncio.Event()

        async def ticker():
            last = time.monotonic()
            while not stop.is_set():
                await asyncio.sleep(0.01)
                now = time.monotonic()
                gaps.append(now - last)
                last = now
        t = asyncio.create_task(ticker())
        try:
            await ps.parse(data, slow)
        except ps.PdfRefused:
            pass
        stop.set()
        await t
        return gaps
    gaps = asyncio.run(main())
    check("loop: ticked throughout", len(gaps) > 50, len(gaps))
    check("loop: never stalled 200 ms", max(gaps) < 0.2, f"{max(gaps):.2f}s")


def test_child_gets_no_secrets():
    os.environ["PDF_SANDBOX_TEST_SECRET"] = "s3cret"
    env = ps._child_env()
    check("env: no DATABASE_URL", "DATABASE_URL" not in env)
    check("env: nothing inherited by name", "PDF_SANDBOX_TEST_SECRET" not in env)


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
