#!/usr/bin/env python3
"""The GRCh38 reference pin and the zip entry-count guard (HUD-29 review S3, S6).

  * verify_reference accepts a FASTA whose decompressed content matches the
    pinned hash (plain gzip, multi-member bgzip-style, or plain text), and
    writes the sidecar;
  * with a sidecar that disagrees, it re-checks the content: a match
    refreshes the sidecar, a mismatch is refused — never recorded;
  * no sidecar and the wrong content: refused, and no sidecar is written;
  * zip_entry_count reads the End-Of-Central-Directory record (classic and
    zip64), and iter_bytes refuses a zip with too many entries before
    ZipFile() runs.

    .venv/bin/python backend/services/imports/genome_array/test_reference_pin.py
"""

from __future__ import annotations

import gzip
import hashlib
import io
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from backend.services.imports.contract import MalformedInput  # noqa: E402
from backend.services.imports.genome_array import container as Z  # noqa: E402
from backend.services.imports.genome_array import reference as R  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="refpin_test_"))
FASTA = b">chr1\nACGTACGTNNACGT\n>chrM\nGATCACAGG\n"
PIN = hashlib.sha256(FASTA).hexdigest()
QUIET = lambda _m: None  # noqa: E731


def _pinned(fn):
    def wrapped():
        real, R.REFERENCE_FASTA_SHA256 = R.REFERENCE_FASTA_SHA256, PIN
        try:
            fn()
        finally:
            R.REFERENCE_FASTA_SHA256 = real
    wrapped.__name__ = fn.__name__
    return wrapped


def _bgz(path: Path, data: bytes) -> Path:
    # Two gzip members, the way bgzip blocks a file.
    with path.open("wb") as f:
        f.write(gzip.compress(data[:10], mtime=0))
        f.write(gzip.compress(data[10:], mtime=0))
    return path


def _refused(fn) -> str:
    try:
        fn()
    except R.ReferenceUnavailable as e:
        return str(e)
    raise AssertionError("expected ReferenceUnavailable")


@_pinned
def test_matching_content_is_accepted_and_sidecar_written():
    p = _bgz(TMP / "a.fa.bgz", FASTA)
    got = R.verify_reference(p, log=QUIET)
    assert got == R.sha256_file(p)
    assert (TMP / "a.fa.bgz.sha256").read_text().strip() == got
    # Plain gzip and plain text decompress to the same content.
    g = TMP / "b.fa.gz"
    g.write_bytes(gzip.compress(FASTA, mtime=0))
    R.verify_reference(g, log=QUIET)
    t = TMP / "c.fa"
    t.write_bytes(FASTA)
    R.verify_reference(t, log=QUIET)


@_pinned
def test_wrong_content_without_sidecar_is_refused_and_not_recorded():
    p = _bgz(TMP / "bad.fa.bgz", FASTA.replace(b"ACGT", b"ACGA", 1))
    msg = _refused(lambda: R.verify_reference(p, log=QUIET))
    assert "refusing" in msg
    assert not (TMP / "bad.fa.bgz.sha256").exists(), "a mismatch is never recorded"


@_pinned
def test_stale_sidecar_rechecks_content():
    p = _bgz(TMP / "s.fa.bgz", FASTA)
    side = TMP / "s.fa.bgz.sha256"
    side.write_text("0" * 64 + "\n")
    R.verify_reference(p, log=QUIET)            # content matches: sidecar refreshed
    assert side.read_text().strip() == R.sha256_file(p)
    # Replace the file with other content; the sidecar no longer matches and
    # the content is wrong: refused, sidecar untouched.
    before = side.read_text()
    _bgz(p, FASTA + b"ACGT\n")
    _refused(lambda: R.verify_reference(p, log=QUIET))
    assert side.read_text() == before


@_pinned
def test_matching_sidecar_is_the_fast_path():
    p = _bgz(TMP / "f.fa.bgz", FASTA)
    R.verify_reference(p, log=QUIET)
    real, R.content_sha256 = R.content_sha256, lambda _p: (_ for _ in ()).throw(AssertionError("decompressed"))
    try:
        R.verify_reference(p, log=QUIET)
    finally:
        R.content_sha256 = real


def test_missing_file_is_refused():
    _refused(lambda: R.verify_reference(TMP / "nope.fa.bgz", log=QUIET))


def test_pin_is_a_sha256():
    assert len(R.REFERENCE_FASTA_SHA256) == 64 and int(R.REFERENCE_FASTA_SHA256, 16) >= 0


# ------------------------------------------------------------- zip EOCD --

def _zip(path: Path, n: int, comment: bytes = b"", force_zip64: bool = False) -> Path:
    with zipfile.ZipFile(path, "w", allowZip64=True) as zf:
        for i in range(n):
            zf.writestr(f"f{i}.txt", "x", compress_type=zipfile.ZIP_STORED)
        zf.comment = comment
    if force_zip64:
        # Rewrite the classic EOCD's counts as 0xFFFF and add a zip64 record
        # + locator the way a zip64 writer does.
        import struct
        data = bytearray(path.read_bytes())
        i = data.rfind(b"PK\x05\x06")
        _sig, d, cd, on_disk, total, cd_size, cd_off, clen = struct.unpack("<4sHHHHIIH", data[i:i + 22])
        rec_off = i
        z64 = struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, on_disk, total, cd_size, cd_off)
        loc = struct.pack("<4sIQI", b"PK\x06\x07", 0, rec_off, 1)
        eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", d, cd, 0xFFFF, 0xFFFF, cd_size, cd_off, clen)
        path.write_bytes(bytes(data[:i]) + z64 + loc + eocd + bytes(data[i + 22:]))
    return path


def test_entry_count_from_eocd():
    assert Z.zip_entry_count(_zip(TMP / "one.zip", 1)) == 1
    assert Z.zip_entry_count(_zip(TMP / "z64.zip", 12, force_zip64=True)) == 12
    assert Z.zip_entry_count(_zip(TMP / "plain_comment.zip", 3, comment=b"no signature here")) == 3
    # A second EOCD signature in the tail is refused (security re-review).
    try:
        Z.zip_entry_count(_zip(TMP / "c.zip", 3, comment=b"PK\x05\x06 decoy" * 10))
        raise AssertionError("a tail with decoy EOCD signatures was accepted")
    except MalformedInput:
        pass


def test_entry_count_walks_the_directory():
    """zipfile ignores the declared count; so does the counter."""
    import struct
    p = _zip(TMP / "lies.zip", 13)
    data = bytearray(p.read_bytes())
    i = data.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", data, i + 8, 1, 1)
    p.write_bytes(bytes(data))
    assert len(zipfile.ZipFile(p).infolist()) == 13
    assert Z.zip_entry_count(p) > Z.MAX_ZIP_ENTRIES


def test_damaged_zip_has_no_eocd():
    p = TMP / "trunc.zip"
    p.write_bytes(b"PK\x03\x04" + b"\x00" * 100)
    try:
        Z.zip_entry_count(p)
    except MalformedInput:
        return
    raise AssertionError("expected MalformedInput")


def test_too_many_entries_refused_before_zipfile():
    p = _zip(TMP / "many.zip", Z.MAX_ZIP_ENTRIES + 1)
    real = Z.zipfile.ZipFile

    def boom(*a, **k):
        raise AssertionError("ZipFile() opened before the entry count was checked")
    Z.zipfile.ZipFile = boom
    try:
        list(Z.iter_bytes(p))
    except MalformedInput as e:
        assert "entries" in str(e)
    else:
        raise AssertionError("expected MalformedInput")
    finally:
        Z.zipfile.ZipFile = real


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    try:
        for name, fn in tests:
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                import traceback
                traceback.print_exc()
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
