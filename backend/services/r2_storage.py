"""Pure-Python AWS Signature V4 client for Cloudflare R2 (HUD-504, HUD-508).

Uses only Python stdlib (`hmac`, `hashlib`, `urllib.parse`, `datetime`, `xml`)
plus `requests` (already in requirements.txt) — zero new third-party
dependencies.

Configured via environment variables (all buckets share R2_ACCOUNT_ID /
CLOUDFLARE_ACCOUNT_ID, with separate bucket-scoped R2 S3 API tokens):
  Workout videos (HUD-504):
    R2_WORKOUT_VIDEOS_BUCKET  (e.g. "autome-workout-videos")
    R2_ACCESS_KEY_ID
    R2_SECRET_ACCESS_KEY
  User uploads & genome outputs (HUD-508):
    R2_UPLOADS_BUCKET         (e.g. "autome-uploads")
    R2_UPLOADS_ACCESS_KEY_ID
    R2_UPLOADS_SECRET_ACCESS_KEY
  Bioinformatics reference caches & tools (HUD-508):
    R2_REFERENCE_BUCKET       (e.g. "autome-reference")
    R2_REFERENCE_ACCESS_KEY_ID
    R2_REFERENCE_SECRET_ACCESS_KEY
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import quote, urlencode
from xml.parsers import expat

import requests

logger = logging.getLogger(__name__)

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"
R2_REGION = "auto"
R2_SERVICE = "s3"
_TIMEOUT = (10, 30)
_TRANSFER_TIMEOUT = (15, 300)
MULTIPART_THRESHOLD_BYTES = 64 * 1024 * 1024  # 64 MiB
MULTIPART_PART_BYTES = 32 * 1024 * 1024       # 32 MiB per part (>= 5 MiB S3 min)
_MAX_XML_BYTES = 10 * 1024 * 1024             # 10 MiB S3 XML response cap
_MAX_LIST_PAGES = 10_000


class R2NotConfiguredError(RuntimeError):
    """Raised when R2 credentials or bucket are not configured."""


class R2RequestError(RuntimeError):
    """Raised when an R2 S3 API call fails unexpectedly."""


@dataclass(frozen=True)
class R2Config:
    account_id: str
    bucket: str
    access_key_id: str
    secret_access_key: str

    @property
    def host(self) -> str:
        return f"{self.account_id}.r2.cloudflarestorage.com"

    @property
    def endpoint(self) -> str:
        return f"https://{self.host}"


def _load_bucket_config(bucket_env: str, key_id_env: str, secret_env: str) -> Optional[R2Config]:
    account_id = (os.getenv("R2_ACCOUNT_ID") or os.getenv("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    bucket = (os.getenv(bucket_env) or "").strip()
    access_key_id = (os.getenv(key_id_env) or "").strip()
    secret_access_key = (os.getenv(secret_env) or "").strip()
    if not (account_id and bucket and access_key_id and secret_access_key):
        return None
    return R2Config(
        account_id=account_id,
        bucket=bucket,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    )


def load_config() -> Optional[R2Config]:
    """Return R2Config for workout videos when all required env vars are set, else None."""
    return _load_bucket_config("R2_WORKOUT_VIDEOS_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")


def is_configured() -> bool:
    return load_config() is not None


def load_uploads_config() -> Optional[R2Config]:
    """Return R2Config for the private user uploads & genome bucket (`autome-uploads`)."""
    return _load_bucket_config("R2_UPLOADS_BUCKET", "R2_UPLOADS_ACCESS_KEY_ID", "R2_UPLOADS_SECRET_ACCESS_KEY")


def is_uploads_configured() -> bool:
    return load_uploads_config() is not None


def load_reference_config() -> Optional[R2Config]:
    """Return R2Config for the bioinformatics reference cache bucket (`autome-reference`)."""
    return _load_bucket_config("R2_REFERENCE_BUCKET", "R2_REFERENCE_ACCESS_KEY_ID", "R2_REFERENCE_SECRET_ACCESS_KEY")


def is_reference_configured() -> bool:
    return load_reference_config() is not None


def _require_config(cfg: Optional[R2Config] = None) -> R2Config:
    resolved = cfg or load_config()
    if resolved is None:
        raise R2NotConfiguredError("Cloudflare R2 storage is not configured")
    return resolved


def _check_header_value(name: str, value: str) -> str:
    cleaned = value.strip()
    if "\r" in cleaned or "\n" in cleaned or "\x00" in cleaned:
        raise ValueError(f"Invalid header value for {name}")
    return cleaned


def _parse_s3_xml(content: bytes, *, max_bytes: int = _MAX_XML_BYTES) -> ET.Element:
    """Parse an S3 XML response while rejecting DTDs/entities and oversized payloads."""
    if len(content) > max_bytes:
        raise R2RequestError(f"R2 XML response exceeds {max_bytes} bytes")
    parser = expat.ParserCreate()

    def _forbid(*_args, **_kwargs):
        raise R2RequestError("R2 XML response contained forbidden DTD/entity declaration")

    parser.StartDoctypeDeclHandler = _forbid
    parser.EntityDeclHandler = _forbid
    parser.UnparsedEntityDeclHandler = _forbid
    parser.ExternalEntityRefHandler = _forbid
    try:
        parser.Parse(content, True)
    except R2RequestError:
        raise
    except expat.ExpatError as e:
        raise R2RequestError(f"R2 invalid XML: {e}") from e
    try:
        return ET.fromstring(content)
    except ET.ParseError as e:
        raise R2RequestError(f"R2 invalid XML: {e}") from e


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, date_stamp: str, region: str = R2_REGION, service: str = R2_SERVICE) -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def _encode_key(key: str) -> str:
    clean = key.lstrip("/")
    return quote(clean, safe="/-_.~")


def _canonical_uri(bucket: str, key: str) -> str:
    clean_bucket = quote(bucket, safe="-_.~")
    clean_key = _encode_key(key)
    return f"/{clean_bucket}/{clean_key}" if clean_key else f"/{clean_bucket}"


def _canonical_query(params: dict[str, str]) -> str:
    pairs = sorted((quote(str(k), safe="-_.~"), quote(str(v), safe="-_.~")) for k, v in params.items())
    return "&".join(f"{k}={v}" for k, v in pairs)


def _now_utc(now: Optional[datetime] = None) -> datetime:
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def presign_put(
    key: str,
    *,
    content_type: str,
    content_length: int,
    expires_seconds: int = 600,
    cfg: Optional[R2Config] = None,
    now: Optional[datetime] = None,
) -> str:
    """Create a SigV4 presigned PUT URL locked to exact Content-Type and Content-Length."""
    c = _require_config(cfg)
    if not (1 <= expires_seconds <= 3600):
        raise ValueError("expires_seconds must be between 1 and 3600")
    if content_length <= 0:
        raise ValueError("content_length must be positive")

    dt = _now_utc(now)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    credential_scope = f"{date_stamp}/{R2_REGION}/{R2_SERVICE}/aws4_request"
    signed_headers = "content-length;content-type;host"

    query = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{c.access_key_id}/{credential_scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires_seconds),
        "X-Amz-SignedHeaders": signed_headers,
    }
    canon_uri = _canonical_uri(c.bucket, key)
    canon_query = _canonical_query(query)
    canon_headers = (
        f"content-length:{int(content_length)}\n"
        f"content-type:{_check_header_value('content-type', content_type)}\n"
        f"host:{c.host}\n"
    )
    canon_req = f"PUT\n{canon_uri}\n{canon_query}\n{canon_headers}\n{signed_headers}\nUNSIGNED-PAYLOAD"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
        f"{hashlib.sha256(canon_req.encode('utf-8')).hexdigest()}"
    )
    signature = hmac.new(
        _signing_key(c.secret_access_key, date_stamp),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{c.endpoint}{canon_uri}?{canon_query}&X-Amz-Signature={signature}"


def presign_get(
    key: str,
    *,
    expires_seconds: int = 900,
    response_content_type: Optional[str] = None,
    response_content_disposition: Optional[str] = "inline",
    cfg: Optional[R2Config] = None,
    now: Optional[datetime] = None,
) -> str:
    """Create a short-lived SigV4 presigned GET URL for safe inline video/thumbnail playback."""
    c = _require_config(cfg)
    if not (1 <= expires_seconds <= 3600):
        raise ValueError("expires_seconds must be between 1 and 3600")

    dt = _now_utc(now)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    credential_scope = f"{date_stamp}/{R2_REGION}/{R2_SERVICE}/aws4_request"
    signed_headers = "host"

    query = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{c.access_key_id}/{credential_scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires_seconds),
        "X-Amz-SignedHeaders": signed_headers,
    }
    if response_content_type:
        query["response-content-type"] = response_content_type
    if response_content_disposition:
        query["response-content-disposition"] = response_content_disposition

    canon_uri = _canonical_uri(c.bucket, key)
    canon_query = _canonical_query(query)
    canon_headers = f"host:{c.host}\n"
    canon_req = f"GET\n{canon_uri}\n{canon_query}\n{canon_headers}\n{signed_headers}\nUNSIGNED-PAYLOAD"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
        f"{hashlib.sha256(canon_req.encode('utf-8')).hexdigest()}"
    )
    signature = hmac.new(
        _signing_key(c.secret_access_key, date_stamp),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{c.endpoint}{canon_uri}?{canon_query}&X-Amz-Signature={signature}"


def _signed_headers(
    method: str,
    c: R2Config,
    key: str,
    *,
    query_params: Optional[dict[str, str]] = None,
    extra_headers: Optional[dict[str, str]] = None,
    payload_hash: str = EMPTY_SHA256,
    now: Optional[datetime] = None,
) -> tuple[str, dict[str, str]]:
    dt = _now_utc(now)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    credential_scope = f"{date_stamp}/{R2_REGION}/{R2_SERVICE}/aws4_request"
    canon_uri = _canonical_uri(c.bucket, key)
    canon_query = _canonical_query(query_params) if query_params else ""

    hdrs: dict[str, str] = {
        "host": c.host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if extra_headers:
        for k, v in extra_headers.items():
            lk = _check_header_value("header-name", k.lower())
            hdrs[lk] = _check_header_value(lk, v)

    sorted_keys = sorted(hdrs.keys())
    canon_headers = "".join(f"{k}:{hdrs[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)
    canon_req = f"{method}\n{canon_uri}\n{canon_query}\n{canon_headers}\n{signed_headers}\n{payload_hash}"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
        f"{hashlib.sha256(canon_req.encode('utf-8')).hexdigest()}"
    )
    signature = hmac.new(
        _signing_key(c.secret_access_key, date_stamp),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    req_headers = {k: v for k, v in hdrs.items() if k != "host"}
    req_headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={c.access_key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    url = f"{c.endpoint}{canon_uri}" + (f"?{canon_query}" if canon_query else "")
    return url, req_headers


def head_object(key: str, *, cfg: Optional[R2Config] = None) -> Optional[dict]:
    """Return {'content_length', 'content_type', 'etag'} if the object exists, else None."""
    c = _require_config(cfg)
    url, headers = _signed_headers("HEAD", c, key)
    try:
        resp = requests.head(url, headers=headers, timeout=_TIMEOUT)
    except requests.RequestException as e:
        raise R2RequestError(f"R2 HEAD failed: {e}") from e
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise R2RequestError(f"R2 HEAD returned {resp.status_code}")
    raw_len = resp.headers.get("Content-Length")
    return {
        "content_length": int(raw_len) if raw_len and raw_len.isdigit() else 0,
        "content_type": (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower(),
        "etag": (resp.headers.get("ETag") or "").strip('"'),
    }


def get_object_range(key: str, start_byte: int = 0, end_byte: int = 15, *, cfg: Optional[R2Config] = None) -> Optional[bytes]:
    """Read a small leading byte range from an R2 object (for container magic-byte checks)."""
    c = _require_config(cfg)
    url, headers = _signed_headers("GET", c, key, extra_headers={"range": f"bytes={int(start_byte)}-{int(end_byte)}"})
    try:
        resp = requests.get(url, headers=headers, timeout=_TIMEOUT)
    except requests.RequestException as e:
        raise R2RequestError(f"R2 range GET failed: {e}") from e
    if resp.status_code == 404:
        return None
    if resp.status_code not in (200, 206):
        raise R2RequestError(f"R2 range GET returned {resp.status_code}")
    return resp.content


def download_object_bytes(
    key: str,
    *,
    max_bytes: int = 2 * 1024 * 1024,
    max_seconds: float = 30.0,
    cfg: Optional[R2Config] = None,
) -> Optional[bytes]:
    """Download a small R2 object (e.g. JPEG poster thumbnail) with a strict byte cap."""
    c = _require_config(cfg)
    url, headers = _signed_headers("GET", c, key)
    deadline = time.monotonic() + max(1.0, float(max_seconds))
    try:
        with requests.get(
            url, headers=headers, stream=True, allow_redirects=False, timeout=_TIMEOUT,
        ) as resp:
            if resp.status_code == 404:
                return None
            if resp.status_code != 200:
                raise R2RequestError(f"R2 GET returned {resp.status_code}")
            raw_len = resp.headers.get("Content-Length")
            if raw_len and raw_len.isdigit() and int(raw_len) > max_bytes:
                raise R2RequestError("R2 object exceeds maximum allowed size")
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_content(chunk_size=65536):
                if time.monotonic() > deadline:
                    raise R2RequestError("R2 download exceeded time budget")
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise R2RequestError("R2 object exceeds maximum allowed size")
                chunks.append(chunk)
            return b"".join(chunks)
    except requests.RequestException as e:
        raise R2RequestError(f"R2 GET failed: {e}") from e


def download_object_to_file(
    key: str,
    dest_path: str | os.PathLike[str],
    *,
    max_bytes: int = 250 * 1024 * 1024,
    max_seconds: float = 30.0,
    cfg: Optional[R2Config] = None,
) -> Optional[int]:
    """Stream an R2 object directly to a local file with strict byte and wall-clock caps.

    Uses server-side SigV4 Authorization headers (with redirects disabled) so
    presigned URLs are never passed to child processes. Returns bytes written,
    or None on 404.
    """
    c = _require_config(cfg)
    url, headers = _signed_headers("GET", c, key)
    deadline = time.monotonic() + max(1.0, float(max_seconds))
    try:
        with requests.get(
            url, headers=headers, stream=True, allow_redirects=False, timeout=(10, 15),
        ) as resp:
            if resp.status_code == 404:
                return None
            if resp.status_code != 200:
                raise R2RequestError(f"R2 GET returned {resp.status_code}")
            raw_len = resp.headers.get("Content-Length")
            if raw_len and raw_len.isdigit() and int(raw_len) > max_bytes:
                raise R2RequestError("R2 object exceeds maximum allowed size")
            total = 0
            try:
                with open(dest_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=262144):
                        if time.monotonic() > deadline:
                            raise R2RequestError("R2 download exceeded time budget")
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise R2RequestError("R2 object exceeds maximum allowed size")
                        f.write(chunk)
            except BaseException:
                try:
                    Path(dest_path).unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            return total
    except requests.RequestException as e:
        raise R2RequestError(f"R2 download failed: {e}") from e


def delete_object(key: str, *, cfg: Optional[R2Config] = None) -> bool:
    """Delete an object from R2. Returns True on 204/200/404, raises on other errors."""
    c = _require_config(cfg)
    url, headers = _signed_headers("DELETE", c, key)
    try:
        resp = requests.delete(url, headers=headers, timeout=_TIMEOUT)
    except requests.RequestException as e:
        raise R2RequestError(f"R2 DELETE failed: {e}") from e
    if resp.status_code in (200, 204, 404):
        return True
    raise R2RequestError(f"R2 DELETE returned {resp.status_code}")


def put_object(
    key: str,
    data: bytes,
    *,
    content_type: str = "application/octet-stream",
    cfg: Optional[R2Config] = None,
) -> dict:
    """Upload in-memory bytes to R2 with full SHA-256 payload signing."""
    c = _require_config(cfg)
    payload_hash = hashlib.sha256(data).hexdigest()
    url, headers = _signed_headers(
        "PUT",
        c,
        key,
        extra_headers={
            "content-type": content_type,
            "content-length": str(len(data)),
        },
        payload_hash=payload_hash,
    )
    try:
        resp = requests.put(url, headers=headers, data=data, timeout=_TRANSFER_TIMEOUT)
    except requests.RequestException as e:
        raise R2RequestError(f"R2 PUT failed: {e}") from e
    if resp.status_code not in (200, 201):
        raise R2RequestError(f"R2 PUT returned {resp.status_code}")
    return {
        "etag": (resp.headers.get("ETag") or "").strip('"'),
        "size": len(data),
    }


def get_object(
    key: str,
    *,
    cfg: Optional[R2Config] = None,
    max_bytes: Optional[int] = None,
) -> Optional[tuple[bytes, str]]:
    """Fetch an object from R2. Returns (bytes, content_type) or None on 404.

    When `max_bytes` is set, enforces the ceiling while streaming so an
    unexpectedly huge object cannot exhaust memory.
    """
    c = _require_config(cfg)
    url, headers = _signed_headers("GET", c, key)
    try:
        resp = requests.get(url, headers=headers, timeout=_TRANSFER_TIMEOUT, stream=True)
    except requests.RequestException as e:
        raise R2RequestError(f"R2 GET failed: {e}") from e
    try:
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise R2RequestError(f"R2 GET returned {resp.status_code}")
        raw_len = resp.headers.get("Content-Length")
        if max_bytes is not None and raw_len and raw_len.isdigit() and int(raw_len) > max_bytes:
            raise ValueError(f"R2 object exceeds max_bytes ({max_bytes})")
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=256 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise ValueError(f"R2 object exceeds max_bytes ({max_bytes})")
            chunks.append(chunk)
        ctype = (resp.headers.get("Content-Type") or "application/octet-stream").split(";")[0].strip().lower()
        return b"".join(chunks), ctype
    finally:
        resp.close()


class _R2Stream:
    """Closable streaming iterator that guarantees HTTP response closure even if never iterated."""

    def __init__(self, resp: requests.Response, chunk_size: int) -> None:
        self._resp = resp
        self._chunk_size = chunk_size
        self._iter: Optional[Iterator[bytes]] = None
        self._closed = False

    def __iter__(self) -> "_R2Stream":
        return self

    def __next__(self) -> bytes:
        if self._closed:
            raise StopIteration
        if self._iter is None:
            self._iter = self._resp.iter_content(chunk_size=self._chunk_size)
        try:
            while True:
                chunk = next(self._iter)
                if chunk:
                    return chunk
        except StopIteration:
            self.close()
            raise
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._resp.close()
            except Exception:  # noqa: BLE001
                pass

    def __del__(self) -> None:
        self.close()


def iter_object(
    key: str,
    *,
    cfg: Optional[R2Config] = None,
    chunk_size: int = 1024 * 1024,
) -> Optional[tuple[_R2Stream, Optional[int], str]]:
    """Open a streaming GET for an R2 object.

    Returns `(closable_byte_iterator, content_length_or_None, content_type)` or
    None on 404. Calling `.close()` always releases the HTTP connection even if
    no chunks were pulled.
    """
    c = _require_config(cfg)
    url, headers = _signed_headers("GET", c, key)
    try:
        resp = requests.get(url, headers=headers, timeout=_TRANSFER_TIMEOUT, stream=True)
    except requests.RequestException as e:
        raise R2RequestError(f"R2 streaming GET failed: {e}") from e
    if resp.status_code == 404:
        resp.close()
        return None
    if resp.status_code != 200:
        code = resp.status_code
        resp.close()
        raise R2RequestError(f"R2 streaming GET returned {code}")
    raw_len = resp.headers.get("Content-Length")
    size = int(raw_len) if raw_len and raw_len.isdigit() else None
    ctype = (resp.headers.get("Content-Type") or "application/octet-stream").split(";")[0].strip().lower()
    return _R2Stream(resp, chunk_size), size, ctype


def _xml_text(elem: ET.Element, tag: str) -> Optional[str]:
    """Read child element text regardless of XML namespace."""
    for child in elem:
        local = child.tag.rsplit("}", 1)[-1]
        if local == tag:
            return child.text
    return None


def list_objects(
    prefix: str = "",
    *,
    cfg: Optional[R2Config] = None,
    max_keys: Optional[int] = None,
) -> list[dict]:
    """List objects in an R2 bucket via paginated ListObjectsV2.

    Returns `[{'key': str, 'size': int, 'etag': str}, ...]`.
    """
    c = _require_config(cfg)
    out: list[dict] = []
    continuation: Optional[str] = None
    seen_tokens: set[str] = set()
    for _page in range(_MAX_LIST_PAGES):
        params: dict[str, str] = {"list-type": "2"}
        if prefix:
            params["prefix"] = prefix.lstrip("/")
        if continuation:
            params["continuation-token"] = continuation
        if max_keys is not None:
            remaining = max_keys - len(out)
            if remaining <= 0:
                break
            params["max-keys"] = str(min(1000, remaining))
        url, headers = _signed_headers("GET", c, "", query_params=params)
        try:
            resp = requests.get(url, headers=headers, timeout=_TIMEOUT)
        except requests.RequestException as e:
            raise R2RequestError(f"R2 ListObjectsV2 failed: {e}") from e
        if resp.status_code != 200:
            raise R2RequestError(f"R2 ListObjectsV2 returned {resp.status_code}")
        root = _parse_s3_xml(resp.content)
        if root.tag.rsplit("}", 1)[-1] == "Error":
            code = _xml_text(root, "Code") or "unknown"
            raise R2RequestError(f"R2 ListObjectsV2 error: {code}")
        for child in root:
            if child.tag.rsplit("}", 1)[-1] != "Contents":
                continue
            k = _xml_text(child, "Key")
            s = _xml_text(child, "Size")
            e = _xml_text(child, "ETag") or ""
            if k is not None:
                out.append({
                    "key": k,
                    "size": int(s) if s and s.isdigit() else 0,
                    "etag": e.strip('"'),
                })
                if max_keys is not None and len(out) >= max_keys:
                    return out
        truncated = (_xml_text(root, "IsTruncated") or "").lower() == "true"
        continuation = _xml_text(root, "NextContinuationToken")
        if not truncated or not continuation:
            return out
        if continuation in seen_tokens:
            raise R2RequestError("R2 ListObjectsV2 returned repeating continuation token")
        seen_tokens.add(continuation)
    raise R2RequestError(f"R2 ListObjectsV2 exceeded {_MAX_LIST_PAGES} pages")


def _upload_file_multipart(
    c: R2Config,
    key: str,
    local_path: Path,
    *,
    content_type: str,
    part_size: int,
) -> dict:
    """Upload a large local file via S3 Multipart Upload without buffering in RAM."""
    init_url, init_headers = _signed_headers(
        "POST",
        c,
        key,
        query_params={"uploads": ""},
        extra_headers={"content-type": content_type},
        payload_hash=EMPTY_SHA256,
    )
    try:
        init_resp = requests.post(init_url, headers=init_headers, timeout=_TIMEOUT)
    except requests.RequestException as e:
        raise R2RequestError(f"R2 CreateMultipartUpload failed: {e}") from e
    if init_resp.status_code != 200:
        raise R2RequestError(f"R2 CreateMultipartUpload returned {init_resp.status_code}")
    init_root = _parse_s3_xml(init_resp.content)
    if init_root.tag.rsplit("}", 1)[-1] == "Error":
        code = _xml_text(init_root, "Code") or "unknown"
        raise R2RequestError(f"R2 CreateMultipartUpload error: {code}")
    upload_id = _xml_text(init_root, "UploadId")
    if not upload_id:
        raise R2RequestError("R2 CreateMultipartUpload response missing UploadId")

    parts: list[tuple[int, str]] = []
    total_size = 0
    try:
        with open(local_path, "rb") as fh:
            part_num = 1
            while True:
                buf = fh.read(part_size)
                if not buf:
                    break
                total_size += len(buf)
                part_hash = hashlib.sha256(buf).hexdigest()
                part_url, part_headers = _signed_headers(
                    "PUT",
                    c,
                    key,
                    query_params={"partNumber": str(part_num), "uploadId": upload_id},
                    extra_headers={"content-length": str(len(buf))},
                    payload_hash=part_hash,
                )
                try:
                    presp = requests.put(part_url, headers=part_headers, data=buf, timeout=_TRANSFER_TIMEOUT)
                except requests.RequestException as e:
                    raise R2RequestError(f"R2 UploadPart {part_num} failed: {e}") from e
                if presp.status_code != 200:
                    raise R2RequestError(f"R2 UploadPart {part_num} returned {presp.status_code}")
                etag = (presp.headers.get("ETag") or "").strip('"')
                if not etag:
                    raise R2RequestError(f"R2 UploadPart {part_num} missing ETag")
                parts.append((part_num, etag))
                part_num += 1

        comp_root = ET.Element("CompleteMultipartUpload")
        for pnum, etag in parts:
            pe = ET.SubElement(comp_root, "Part")
            ET.SubElement(pe, "PartNumber").text = str(pnum)
            ET.SubElement(pe, "ETag").text = f'"{etag}"'
        comp_body = ET.tostring(comp_root, encoding="utf-8")
        comp_hash = hashlib.sha256(comp_body).hexdigest()
        comp_url, comp_headers = _signed_headers(
            "POST",
            c,
            key,
            query_params={"uploadId": upload_id},
            extra_headers={
                "content-type": "application/xml",
                "content-length": str(len(comp_body)),
            },
            payload_hash=comp_hash,
        )
        try:
            cresp = requests.post(comp_url, headers=comp_headers, data=comp_body, timeout=_TRANSFER_TIMEOUT)
        except requests.RequestException as e:
            raise R2RequestError(f"R2 CompleteMultipartUpload failed: {e}") from e
        if cresp.status_code != 200:
            raise R2RequestError(f"R2 CompleteMultipartUpload returned {cresp.status_code}")
        # S3/R2 can return HTTP 200 with an <Error> XML body if assembly fails.
        cxml = _parse_s3_xml(cresp.content) if cresp.content else None
        if cxml is not None and cxml.tag.rsplit("}", 1)[-1] == "Error":
            code = _xml_text(cxml, "Code") or "unknown"
            raise R2RequestError(f"R2 CompleteMultipartUpload error: {code}")
        final_etag = (cresp.headers.get("ETag") or "").strip('"')
        if not final_etag and cxml is not None:
            final_etag = (_xml_text(cxml, "ETag") or "").strip('"')
        if not final_etag:
            raise R2RequestError("R2 CompleteMultipartUpload response missing ETag")
        return {"etag": final_etag, "size": total_size}
    except BaseException:
        try:
            abort_url, abort_headers = _signed_headers(
                "DELETE",
                c,
                key,
                query_params={"uploadId": upload_id},
                payload_hash=EMPTY_SHA256,
            )
            aresp = requests.delete(abort_url, headers=abort_headers, timeout=_TIMEOUT)
            if aresp.status_code not in (200, 204, 404):
                logger.warning(
                    "r2_storage: AbortMultipartUpload returned %s for %s (uploadId=%s)",
                    aresp.status_code, key, upload_id,
                )
        except Exception as ae:  # noqa: BLE001 — best-effort abort on failure/interrupt
            logger.warning("r2_storage: failed to abort multipart upload %s for %s: %s", upload_id, key, ae)
        raise


def upload_file(
    key: str,
    local_path: Path | str,
    *,
    content_type: str = "application/octet-stream",
    cfg: Optional[R2Config] = None,
    multipart_threshold: int = MULTIPART_THRESHOLD_BYTES,
    part_size: int = MULTIPART_PART_BYTES,
) -> dict:
    """Upload a local file to R2, using streaming PUT or multipart upload for large files."""
    c = _require_config(cfg)
    p = Path(local_path)
    size = p.stat().st_size
    if size > multipart_threshold:
        return _upload_file_multipart(c, key, p, content_type=content_type, part_size=part_size)
    url, headers = _signed_headers(
        "PUT",
        c,
        key,
        extra_headers={
            "content-type": content_type,
            "content-length": str(size),
        },
        payload_hash=UNSIGNED_PAYLOAD,
    )
    try:
        with open(p, "rb") as fh:
            resp = requests.put(url, headers=headers, data=fh, timeout=_TRANSFER_TIMEOUT)
    except requests.RequestException as e:
        raise R2RequestError(f"R2 file PUT failed: {e}") from e
    if resp.status_code not in (200, 201):
        raise R2RequestError(f"R2 file PUT returned {resp.status_code}")
    return {
        "etag": (resp.headers.get("ETag") or "").strip('"'),
        "size": size,
    }


def download_file(
    key: str,
    dest_path: Path | str,
    *,
    cfg: Optional[R2Config] = None,
    mode: Optional[int] = None,
) -> bool:
    """Atomically stream an R2 object to `dest_path`. Returns False if 404."""
    c = _require_config(cfg)
    stream = iter_object(key, cfg=c)
    if stream is None:
        return False
    chunks, _size, _ctype = stream
    dest = Path(dest_path)
    tmp: Optional[Path] = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.parent / f".{dest.name}.{os.getpid()}.{uuid.uuid4().hex}.part"
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(tmp, flags, mode if mode is not None else 0o644)
        with os.fdopen(fd, "wb") as fh:
            for chunk in chunks:
                fh.write(chunk)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, dest)
        tmp = None
        return True
    finally:
        chunks.close()
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def delete_objects_with_failures(keys: list[str], *, cfg: Optional[R2Config] = None) -> tuple[int, list[str]]:
    """Delete a list of R2 keys, returning (removed_count, failed_keys).

    When R2 is unconfigured and `keys` is non-empty, every key is reported as
    failed so account erasure never silently marks R2 cleanup done.
    """
    clean_keys: list[str] = []
    for k in keys:
        if k and k not in clean_keys:
            clean_keys.append(k)
    if not clean_keys:
        return 0, []
    resolved = cfg or load_config()
    if resolved is None:
        return 0, clean_keys
    removed = 0
    failed: list[str] = []
    for key in clean_keys:
        try:
            delete_object(key, cfg=resolved)
            removed += 1
        except Exception as e:  # noqa: BLE001
            logger.warning("r2_storage: failed to delete object %s: %s", key, e)
            failed.append(key)
    return removed, failed


def delete_objects_best_effort(keys: list[str], *, cfg: Optional[R2Config] = None) -> int:
    """Best-effort deletion of a list of R2 keys (used on workout delete / failed upload cleanup)."""
    removed, _failed = delete_objects_with_failures(keys, cfg=cfg)
    return removed


_MAX_ISO_BOX_BYTES = 250 * 1024 * 1024  # 250 MB (< 0x10000000, rules out printable ASCII tags)


def validate_video_header(header: Optional[bytes], content_type: str) -> bool:
    """Verify leading container magic bytes match an allowlisted video MIME type.

    Prevents disguised HTML/SVG/JS/ZIP files (including ISO BMFF polyglots like
    `<!--ftyp` or `<svgftyp`) from being stored or served as video.
    """
    if not header or len(header) < 8:
        return False
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in ("video/mp4", "video/quicktime"):
        # ISO Base Media File Format (MP4 / MOV / M4V): 4-byte big-endian box size
        # followed by box type. Tightening box_size rejects ASCII/HTML prefixes.
        box_size = int.from_bytes(header[:4], "big")
        box = header[4:8]
        if box == b"ftyp":
            return 16 <= box_size <= 4096
        if box in (b"moov", b"mdat", b"wide", b"free"):
            return box_size in (0, 1) or (8 <= box_size <= _MAX_ISO_BOX_BYTES)
        return False
    if ct == "video/webm":
        # EBML / Matroska / WebM signature
        return header[:4] == b"\x1a\x45\xdf\xa3"
    return False


def validate_jpeg_header(header: Optional[bytes]) -> bool:
    """Verify leading magic bytes of a JPEG poster thumbnail."""
    return bool(header and len(header) >= 3 and header[:3] == b"\xff\xd8\xff")
