#!/usr/bin/env python3
"""Unit tests for pure-Python Cloudflare R2 SigV4 signing and header validation (HUD-504)."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend.services import r2_storage  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


CFG = r2_storage.R2Config(
    account_id="acct0123456789abcdef",
    bucket="autome-workout-videos",
    access_key_id="AKIA_TEST_KEY",
    secret_access_key="SECRET_TEST_KEY",
)
NOW = datetime(2026, 11, 30, 15, 0, 0, tzinfo=timezone.utc)


def test_presign_put_locks_headers_and_ttl() -> None:
    url = r2_storage.presign_put(
        "u/42/workouts/99/abc.mp4",
        content_type="video/mp4",
        content_length=123456,
        expires_seconds=600,
        cfg=CFG,
        now=NOW,
    )
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    check("presign_put targets R2 account host and bucket/key path",
          parsed.scheme == "https"
          and parsed.netloc == "acct0123456789abcdef.r2.cloudflarestorage.com"
          and parsed.path == "/autome-workout-videos/u/42/workouts/99/abc.mp4",
          url)
    check("presign_put signs content-length, content-type, and host",
          qs.get("X-Amz-SignedHeaders") == ["content-length;content-type;host"]
          and qs.get("X-Amz-Expires") == ["600"]
          and qs.get("X-Amz-Algorithm") == ["AWS4-HMAC-SHA256"]
          and qs.get("X-Amz-Date") == ["20261130T150000Z"]
          and len(qs.get("X-Amz-Signature", [""])[0]) == 64,
          qs)
    check("presign_put credential scope uses auto/s3",
          qs.get("X-Amz-Credential") == ["AKIA_TEST_KEY/20261130/auto/s3/aws4_request"],
          qs)
    # Deterministic signature for identical inputs
    url2 = r2_storage.presign_put(
        "u/42/workouts/99/abc.mp4",
        content_type="video/mp4",
        content_length=123456,
        expires_seconds=600,
        cfg=CFG,
        now=NOW,
    )
    check("presign_put is deterministic", url == url2)
    # Changing size or type changes signature
    url_diff_len = r2_storage.presign_put(
        "u/42/workouts/99/abc.mp4",
        content_type="video/mp4",
        content_length=999999,
        expires_seconds=600,
        cfg=CFG,
        now=NOW,
    )
    check("presign_put signature changes when content_length changes", url != url_diff_len)

    # Rejects invalid expiry or non-positive length
    for label, kwargs in (
        ("zero expiry", dict(content_type="video/mp4", content_length=10, expires_seconds=0)),
        ("overlong expiry", dict(content_type="video/mp4", content_length=10, expires_seconds=7200)),
        ("zero length", dict(content_type="video/mp4", content_length=0, expires_seconds=60)),
    ):
        raised = False
        try:
            r2_storage.presign_put("u/1/x.mp4", cfg=CFG, now=NOW, **kwargs)
        except ValueError:
            raised = True
        check(f"presign_put rejects {label}", raised)


def test_presign_get_sets_inline_and_content_type() -> None:
    url = r2_storage.presign_get(
        "u/42/workouts/99/abc.mov",
        expires_seconds=900,
        response_content_type="video/quicktime",
        response_content_disposition="inline",
        cfg=CFG,
        now=NOW,
    )
    qs = parse_qs(urlparse(url).query)
    check("presign_get includes inline disposition and allowlisted content type",
          qs.get("response-content-type") == ["video/quicktime"]
          and qs.get("response-content-disposition") == ["inline"]
          and qs.get("X-Amz-Expires") == ["900"]
          and len(qs.get("X-Amz-Signature", [""])[0]) == 64,
          qs)


def test_video_and_jpeg_magic_validation() -> None:
    mp4_hdr = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00"
    mov_hdr = b"\x00\x00\x00\x14ftypqt  \x20\x05\x03\x00"
    webm_hdr = b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\xf7\x81"
    jpeg_hdr = b"\xff\xd8\xff\xe0\x00\x10JFIF"
    html_hdr = b"<!DOCTYPE html><html><script>"
    svg_hdr = b"<svg xmlns='http://www.w3.org/2000/svg'>"
    zip_hdr = b"PK\x03\x04\x14\x00\x00\x00\x08\x00"
    polyglot_html = b"<!--ftyp--><html><script>alert(1)</script>"
    polyglot_svg = b"<svgftyp onload=alert(1)>"
    oversized_ftyp = b"\x00\x01\x00\x00ftypisom\x00\x00\x02\x00"
    mov_wide_hdr = b"\x00\x00\x00\x08wide\x00\x00\x00\x10"
    mov_mdat64_hdr = b"\x00\x00\x00\x01mdat\x00\x00\x00\x00"
    ascii_mdat = b"HTMLmdat<script>alert(1)</script>"

    check("accepts MP4 ftyp header", r2_storage.validate_video_header(mp4_hdr, "video/mp4"))
    check("accepts MOV ftyp header", r2_storage.validate_video_header(mov_hdr, "video/quicktime"))
    check("accepts MOV wide header with valid size", r2_storage.validate_video_header(mov_wide_hdr, "video/quicktime"))
    check("accepts MOV 64-bit extended mdat box (size=1)", r2_storage.validate_video_header(mov_mdat64_hdr, "video/quicktime"))
    check("accepts WebM EBML header", r2_storage.validate_video_header(webm_hdr, "video/webm"))
    check("rejects WebM bytes declared as MP4", not r2_storage.validate_video_header(webm_hdr, "video/mp4"))
    check("rejects MP4 bytes declared as WebM", not r2_storage.validate_video_header(mp4_hdr, "video/webm"))
    check("rejects disguised HTML", not r2_storage.validate_video_header(html_hdr, "video/mp4"))
    check("rejects HTML/ftyp polyglot (<!--ftyp)", not r2_storage.validate_video_header(polyglot_html, "video/mp4"))
    check("rejects SVG/ftyp polyglot (<svgftyp)", not r2_storage.validate_video_header(polyglot_svg, "video/quicktime"))
    check("rejects oversized ftyp box (>4096)", not r2_storage.validate_video_header(oversized_ftyp, "video/mp4"))
    check("rejects ASCII prefix before mdat", not r2_storage.validate_video_header(ascii_mdat, "video/mp4"))
    check("rejects disguised SVG", not r2_storage.validate_video_header(svg_hdr, "video/quicktime"))
    check("rejects disguised ZIP", not r2_storage.validate_video_header(zip_hdr, "video/mp4"))
    check("rejects empty/short bytes", not r2_storage.validate_video_header(b"ftyp", "video/mp4"))
    check("rejects unallowlisted MIME", not r2_storage.validate_video_header(mp4_hdr, "text/html"))

    check("accepts JPEG thumbnail header", r2_storage.validate_jpeg_header(jpeg_hdr))
    check("rejects HTML as JPEG thumbnail", not r2_storage.validate_jpeg_header(html_hdr))
    check("rejects empty bytes as JPEG", not r2_storage.validate_jpeg_header(b""))


def test_delete_objects_with_failures_tracks_errors() -> None:
    keys = ("R2_ACCOUNT_ID", "CLOUDFLARE_ACCOUNT_ID", "R2_WORKOUT_VIDEOS_BUCKET",
            "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    saved_env = {k: os.environ.get(k) for k in keys}
    saved_del = r2_storage.delete_object
    try:
        # Unconfigured R2 with non-empty keys reports all keys as failed
        for k in keys:
            os.environ.pop(k, None)
        removed, failed = r2_storage.delete_objects_with_failures(["u/1/a.mp4", "u/1/a.jpg"])
        check("unconfigured R2 marks non-empty keys failed",
              removed == 0 and failed == ["u/1/a.mp4", "u/1/a.jpg"], (removed, failed))
        removed0, failed0 = r2_storage.delete_objects_with_failures([])
        check("unconfigured R2 with empty list succeeds", removed0 == 0 and failed0 == [])

        # Partial failure returns exact failed keys
        def flaky_delete(key: str, *, cfg=None) -> bool:
            if key.endswith(".jpg"):
                raise r2_storage.R2RequestError("transient 503")
            return True

        r2_storage.delete_object = flaky_delete
        removed_p, failed_p = r2_storage.delete_objects_with_failures(
            ["u/1/a.mp4", "u/1/a.jpg", "u/1/a.mp4"], cfg=CFG,
        )
        check("partial failure dedupes and returns remaining failed keys",
              removed_p == 1 and failed_p == ["u/1/a.jpg"], (removed_p, failed_p))
    finally:
        r2_storage.delete_object = saved_del
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_load_config_fails_closed_when_missing() -> None:
    keys = (
        "R2_ACCOUNT_ID", "CLOUDFLARE_ACCOUNT_ID",
        "R2_WORKOUT_VIDEOS_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY",
        "R2_UPLOADS_BUCKET", "R2_UPLOADS_ACCESS_KEY_ID", "R2_UPLOADS_SECRET_ACCESS_KEY",
        "R2_REFERENCE_BUCKET", "R2_REFERENCE_ACCESS_KEY_ID", "R2_REFERENCE_SECRET_ACCESS_KEY",
    )
    saved = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        check("unconfigured returns None", r2_storage.load_config() is None and not r2_storage.is_configured())
        check("uploads unconfigured returns None",
              r2_storage.load_uploads_config() is None and not r2_storage.is_uploads_configured())
        check("reference unconfigured returns None",
              r2_storage.load_reference_config() is None and not r2_storage.is_reference_configured())
        os.environ["CLOUDFLARE_ACCOUNT_ID"] = "acct-fallback"
        os.environ["R2_WORKOUT_VIDEOS_BUCKET"] = "bkt"
        os.environ["R2_ACCESS_KEY_ID"] = "k"
        os.environ["R2_SECRET_ACCESS_KEY"] = "s"
        cfg = r2_storage.load_config()
        check("falls back to CLOUDFLARE_ACCOUNT_ID", cfg is not None and cfg.account_id == "acct-fallback", cfg)
        check("uploads bucket stays unconfigured when only workout videos configured",
              r2_storage.load_uploads_config() is None)
        os.environ["R2_UPLOADS_BUCKET"] = "autome-uploads"
        os.environ["R2_UPLOADS_ACCESS_KEY_ID"] = "uk"
        os.environ["R2_UPLOADS_SECRET_ACCESS_KEY"] = "us"
        ucfg = r2_storage.load_uploads_config()
        check("uploads config loads independently",
              ucfg is not None and ucfg.bucket == "autome-uploads" and ucfg.access_key_id == "uk", ucfg)
        check("reference stays isolated from uploads credentials",
              r2_storage.load_reference_config() is None)
        os.environ["R2_REFERENCE_BUCKET"] = "autome-reference"
        os.environ["R2_REFERENCE_ACCESS_KEY_ID"] = "rk"
        os.environ["R2_REFERENCE_SECRET_ACCESS_KEY"] = "rs"
        rcfg = r2_storage.load_reference_config()
        check("reference config loads independently",
              rcfg is not None and rcfg.bucket == "autome-reference" and rcfg.access_key_id == "rk", rcfg)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_signed_headers_with_query_params() -> None:
    url, hdrs = r2_storage._signed_headers(
        "GET",
        CFG,
        "",
        query_params={"list-type": "2", "prefix": "uploads/abc/"},
        now=NOW,
    )
    parsed = urlparse(url)
    check("bucket-level ListObjectsV2 URL has canonical sorted query",
          parsed.path == "/autome-workout-videos"
          and parsed.query == "list-type=2&prefix=uploads%2Fabc%2F",
          url)
    check("Authorization header carries SigV4 credential and signature",
          hdrs.get("Authorization", "").startswith(
              "AWS4-HMAC-SHA256 Credential=AKIA_TEST_KEY/20261130/auto/s3/aws4_request"
          ),
          hdrs)


def test_list_objects_and_multipart_upload() -> None:
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    xml_page1 = b"""<?xml version="1.0" encoding="UTF-8"?>
    <ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
      <IsTruncated>true</IsTruncated>
      <NextContinuationToken>tok-2</NextContinuationToken>
      <Contents><Key>uploads/a/1.png</Key><Size>123</Size><ETag>"e1"</ETag></Contents>
    </ListBucketResult>"""
    xml_page2 = b"""<?xml version="1.0" encoding="UTF-8"?>
    <ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
      <IsTruncated>false</IsTruncated>
      <Contents><Key>uploads/a/2.pdf</Key><Size>456</Size><ETag>"e2"</ETag></Contents>
    </ListBucketResult>"""

    calls = []

    class _Resp:
        def __init__(self, status_code=200, content=b"", headers=None):
            self.status_code = status_code
            self.content = content
            self.headers = headers or {}
        def iter_content(self, chunk_size=1024):
            yield self.content
        def close(self):
            pass

    def fake_get(url, headers=None, timeout=None, stream=False):
        calls.append(("GET", url))
        if "continuation-token=tok-2" in url:
            return _Resp(200, xml_page2)
        return _Resp(200, xml_page1)

    with patch.object(r2_storage.requests, "get", side_effect=fake_get):
        objs = r2_storage.list_objects("uploads/a/", cfg=CFG)
    check("list_objects paginates ListObjectsV2 XML cleanly",
          objs == [
              {"key": "uploads/a/1.png", "size": 123, "etag": "e1"},
              {"key": "uploads/a/2.pdf", "size": 456, "etag": "e2"},
          ],
          objs)

    # Multipart upload: 2 parts of 10 bytes + 5 bytes with low threshold
    mp_calls = []

    def fake_post(url, headers=None, data=None, timeout=None):
        mp_calls.append(("POST", url))
        if "uploads=" in url:
            return _Resp(200, b"<InitiateMultipartUploadResult><UploadId>up-1</UploadId></InitiateMultipartUploadResult>")
        return _Resp(200, b"<CompleteMultipartUploadResult><ETag>\"final-etag\"</ETag></CompleteMultipartUploadResult>")

    def fake_put(url, headers=None, data=None, timeout=None):
        mp_calls.append(("PUT", url, len(data)))
        return _Resp(200, b"", headers={"ETag": f"\"etag-{len(mp_calls)}\""})

    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "big.bin"
        f.write_bytes(b"A" * 25)
        with patch.object(r2_storage.requests, "post", side_effect=fake_post), \
             patch.object(r2_storage.requests, "put", side_effect=fake_put):
            res = r2_storage.upload_file(
                "cache/big.bin", f, cfg=CFG, multipart_threshold=20, part_size=10,
            )
    check("multipart upload sends init, 3 parts, complete",
          res == {"etag": "final-etag", "size": 25}
          and len([c for c in mp_calls if c[0] == "PUT"]) == 3
          and len([c for c in mp_calls if c[0] == "POST"]) == 2,
          (res, mp_calls))


def test_get_object_enforces_max_bytes() -> None:
    from unittest.mock import patch

    class _StreamResp:
        status_code = 200
        headers = {"Content-Type": "image/png"}
        def iter_content(self, chunk_size=1024):
            yield b"0123456789"
            yield b"0123456789"
        def close(self):
            pass

    raised = False
    with patch.object(r2_storage.requests, "get", return_value=_StreamResp()):
        try:
            r2_storage.get_object("uploads/a/huge.png", cfg=CFG, max_bytes=15)
        except ValueError:
            raised = True
    check("get_object enforces max_bytes while streaming", raised)


def test_xml_safety_and_pagination_guards() -> None:
    from unittest.mock import patch

    xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY x "boom">]><ListBucketResult>&x;</ListBucketResult>'
    rejected = False
    try:
        r2_storage._parse_s3_xml(xxe)
    except r2_storage.R2RequestError:
        rejected = True
    check("S3 XML parser rejects DTD/ENTITY declarations", rejected)

    oversized = False
    try:
        r2_storage._parse_s3_xml(b"<a/>", max_bytes=2)
    except r2_storage.R2RequestError:
        oversized = True
    check("S3 XML parser rejects oversized XML responses", oversized)

    # Repeating continuation token aborts instead of looping forever
    loop_xml = b"""<ListBucketResult>
      <IsTruncated>true</IsTruncated>
      <NextContinuationToken>same-tok</NextContinuationToken>
      <Contents><Key>uploads/a/1.png</Key><Size>1</Size><ETag>"e"</ETag></Contents>
    </ListBucketResult>"""

    class _LoopResp:
        status_code = 200
        content = loop_xml

    loop_err = False
    with patch.object(r2_storage.requests, "get", return_value=_LoopResp()):
        try:
            r2_storage.list_objects("uploads/a/", cfg=CFG)
        except r2_storage.R2RequestError as e:
            loop_err = "repeating" in str(e)
    check("list_objects aborts on repeating continuation token", loop_err)

    # Header CRLF injection rejected
    crlf_rejected = False
    try:
        r2_storage.presign_put("u/1/x.mp4", content_type="video/mp4\r\nX-Evil: 1", content_length=10, cfg=CFG, now=NOW)
    except ValueError:
        crlf_rejected = True
    check("presign_put rejects CRLF in content_type", crlf_rejected)


def test_multipart_abort_and_200_error_xml() -> None:
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    class _Resp:
        def __init__(self, status_code=200, content=b"", headers=None):
            self.status_code = status_code
            self.content = content
            self.headers = headers or {}

    # Case 1: UploadPart 500 -> AbortMultipartUpload DELETE issued
    aborts = []

    def post_init(url, headers=None, data=None, timeout=None):
        return _Resp(200, b"<InitiateMultipartUploadResult><UploadId>up-fail</UploadId></InitiateMultipartUploadResult>")

    def put_fail(url, headers=None, data=None, timeout=None):
        return _Resp(500, b"boom")

    def del_abort(url, headers=None, timeout=None):
        aborts.append(url)
        return _Resp(204)

    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "big.bin"
        f.write_bytes(b"B" * 25)
        raised = False
        with patch.object(r2_storage.requests, "post", side_effect=post_init), \
             patch.object(r2_storage.requests, "put", side_effect=put_fail), \
             patch.object(r2_storage.requests, "delete", side_effect=del_abort):
            try:
                r2_storage.upload_file("cache/big.bin", f, cfg=CFG, multipart_threshold=20, part_size=10)
            except r2_storage.R2RequestError:
                raised = True
        check("multipart part failure raises and sends AbortMultipartUpload",
              raised and len(aborts) == 1 and "uploadId=up-fail" in aborts[0], aborts)

        # Case 2: CompleteMultipartUpload HTTP 200 with <Error> XML -> raises and aborts
        aborts2 = []

        def post_200_err(url, headers=None, data=None, timeout=None):
            if "uploads=" in url:
                return _Resp(200, b"<InitiateMultipartUploadResult><UploadId>up-200err</UploadId></InitiateMultipartUploadResult>")
            return _Resp(200, b"<Error><Code>InternalError</Code><Message>assembly failed</Message></Error>")

        def put_ok(url, headers=None, data=None, timeout=None):
            return _Resp(200, b"", headers={"ETag": '"e1"'})

        def del_abort2(url, headers=None, timeout=None):
            aborts2.append(url)
            return _Resp(204)

        raised2 = False
        with patch.object(r2_storage.requests, "post", side_effect=post_200_err), \
             patch.object(r2_storage.requests, "put", side_effect=put_ok), \
             patch.object(r2_storage.requests, "delete", side_effect=del_abort2):
            try:
                r2_storage.upload_file("cache/big.bin", f, cfg=CFG, multipart_threshold=20, part_size=10)
            except r2_storage.R2RequestError as e:
                raised2 = "InternalError" in str(e)
        check("multipart HTTP 200 <Error> XML raises and aborts",
              raised2 and len(aborts2) == 1 and "uploadId=up-200err" in aborts2[0], aborts2)

        # Case 3: KeyboardInterrupt aborts multipart upload too (BaseException)
        aborts3 = []

        def put_interrupt(url, headers=None, data=None, timeout=None):
            raise KeyboardInterrupt()

        def del_abort3(url, headers=None, timeout=None):
            aborts3.append(url)
            return _Resp(204)

        interrupted = False
        with patch.object(r2_storage.requests, "post", side_effect=post_init), \
             patch.object(r2_storage.requests, "put", side_effect=put_interrupt), \
             patch.object(r2_storage.requests, "delete", side_effect=del_abort3):
            try:
                r2_storage.upload_file("cache/big.bin", f, cfg=CFG, multipart_threshold=20, part_size=10)
            except KeyboardInterrupt:
                interrupted = True
        check("multipart KeyboardInterrupt still aborts upload",
              interrupted and len(aborts3) == 1, aborts3)


def test_iter_object_stream_always_closes_response() -> None:
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    class _TrackedResp:
        def __init__(self, status_code=200, chunks=(b"abc", b"def")):
            self.status_code = status_code
            self.headers = {"Content-Length": "6", "Content-Type": "application/octet-stream"}
            self._chunks = chunks
            self.closed = 0
        def iter_content(self, chunk_size=1024):
            for c in self._chunks:
                yield c
        def close(self):
            self.closed += 1

    # Unstarted iterator closed -> resp.close() still called!
    r1 = _TrackedResp()
    with patch.object(r2_storage.requests, "get", return_value=r1):
        stream = r2_storage.iter_object("uploads/a/1.bin", cfg=CFG)
        assert stream is not None
        chunks, _sz, _ct = stream
        chunks.close()
    check("unstarted iter_object closes HTTP response on .close()", r1.closed == 1, r1.closed)

    # download_file failure before reading still closes HTTP response and cleans .part
    r2 = _TrackedResp()
    with tempfile.TemporaryDirectory() as td:
        bad_dest = Path(td) / "sub"
        bad_dest.mkdir()
        # Writing over a directory triggers OSError on os.replace; .part cleaned + resp closed
        with patch.object(r2_storage.requests, "get", return_value=r2):
            errored = False
            try:
                r2_storage.download_file("uploads/a/1.bin", bad_dest, cfg=CFG)
            except OSError:
                errored = True
        leftovers = list(Path(td).glob("*.part"))
    check("download_file failure closes HTTP response and removes .part",
          errored and r2.closed == 1 and not leftovers, (errored, r2.closed, leftovers))


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
