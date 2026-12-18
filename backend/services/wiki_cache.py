"""Bounded per-user in-process cache and ETag helpers for Wiki reads (HUD-534).

Caches the built concept map + pre-indexed O(degree) context lookup per
`int(user_id)` so every wiki page view's `/concept-context/{title}` and
`/concept-map` avoid re-scanning every page and block on warm hits.

Tenancy & safety invariants:
- Strictly keyed by `int(user_id)` — zero cross-user sharing.
- Bounded at `CONCEPT_CACHE_MAX_ENTRIES` (128) with a 5-minute TTL.
- Invalidated on every wiki write path (`wiki.py`, `wiki_collections.py`,
  `supplements.py`, `places.py`, MCP writes) and on account deletion
  (`account_data.py`).
- Documented in `SECURITY.md`.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any, Callable, Optional

from . import wiki_concepts as wc

CONCEPT_CACHE_TTL_SECONDS = 300.0
CONCEPT_CACHE_MAX_ENTRIES = 128

_LOCK = threading.Lock()
# user_id -> (expires_at_mono, concept_map, resolver, context_index, etag)
_CONCEPT_CACHE: dict[int, tuple[float, dict, Callable[[str], str], dict, str]] = {}


def _uid_key(user_id: Any) -> Optional[int]:
    if user_id is None or isinstance(user_id, bool):
        return None
    try:
        return int(user_id)
    except (TypeError, ValueError):
        return None


def make_weak_etag(payload: Any) -> str:
    """Compute a deterministic weak ETag for a JSON-serializable payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    return f'W/"{digest}"'


def etag_matches(if_none_match: Optional[str], etag: str) -> bool:
    """RFC 9110 weak comparison for `If-None-Match` against `etag`."""
    if not if_none_match or not etag:
        return False
    norm = etag.strip()
    norm_val = norm[2:] if norm.startswith("W/") else norm
    for part in if_none_match.split(","):
        tok = part.strip()
        if tok == "*":
            return True
        tok_val = tok[2:] if tok.startswith("W/") else tok
        if tok_val == norm_val:
            return True
    return False


def get_cached_concept_map(
    user_id: Any,
) -> Optional[tuple[dict, Callable[[str], str], dict, str]]:
    """Return `(concept_map, resolver, context_index, etag)` on warm hit, else None."""
    uid = _uid_key(user_id)
    if uid is None:
        return None
    now = time.monotonic()
    with _LOCK:
        hit = _CONCEPT_CACHE.get(uid)
        if hit is not None and hit[0] > now:
            return hit[1], hit[2], hit[3], hit[4]
        if hit is not None:
            _CONCEPT_CACHE.pop(uid, None)
    return None


def store_cached_concept_map(
    user_id: Any,
    concept_map: dict,
    resolver: Callable[[str], str],
) -> tuple[dict, Callable[[str], str], dict, str]:
    """Store `(concept_map, resolver, pre-built context_index, etag)` for `user_id`."""
    ctx_index = wc.build_context_index(concept_map)
    etag = make_weak_etag(concept_map)
    uid = _uid_key(user_id)
    if uid is None:
        return concept_map, resolver, ctx_index, etag
    now = time.monotonic()
    with _LOCK:
        if len(_CONCEPT_CACHE) >= CONCEPT_CACHE_MAX_ENTRIES and uid not in _CONCEPT_CACHE:
            expired = [k for k, v in _CONCEPT_CACHE.items() if v[0] <= now]
            for k in expired:
                _CONCEPT_CACHE.pop(k, None)
            if len(_CONCEPT_CACHE) >= CONCEPT_CACHE_MAX_ENTRIES:
                oldest = sorted(_CONCEPT_CACHE.items(), key=lambda kv: kv[1][0])[
                    : max(1, len(_CONCEPT_CACHE) // 2)
                ]
                for k, _ in oldest:
                    _CONCEPT_CACHE.pop(k, None)
        _CONCEPT_CACHE[uid] = (now + CONCEPT_CACHE_TTL_SECONDS, concept_map, resolver, ctx_index, etag)
    return concept_map, resolver, ctx_index, etag


def invalidate_user_wiki_cache(user_id: Optional[Any] = None) -> None:
    """Evict cached wiki state for `user_id`, or all entries when `user_id` is None."""
    with _LOCK:
        if user_id is None:
            _CONCEPT_CACHE.clear()
            return
        uid = _uid_key(user_id)
        if uid is not None:
            _CONCEPT_CACHE.pop(uid, None)
