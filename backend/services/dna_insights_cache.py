"""Bounded, APOE-gated, per-user in-process caches for DNA Insights reads (HUD-546).

Caches three read-heavy artifacts:
  1. `_RESPONSE_CACHE`: pre-serialized UTF-8 JSON bytes + weak ETag for
     `GET /api/dna/insights`, strictly keyed by `(uid_key, bool(apoe_hidden))`
     (plus SQLite connection id in unit tests). Never populated while a run is
     `generating`/`pending` or `email_pending` is True. Also carries `run_stamp`
     `(status, completed_at, updated_at)` checked against the live
     `dna_insights_runs` row so out-of-band/multi-worker runs self-invalidate.
  2. `_GWAS_TAIL_CACHE`: the genome-wide-significant GWAS tail aggregate
     `{"associations": n, "traits": traits, "excluded_traits": k}`, strictly
     keyed by `(uid_key, bool(apoe_hidden), cited_traits_sha256)`. Because the
     GWAS tail depends only on genome + insights + APOE disclosure (never on
     labs), a blood-test upload invalidates `_RESPONSE_CACHE` while preserving
     the warm GWAS tail aggregate.
  3. `_GLOSSARY_CACHE`: non-user-specific static reference `glossary` rows
     (zero tenant/PII data), bounded TTL with weak ETag support.

Tenancy & APOE invariants:
  - Every user-scoped entry is keyed by `(uid_key, bool(apoe_hidden), ...)`.
  - Callers MUST read live `DISC.apoe_hidden(conn, user_id)` BEFORE querying
    this cache so an out-of-band APOE preference toggle can never serve the
    wrong disclosure bucket.
  - Bounded LRU (`OrderedDict`) under a single `threading.Lock`:
    `_RESPONSE_CACHE` <= 256 entries (120s TTL),
    `_GWAS_TAIL_CACHE` <= 256 entries (300s TTL).
  - Invalidated on every mutation path: DNA insight generation/cancel/heal/save
    (`services/dna_insights.py`), genome load (`services/genome_store.py`),
    blood test upload/edit/delete (`routers/upload.py`, `routers/blood_tests.py`,
    `routers/biomarkers.py`), APOE & lab-unit preference updates
    (`routers/preferences.py`), and account deletion (`services/account_data.py`).
  - Documented in `SECURITY.md`.
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import threading
import time
from typing import Any, NamedTuple, Optional

from fastapi import Request
from fastapi.responses import Response

from ..utils.http_cache import (
    PRIVATE_REVALIDATE_CACHE_CONTROL,
    if_none_match_hits,
    make_weak_etag,
)

RESPONSE_CACHE_TTL_SECONDS = 120.0
RESPONSE_CACHE_MAX_ENTRIES = 256

GWAS_TAIL_CACHE_TTL_SECONDS = 300.0
GWAS_TAIL_CACHE_MAX_ENTRIES = 256

GLOSSARY_CACHE_TTL_SECONDS = 600.0


class CachedInsightsResponse(NamedTuple):
    expires_at: float
    run_stamp: tuple[Optional[str], Optional[str], Optional[str]]
    etag: str
    body_bytes: bytes


class _CachedGwasTail(NamedTuple):
    expires_at: float
    value: dict[str, int]


class _CachedGlossary(NamedTuple):
    expires_at: float
    etag: str
    body_bytes: bytes


_LOCK = threading.Lock()
# (db_scope, uid_key, apoe_hidden) -> CachedInsightsResponse
_RESPONSE_CACHE: "OrderedDict[tuple[int, int | str, bool], CachedInsightsResponse]" = OrderedDict()
# (db_scope, uid_key, apoe_hidden, cited_hash) -> _CachedGwasTail
_GWAS_TAIL_CACHE: "OrderedDict[tuple[int, int | str, bool, str], _CachedGwasTail]" = OrderedDict()
# db_scope -> _CachedGlossary
_GLOSSARY_CACHE: "OrderedDict[int, _CachedGlossary]" = OrderedDict()


def _uid_key(user_id: Any) -> Optional[int | str]:
    """Normalize numeric user IDs to `int` so `'701'` and `701` share one key."""
    if user_id is None or isinstance(user_id, bool):
        return None
    try:
        return int(user_id)
    except (TypeError, ValueError):
        s = str(user_id).strip()
        return s or None


def _db_scope(conn: Any) -> int:
    """Return `0` for Postgres (shared across pooled connections) and the raw
    connection object id for SQLite so isolated in-memory unit-test databases
    never leak entries across separate tests."""
    if conn is None:
        return 0
    mod = type(conn).__module__
    raw = getattr(conn, "_conn", conn)
    raw_mod = type(raw).__module__
    if "sqlite3" in mod or "sqlite3" in raw_mod:
        return id(raw)
    return 0


def _cited_hash(cited_traits: set[str] | list[str]) -> str:
    if not cited_traits:
        return ""
    raw = "\x00".join(sorted(cited_traits)).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:20]


def get_cached_insights(
    conn: Any,
    user_id: Any,
    *,
    apoe_hidden: bool,
    run_stamp: tuple[Optional[str], Optional[str], Optional[str]],
) -> Optional[CachedInsightsResponse]:
    """Return cached `(etag, body_bytes)` on warm hit matching live `apoe_hidden`
    and `run_stamp`, else `None`."""
    uid = _uid_key(user_id)
    if uid is None:
        return None
    key = (_db_scope(conn), uid, bool(apoe_hidden))
    now = time.monotonic()
    with _LOCK:
        entry = _RESPONSE_CACHE.get(key)
        if entry is None:
            return None
        if entry.expires_at <= now or entry.run_stamp != run_stamp:
            _RESPONSE_CACHE.pop(key, None)
            return None
        _RESPONSE_CACHE.move_to_end(key)
        return entry


def store_cached_insights(
    conn: Any,
    user_id: Any,
    *,
    apoe_hidden: bool,
    run_stamp: tuple[Optional[str], Optional[str], Optional[str]],
    payload: dict[str, Any],
) -> tuple[str, bytes]:
    """Serialize `payload`, compute scoped weak ETag, store under
    `(uid_key, apoe_hidden)`, and return `(etag, body_bytes)`."""
    body_bytes = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
    etag = make_weak_etag(body_bytes, scope=("dna_insights", user_id, bool(apoe_hidden)))
    uid = _uid_key(user_id)
    if uid is None:
        return etag, body_bytes
    key = (_db_scope(conn), uid, bool(apoe_hidden))
    expires_at = time.monotonic() + RESPONSE_CACHE_TTL_SECONDS
    with _LOCK:
        _RESPONSE_CACHE[key] = CachedInsightsResponse(
            expires_at=expires_at,
            run_stamp=run_stamp,
            etag=etag,
            body_bytes=body_bytes,
        )
        _RESPONSE_CACHE.move_to_end(key)
        while len(_RESPONSE_CACHE) > RESPONSE_CACHE_MAX_ENTRIES:
            _RESPONSE_CACHE.popitem(last=False)
    return etag, body_bytes


def render_cached_etag_response(
    request: Optional[Request],
    *,
    etag: str,
    body_bytes: bytes,
) -> Any:
    """Serve `304 Not Modified` or pre-serialized JSON `200 OK` with
    `Cache-Control: private, no-cache`, or a fresh dict when `request is None`."""
    if request is None:
        return json.loads(body_bytes)
    headers = {
        "Cache-Control": PRIVATE_REVALIDATE_CACHE_CONTROL,
        "ETag": etag,
        "Vary": "Cookie, Authorization",
    }
    if if_none_match_hits(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body_bytes, media_type="application/json", headers=headers)


def get_cached_gwas_tail(
    conn: Any,
    user_id: Any,
    *,
    apoe_hidden: bool,
    cited_traits: set[str],
) -> Optional[dict[str, int]]:
    uid = _uid_key(user_id)
    if uid is None:
        return None
    key = (_db_scope(conn), uid, bool(apoe_hidden), _cited_hash(cited_traits))
    now = time.monotonic()
    with _LOCK:
        entry = _GWAS_TAIL_CACHE.get(key)
        if entry is None:
            return None
        if entry.expires_at <= now:
            _GWAS_TAIL_CACHE.pop(key, None)
            return None
        _GWAS_TAIL_CACHE.move_to_end(key)
        return dict(entry.value)


def store_cached_gwas_tail(
    conn: Any,
    user_id: Any,
    *,
    apoe_hidden: bool,
    cited_traits: set[str],
    value: dict[str, int],
) -> None:
    uid = _uid_key(user_id)
    if uid is None:
        return
    key = (_db_scope(conn), uid, bool(apoe_hidden), _cited_hash(cited_traits))
    expires_at = time.monotonic() + GWAS_TAIL_CACHE_TTL_SECONDS
    with _LOCK:
        _GWAS_TAIL_CACHE[key] = _CachedGwasTail(expires_at=expires_at, value=dict(value))
        _GWAS_TAIL_CACHE.move_to_end(key)
        while len(_GWAS_TAIL_CACHE) > GWAS_TAIL_CACHE_MAX_ENTRIES:
            _GWAS_TAIL_CACHE.popitem(last=False)


def get_cached_glossary(conn: Any) -> Optional[_CachedGlossary]:
    scope = _db_scope(conn)
    now = time.monotonic()
    with _LOCK:
        entry = _GLOSSARY_CACHE.get(scope)
        if entry is None:
            return None
        if entry.expires_at <= now:
            _GLOSSARY_CACHE.pop(scope, None)
            return None
        _GLOSSARY_CACHE.move_to_end(scope)
        return entry


def store_cached_glossary(conn: Any, payload: dict[str, Any]) -> tuple[str, bytes]:
    scope = _db_scope(conn)
    body_bytes = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
    etag = make_weak_etag(body_bytes, scope=("dna_glossary",))
    expires_at = time.monotonic() + GLOSSARY_CACHE_TTL_SECONDS
    with _LOCK:
        _GLOSSARY_CACHE[scope] = _CachedGlossary(expires_at=expires_at, etag=etag, body_bytes=body_bytes)
        _GLOSSARY_CACHE.move_to_end(scope)
        while len(_GLOSSARY_CACHE) > 32:
            _GLOSSARY_CACHE.popitem(last=False)
    return etag, body_bytes


def invalidate_dna_insights_cache(
    user_id: Optional[Any] = None,
    *,
    include_gwas_tail: bool = True,
) -> None:
    """Evict cached DNA insights entries for `user_id` (both APOE states) or
    for all users when `user_id is None`.

    Pass `include_gwas_tail=False` for lab-only / unit-preference mutations
    because `gwas_tail` depends only on genome, insights, and APOE disclosure.
    """
    with _LOCK:
        if user_id is None:
            _RESPONSE_CACHE.clear()
            if include_gwas_tail:
                _GWAS_TAIL_CACHE.clear()
            return
        uid = _uid_key(user_id)
        if uid is None:
            return
        for k in [k for k in _RESPONSE_CACHE if k[1] == uid]:
            _RESPONSE_CACHE.pop(k, None)
        if include_gwas_tail:
            for k in [k for k in _GWAS_TAIL_CACHE if k[1] == uid]:
                _GWAS_TAIL_CACHE.pop(k, None)


def clear_all_caches() -> None:
    """Clear all DNA insights caches (for test fixtures)."""
    with _LOCK:
        _RESPONSE_CACHE.clear()
        _GWAS_TAIL_CACHE.clear()
        _GLOSSARY_CACHE.clear()
