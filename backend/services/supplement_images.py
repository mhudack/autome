"""Fetch, validate, and locally cache supplement product images.

External e-commerce `og:image` URLs rot quickly — Next.js sites include build
hashes in `/opengraph-image-<hash>` routes that 404 on the next deploy, and
CDNs rotate versioned filenames to 403. Caching verified image bytes locally
under the user's upload directory (`<UPLOAD_DIR>/<user_hash>/supplement_images`)
and serving them through an authenticated, owner-checked route eliminates hotlink
rot while keeping each person's files isolated on disk and automatically cleaned
up on account deletion.
"""

from __future__ import annotations

import hashlib
import html as html_module
import ipaddress
import json
import logging
import os
import re
import subprocess
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from . import safe_fetch
from .secret_scrub import scrub_text

logger = logging.getLogger(__name__)

MAX_HTML_BYTES = 8 * 1024 * 1024   # 8 MiB product page ceiling
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MiB product image ceiling
FETCH_TIMEOUT_S = 15

# Strict filename pattern for cached images served by GET /api/supplements/{id}/image/{filename}
FILENAME_RE = re.compile(r"^[0-9a-f]{16,64}\.(png|jpg|webp|gif)$")
_INTERIM_1XX_RE = re.compile(rb"^HTTP/\S+\s+1\d\d(?:\s|\r|$)")

MIME_FOR_EXT = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}

_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def upload_root() -> Path:
    """Match account_data.upload_root() and food.py's UPLOAD_DIR convention."""
    env = os.getenv("UPLOAD_DIR")
    if env:
        return Path(env)
    data = Path("/data")
    if data.exists() and os.access(data, os.W_OK):
        return Path("/data/uploads")
    return Path("./data/uploads")


def user_hash(user_email: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, user_email))[:8]


def supplement_images_dir(user_email: str, *, create: bool = True) -> Path:
    d = (upload_root() / user_hash(user_email) / "supplement_images").resolve()
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def sniff_image_bytes(data: bytes) -> Optional[Tuple[str, str]]:
    """Inspect magic bytes and return (ext, mime) for PNG/JPEG/GIF/WebP, or None.

    Never trusts HTTP Content-Type and never accepts SVG (XSS risk).
    """
    if not data or len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("png", "image/png")
    if data.startswith(b"\xff\xd8\xff"):
        return ("jpg", "image/jpeg")
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ("gif", "image/gif")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ("webp", "image/webp")
    return None


def _normalize_image_url(raw: str, page_url: str) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    u = html_module.unescape(raw).strip()
    if not u or u.startswith("data:"):
        return None
    if u.startswith("//"):
        u = "https:" + u
    else:
        u = urljoin(page_url, u)
    try:
        parsed = urlparse(u)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None
    return u


def _collect_jsonld_images(node, out: List[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _collect_jsonld_images(item, out)
        return
    if not isinstance(node, dict):
        return
    if "@graph" in node:
        _collect_jsonld_images(node["@graph"], out)

    types = node.get("@type")
    if isinstance(types, str):
        types = [types]
    lower_types = [t.lower() for t in (types or []) if isinstance(t, str)]
    is_product = any(
        t in lower_types
        for t in ("product", "individualproduct", "productgroup", "dietarysupplement")
    )

    if is_product and "image" in node:
        _extract_image_field(node["image"], out)

    for k, v in node.items():
        if k == "@graph":
            continue
        if isinstance(v, (dict, list)):
            _collect_jsonld_images(v, out)


def _extract_image_field(val, out: List[str]) -> None:
    if isinstance(val, str):
        out.append(val)
    elif isinstance(val, dict):
        for k in ("url", "contentUrl"):
            if isinstance(val.get(k), str):
                out.append(val[k])
                break
    elif isinstance(val, list):
        for item in val:
            _extract_image_field(item, out)


class _ProductMetaParser(HTMLParser):
    """Linear-time HTML parser for JSON-LD scripts, meta tags, and image_src links."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.jsonld_blocks: List[str] = []
        self.og_secure: List[str] = []
        self.og_image: List[str] = []
        self.twitter_image: List[str] = []
        self.image_src: List[str] = []
        self._in_jsonld = False
        self._jsonld_chunks: List[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs if k}
        if t == "script":
            stype = attr_map.get("type", "").split(";", 1)[0].strip().lower()
            if stype == "application/ld+json":
                self._in_jsonld = True
                self._jsonld_chunks = []
        elif t == "meta":
            content = attr_map.get("content", "").strip()
            if not content:
                return
            prop = attr_map.get("property", "").strip().lower()
            name = attr_map.get("name", "").strip().lower()
            key = prop or name
            if key == "og:image:secure_url":
                self.og_secure.append(content)
            elif key == "og:image":
                self.og_image.append(content)
            elif key in ("twitter:image", "twitter:image:src"):
                self.twitter_image.append(content)
        elif t == "link":
            rels = {r.strip().lower() for r in attr_map.get("rel", "").split()}
            if "image_src" in rels:
                href = attr_map.get("href", "").strip()
                if href:
                    self.image_src.append(href)

    def handle_data(self, data: str) -> None:
        if self._in_jsonld:
            self._jsonld_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._in_jsonld and tag.lower() == "script":
            blob = "".join(self._jsonld_chunks).strip()
            if blob:
                self.jsonld_blocks.append(blob)
            self._in_jsonld = False
            self._jsonld_chunks = []


def extract_candidate_image_urls(html: str, page_url: str) -> List[str]:
    """Return ordered, deduplicated product image candidates from HTML.

    Priority:
      1. JSON-LD Product.image (clean product photos on Thorne, Healf/Shopify, etc.)
      2. og:image:secure_url / og:image
      3. twitter:image / twitter:image:src
      4. <link rel="image_src">
    """
    parser = _ProductMetaParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        pass

    raw_candidates: List[str] = []

    # 1. JSON-LD Product nodes
    for blob in parser.jsonld_blocks:
        try:
            data = json.loads(blob)
        except json.JSONDecodeError:
            continue
        _collect_jsonld_images(data, raw_candidates)

    # 2. Open Graph
    raw_candidates.extend(parser.og_secure)
    raw_candidates.extend(parser.og_image)

    # 3. Twitter Cards
    raw_candidates.extend(parser.twitter_image)

    # 4. <link rel="image_src">
    raw_candidates.extend(parser.image_src)

    seen = set()
    out: List[str] = []
    for raw in raw_candidates:
        norm = _normalize_image_url(raw, page_url)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def safe_curl_get(url: str, *, max_bytes: int, accept: str) -> Tuple[Optional[bytes], str, int]:
    """Fetch a public URL using curl with hop-by-hop SSRF checks and --resolve.

    Returns (body_bytes, final_url, http_status). Returns (None, url, 0) on
    SSRF refusal, timeout, or transport failure.
    """
    try:
        target = safe_fetch.check(url)
    except safe_fetch.UnsafeURL:
        return None, url, 0

    for _hop in range(safe_fetch.MAX_REDIRECTS + 1):
        cmd = [
            "curl",
            "-sS",
            "-g",
            "--proto", "=http,https",
            "--proto-redir", "=http,https",
            "--noproxy", "*",
            "--max-redirs", "0",
            "--compressed",
            "--connect-timeout", "10",
            "--max-time", str(FETCH_TIMEOUT_S),
            "--max-filesize", str(max_bytes),
        ]
        # Pin DNS resolution to the verified public IP for hostnames (no DNS lookup for IP literals).
        if not _is_ip_literal(target.host):
            cmd.extend(["--resolve", target.resolve_arg])
        cmd.extend([
            "-A", _USER_AGENT,
            "-H", f"Accept: {accept}",
            "-H", "Accept-Language: en-US,en;q=0.9",
            "-D", "-",
            "--",
            target.url,
        ])
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=FETCH_TIMEOUT_S + 5,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None, target.url, 0

        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", "replace").strip()
            logger.info("supplement image fetch failed for %s: %s", target.host, scrub_text(err))
            return None, target.url, 0

        raw_out = proc.stdout or b""
        # Strip any leading 1xx interim header blocks (e.g. HTTP/1.1 100 Continue, HTTP/2 103 Early Hints).
        head_bytes, sep, body = raw_out.partition(b"\r\n\r\n")
        if not sep:
            return None, target.url, 0
        while _INTERIM_1XX_RE.match(head_bytes):
            head_bytes, sep, body = body.partition(b"\r\n\r\n")
            if not sep:
                return None, target.url, 0

        lines = head_bytes.decode("latin-1", "replace").split("\r\n")
        status_line = lines[0] if lines else ""
        status_match = re.search(r"\s(\d{3})(?:\s|$)", status_line)
        status_code = int(status_match.group(1)) if status_match else 0

        location = None
        for line in lines[1:]:
            if line.lower().startswith("location:"):
                location = line.split(":", 1)[1].strip()
                break

        if location and 300 <= status_code < 400:
            try:
                target = safe_fetch.check_redirect(location, target.url)
            except safe_fetch.UnsafeURL:
                return None, target.url, 0
            continue

        if len(body) > max_bytes:
            return None, target.url, status_code
        return body, target.url, status_code

    return None, target.url, 0


def save_image_bytes(user_email: str, supplement_id: int, data: bytes) -> Tuple[str, str]:
    """Validate and store image bytes (R2 when configured, else locally); return (api_url, filename)."""
    if not data:
        raise ValueError("Image is empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"Image too large (max {MAX_IMAGE_BYTES // (1024 * 1024)} MB)")
    sniffed = sniff_image_bytes(data)
    if not sniffed:
        raise ValueError("Unsupported image format (expected PNG, JPEG, GIF, or WebP)")
    ext, mime = sniffed
    digest = hashlib.sha256(data).hexdigest()[:32]
    filename = f"{digest}.{ext}"
    from . import blob_store, r2_storage
    if r2_storage.is_uploads_configured():
        target = supplement_images_dir(user_email, create=False) / filename
        key = blob_store.upload_key_for_path(target, root=upload_root())
        if key is None:
            raise ValueError("Refusing to store supplement image outside upload root")
        cfg = r2_storage.load_uploads_config()
        if cfg is not None and r2_storage.head_object(key, cfg=cfg) is None:
            r2_storage.put_object(key, data, content_type=mime, cfg=cfg)
        return f"/api/supplements/{supplement_id}/image/{filename}", filename
    out_dir = supplement_images_dir(user_email, create=True)
    target = out_dir / filename
    if not target.exists():
        tmp = out_dir / f".{filename}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        try:
            tmp.write_bytes(data)
            tmp.replace(target)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    return f"/api/supplements/{supplement_id}/image/{filename}", filename


def http_response_for_cached_file(
    user_email: str,
    filename: str,
    *,
    headers: Optional[dict[str, str]] = None,
):
    """Serve a validated cached supplement image (R2 first, local fallback), or None."""
    m = FILENAME_RE.match(filename or "")
    if not m:
        return None
    ext = m.group(1)
    media_type = MIME_FOR_EXT[ext]
    base_dir = supplement_images_dir(user_email, create=False)
    target = base_dir / filename
    from . import blob_store
    return blob_store.upload_http_response(
        target,
        media_type=media_type,
        headers=headers,
        root=upload_root(),
    )


def resolve_cached_file(user_email: str, filename: str) -> Optional[Tuple[Path, str]]:
    """Resolve a validated cached image filename inside the user's directory."""
    m = FILENAME_RE.match(filename or "")
    if not m:
        return None
    ext = m.group(1)
    base_dir = supplement_images_dir(user_email, create=False)
    raw = base_dir / filename
    if raw.is_symlink():
        return None
    path = raw.resolve()
    if path.parent != base_dir or not path.is_file():
        return None
    return path, MIME_FOR_EXT[ext]


def fetch_page_image_url(url: str) -> Optional[str]:
    """Extract the top candidate product image URL from a product page."""
    if not url:
        return None
    body, final_url, status = safe_curl_get(
        url,
        max_bytes=MAX_HTML_BYTES,
        accept="text/html,application/xhtml+xml,application/xml;q=0.9,image/*;q=0.8,*/*;q=0.5",
    )
    if not body or not (200 <= status < 300):
        return None
    if sniff_image_bytes(body):
        return final_url
    html = body.decode("utf-8", errors="replace")
    candidates = extract_candidate_image_urls(html, final_url)
    return candidates[0] if candidates else None


def download_and_cache_image(user_email: str, supplement_id: int, image_url: str) -> Optional[str]:
    """Download a direct image URL (SSRF-safe), validate magic bytes, and cache locally."""
    body, _final_url, status = safe_curl_get(
        image_url,
        max_bytes=MAX_IMAGE_BYTES,
        accept="image/webp,image/png,image/jpeg,image/gif,*/*;q=0.5",
    )
    if not body or not (200 <= status < 300):
        return None
    try:
        api_url, _filename = save_image_bytes(user_email, supplement_id, body)
        return api_url
    except ValueError:
        return None


def fetch_and_cache_from_url(user_email: str, supplement_id: int, url: str) -> Optional[str]:
    """Fetch a product page (or direct image URL), validate, and cache locally.

    Tries each extracted candidate image URL in priority order until one
    downloads as a verified image.
    """
    if not url:
        return None
    body, final_url, status = safe_curl_get(
        url,
        max_bytes=MAX_HTML_BYTES,
        accept="text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/png,image/jpeg,*/*;q=0.5",
    )
    if not body or not (200 <= status < 300):
        return None

    # Direct image URL pasted directly
    if sniff_image_bytes(body) and len(body) <= MAX_IMAGE_BYTES:
        try:
            api_url, _filename = save_image_bytes(user_email, supplement_id, body)
            return api_url
        except ValueError:
            return None

    html = body.decode("utf-8", errors="replace")
    candidates = extract_candidate_image_urls(html, final_url)
    for cand in candidates[:5]:
        cached = download_and_cache_image(user_email, supplement_id, cand)
        if cached:
            return cached
    return None
