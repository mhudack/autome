"""What the server spends on each person, recorded as it happens (HUD-38).

`record()` writes one `usage_events` row (m185): an AI run, a genome job's
machine time, a third-party API call. Three rules hold everywhere:

* **It never raises and never touches the caller's transaction.** The insert
  runs on its own pooled connection and commits there. A full pool, a missing
  table, a dead database: the event is dropped with a debug log line and the
  person's request goes on as if nothing happened. Recording is telemetry; it
  is never the reason something fails.
* **Nothing personal goes in.** A user id, a category, a number, and `meta`
  from an allowlist (META_KEYS): token counts, durations, the feature, the
  model, the provider. String values must be short lowercase identifiers
  (`claude-opus-5-5`, `dna_insights`), so an address (it has an "@"), a
  sentence, a file name or a biomarker value can't get through. Anything
  else is dropped, silently, by clean_meta.
* **Who it was for comes from the caller.** Code that knows the person
  passes `user_id`. Code deep in a helper that doesn't (the geocoder, the
  weather fetch) reads it from `acting_for()`, a context variable the entry
  point sets. With neither, the row is written with user_id NULL: a shared
  cost, which the dashboard reports as overhead rather than dropping.

USAGE_RECORDING=0 turns it off.
"""

from __future__ import annotations

import contextvars
import functools
import inspect
import json
import logging
import math
import os
import re
import resource
import time
from contextlib import contextmanager
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# category -> the unit its `units` are counted in.
CATEGORIES = {
    "ai": "call",
    "genome_compute": "second",
    "external_api": "call",
}

# The only keys `meta` may carry, and the type each must be.
META_KEYS: dict[str, type] = {
    # ai
    "feature": str,          # dna_insights, chat, food_photo, lab_extract, ...
    "path": str,             # tenant, extract, operator_session, api, cli
    "billing": str,          # server, own, unknown (whose credentials paid)
    "model": str,
    "ok": bool,
    "input_tokens": int,
    "output_tokens": int,
    "cache_read_tokens": int,
    "cache_write_tokens": int,
    "cache_write_1h_tokens": int,   # the part of cache_write_tokens on the 1-hour cache
    "turns": int,
    "wall_ms": int,
    "api_ms": int,
    "reported_cost_usd": float,  # what the CLI says the run would cost at API prices
    # genome_compute
    "job": str,              # vcf, genome, array, prs
    "cpu_s": float,          # this thread's CPU
    "child_cpu_s": float,    # reaped subprocesses' CPU, process-wide (approximate)
    # external_api
    "provider": str,         # nominatim, postcodes_io, open_meteo
    "endpoint": str,         # reverse, search, postcode, forecast, archive, air_quality
}

# The privacy policy (privacy-2026-10-11, section 2) describes exactly what
# these record. Adding a key or a word here needs a new policy version in the
# same PR (see services/usage_retention.py).
#
# The words each string key may hold. Anything else is dropped: a value
# can only ever be one of these, so nothing a caller computed (a place name,
# a filename, a sentence) can arrive through a string field.
FEATURES = frozenset({
    "dna_insights", "life_insights", "chat", "assistant", "onboarding", "actions",
    "claude_check", "food_estimate", "food_photo", "lab_extract", "progress_photo",
    "supplement_photo", "workout_estimate",
})
VOCAB: dict[str, frozenset] = {
    "feature": FEATURES,
    "path": frozenset({"tenant", "extract", "operator_session", "api", "cli"}),
    "billing": frozenset({"server", "own", "unknown"}),
    "job": frozenset({"vcf", "genome", "array", "prs"}),
    "provider": frozenset({"nominatim", "postcodes_io", "open_meteo"}),
    "endpoint": frozenset({"reverse", "search", "postcode", "forecast", "archive", "air_quality"}),
}

# `model`, the one free string: a short lowercase identifier (no spaces, no
# "@", no slashes), e.g. claude-opus-5-5.
_IDENT = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")

_acting_for: contextvars.ContextVar[Optional[tuple[Optional[int], Optional[str]]]] = \
    contextvars.ContextVar("usage_acting_for", default=None)
_in_genome_job: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "usage_in_genome_job", default=False)


def _enabled() -> bool:
    return (os.getenv("USAGE_RECORDING") or "1").strip() != "0"


def _connect():
    """A fresh pooled connection, never the caller's. Swapped in tests."""
    from ..database import get_db_context
    return get_db_context()


def _uid(user_id: Any) -> Optional[int]:
    if user_id is None or isinstance(user_id, bool):
        return None
    try:
        n = int(user_id)
    except (TypeError, ValueError):
        return None   # an address or anything else that isn't an id: not recorded as one
    return n if n > 0 else None


def clean_meta(meta: Optional[dict]) -> dict:
    """`meta` reduced to allowlisted keys with values of the right shape."""
    out: dict[str, Any] = {}
    if not isinstance(meta, dict):
        return out
    for k, v in meta.items():
        want = META_KEYS.get(k)
        if want is None or v is None:
            continue
        if want is bool:
            if isinstance(v, bool):
                out[k] = v
        elif want is int:
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)) and math.isfinite(v) and v >= 0:
                out[k] = int(v)
        elif want is float:
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)) and math.isfinite(v) and v >= 0:
                out[k] = round(float(v), 6)
        elif want is str:
            if not isinstance(v, str):
                continue
            allowed = VOCAB.get(k)
            if (v in allowed) if allowed is not None else bool(_IDENT.match(v)):
                out[k] = v
    return out


def current() -> tuple[Optional[int], Optional[str]]:
    """(user_id, feature) set by the nearest acting_for(), or (None, None)."""
    v = _acting_for.get()
    return v if v else (None, None)


@contextmanager
def acting_for(user_id: Any, feature: Optional[str] = None):
    """Attribute anything recorded inside this block to `user_id`."""
    token = _acting_for.set((_uid(user_id), feature))
    try:
        yield
    finally:
        _acting_for.reset(token)


def attributes_to(arg: str = "user_id", feature: Optional[str] = None) -> Callable:
    """Decorator form of acting_for: the person is the function's `arg`."""
    def wrap(fn: Callable) -> Callable:
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def inner(*a, **kw):
            try:
                uid = sig.bind_partial(*a, **kw).arguments.get(arg)
            except TypeError:
                uid = None
            with acting_for(uid, feature):
                return fn(*a, **kw)
        return inner
    return wrap


def record(user_id: Any, category: str, units: float = 1, *,
           meta: Optional[dict] = None) -> bool:
    """Write one usage event. Returns whether it was written; never raises."""
    try:
        if not _enabled():
            return False
        unit = CATEGORIES.get(category)
        if unit is None:
            logger.debug("usage: unknown category %r dropped", category)
            return False
        try:
            n = float(units)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(n) or n < 0:
            return False
        uid = _uid(user_id)
        attributed_uid, attributed_feature = current()
        if uid is None:
            uid = attributed_uid
        m = dict(meta) if isinstance(meta, dict) else {}
        if attributed_feature and "feature" not in m:
            m["feature"] = attributed_feature
        clean = clean_meta(m)
        with _connect() as conn:
            # Never a row for an account that no longer exists: a background
            # job finishing after a deletion would otherwise leave one behind.
            cur = conn.execute(INSERT_SQL, (uid, category, n, unit,
                                            json.dumps(clean, sort_keys=True), uid, uid))
            conn.commit()
        return _inserted(cur)
    except Exception as e:  # noqa: BLE001 — telemetry must never break a request
        logger.debug("usage: event not recorded (%s)", type(e).__name__)
        return False


INSERT_SQL = (
    "INSERT INTO usage_events (user_id, category, units, unit, meta) "
    "SELECT %s, %s, %s, %s, %s::jsonb "
    "WHERE %s::integer IS NULL OR EXISTS (SELECT 1 FROM users WHERE id = %s)"
)


def _inserted(cur) -> bool:
    n = getattr(cur, "rowcount", None)
    if n is None:
        n = getattr(getattr(cur, "_cursor", None), "rowcount", 1)
    return bool(n)


def record_external(provider: str, endpoint: str, user_id: Any = None) -> bool:
    """One third-party API call, attributed to whoever acting_for() names."""
    return record(user_id, "external_api", 1, meta={"provider": provider, "endpoint": endpoint})


def _children_cpu() -> float:
    try:
        r = resource.getrusage(resource.RUSAGE_CHILDREN)
        return r.ru_utime + r.ru_stime
    except Exception:  # noqa: BLE001
        return 0.0


def genome_job(job: str, arg: str = "user_id") -> Callable:
    """Record a genome job's wall time (and CPU, roughly) as genome_compute.

    Nested jobs (the PRS stage inside a bundle import) are counted once, by
    the outermost: the inner one sees it is already inside a timed job and
    just runs. The record is written whether the job succeeds or raises."""
    def wrap(fn: Callable) -> Callable:
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def inner(*a, **kw):
            if _in_genome_job.get():
                return fn(*a, **kw)
            try:
                uid = sig.bind_partial(*a, **kw).arguments.get(arg)
            except TypeError:
                uid = None
            token = _in_genome_job.set(True)
            t0, c0, k0 = time.monotonic(), time.thread_time(), _children_cpu()
            ok = False
            try:
                result = fn(*a, **kw)
                ok = True
                return result
            finally:
                _in_genome_job.reset(token)
                try:
                    record(uid, "genome_compute", max(0.0, time.monotonic() - t0), meta={
                        "job": job, "ok": ok,
                        "cpu_s": max(0.0, time.thread_time() - c0),
                        "child_cpu_s": max(0.0, _children_cpu() - k0),
                    })
                except Exception:  # noqa: BLE001
                    pass
        return inner
    return wrap


def ai_meta_from_result(result: Optional[dict]) -> dict:
    """Usage numbers out of a Claude Code `result` event (stream-json or
    --output-format json): token counts, durations, the CLI's cost figure.
    Reads numbers only; the event's `result` text is never looked at."""
    if not isinstance(result, dict):
        return {}
    u = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    out = {
        "input_tokens": u.get("input_tokens"),
        "output_tokens": u.get("output_tokens"),
        "cache_read_tokens": u.get("cache_read_input_tokens"),
        "cache_write_tokens": u.get("cache_creation_input_tokens"),
        "cache_write_1h_tokens": (u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens")
        if isinstance(u.get("cache_creation"), dict) else None,
        "turns": result.get("num_turns"),
        "api_ms": result.get("duration_api_ms"),
        "reported_cost_usd": result.get("total_cost_usd"),
    }
    models = result.get("modelUsage")
    if isinstance(models, dict) and len(models) == 1:
        out["model"] = str(next(iter(models)))
    return clean_meta(out)
