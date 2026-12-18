"""PostHog from the server: events the browser can't see, and feature flags.

Two jobs:

* `capture` — events that happen server-side, chiefly MCP tool calls from
  Claude (see routers/mcp.py). Queued and sent in batches from one daemon
  thread, so a request never waits on PostHog and a PostHog outage costs
  events, not requests.

* `feature_enabled` — PostHog feature flags, evaluated here rather than in the
  browser: the server is what has to refuse the API calls behind a flag, and
  a browser running an ad blocker never sees PostHog at all. Results are
  remembered for a minute. A flag PostHog doesn't define yet falls back to
  "operators only", as does a PostHog outage, so the gated pages are never
  open to everyone by accident and never closed to the operator.

Who an event is about (HUD-125): the person's `analytics_id`, a random UUID
stored on their users row (m192) and, before there is an account, on their
waitlist row and access grant (m193). Never their email, never their name,
never the sequential user id. `capture` refuses a distinct id that looks
like an address, so a caller that slips one in sends nothing.

Off unless POSTHOG_ENABLED=1 (set in fly.toml), so tests and local runs send
nothing. The project token is a public client key — it ships in the web
bundle too — so it isn't a secret.
"""

from __future__ import annotations

import atexit
import logging
import os
import queue
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

TOKEN = os.getenv("POSTHOG_PROJECT_TOKEN", "")
HOST = os.getenv("POSTHOG_HOST", "https://us.i.posthog.com")

# Flags in use. Named here so a grep finds every gate.
# Operator-only personal-OS modules: Books, Location, Wallets, Jobs, Tides.
# Server administration (the assistant session, insight regeneration, cron)
# stays on require_operator — a flag edited in PostHog must never be able to
# hand someone the server.
MIKE_ONLY = "Operator-Personal-Modules"
# Hosted "Order a genome" checkout flow (Genome Computer). Off by default;
# controlled via ORDER_GENOME_ENABLED env var or PostHog flag `order-genome`.
ORDER_GENOME = "order-genome"

# Flags that can only ever be on for an operator, whatever PostHog says
# (HUD-125 security review). PostHog narrows them; it can never widen them:
# a flag rule, a person property or a compromised PostHog project can turn
# one off for an operator but never on for anyone else. Operator-Personal-Modules is the
# only operator-only flag today; a new flag that gates personal or operator
# data belongs here too.
OPERATOR_ONLY_FLAGS = frozenset({MIKE_ONLY})

# Product rollout flags that default to False for everyone (operators included)
# when PostHog is off, unreachable, or doesn't define the flag yet.
DEFAULT_OFF_FLAGS = frozenset({ORDER_GENOME})

_ENV_OVERRIDES = {
    ORDER_GENOME: "ORDER_GENOME_ENABLED",
}


def _env_flag_override(key: str) -> Optional[bool]:
    var = _ENV_OVERRIDES.get(key)
    if not var:
        return None
    raw = os.getenv(var)
    if raw is None or not raw.strip():
        return None
    v = raw.strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    logger.warning("feature flag %s: unrecognized %s=%r; failing closed (False)", key, var, raw)
    return False


def enabled() -> bool:
    return os.getenv("POSTHOG_ENABLED") == "1" and bool(TOKEN)


# ─── Who an event is about (HUD-125) ──────────────────────────────────


def new_id() -> str:
    """A fresh analytics id: a random (v4) UUID, from the OS's CSPRNG."""
    return str(uuid.uuid4())


def is_safe_id(distinct_id) -> bool:
    """What `capture` will send as a distinct id: a non-empty string that
    can't be an address."""
    return isinstance(distinct_id, str) and bool(distinct_id.strip()) and "@" not in distinct_id


# user id -> analytics id. A person's id never changes and a user id is
# never reused (SERIAL), so an entry never goes stale.
_ids: dict[int, str] = {}


def id_for_user(user_id) -> Optional[str]:
    """The person's analytics id, or None when there isn't one to be had."""
    if not user_id:
        return None
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    hit = _ids.get(uid)
    if hit:
        return hit
    try:
        from ..database import get_db_context
        with get_db_context() as conn:
            # An agent (HUD-240) has no analytics id: nothing it does is
            # sent to PostHog, so capture_user drops its events.
            row = conn.execute("SELECT analytics_id FROM users WHERE id = %s AND kind = 'person'",
                               (uid,)).fetchone()
    except Exception:  # noqa: BLE001
        logger.debug("posthog: analytics id lookup failed", exc_info=True)
        return None
    aid = (dict(row).get("analytics_id") if row else None) or None
    if aid:
        _ids[uid] = aid
    return aid


# The id an address already has, most specific first: the account it
# belongs to (a linked identity first, as auth.resolve_person resolves it),
# then its access grant (the live one first), then its waitlist row.
_ID_OF_ADDRESS = (
    "SELECT u.analytics_id FROM user_identities i JOIN users u ON u.id = i.user_id "
    "WHERE lower(i.email) = %s ORDER BY i.user_id LIMIT 1",
    "SELECT analytics_id FROM users WHERE lower(email) = %s ORDER BY id LIMIT 1",
    "SELECT analytics_id FROM access_grants WHERE lower(email) = %s "
    "ORDER BY (revoked_at IS NULL) DESC, id DESC LIMIT 1",
    "SELECT analytics_id FROM waitlist WHERE lower(email) = %s ORDER BY id LIMIT 1",
)


def existing_id_for_email(conn, email: Optional[str]) -> Optional[str]:
    """The analytics id already stored for this address, on `conn`, or None.

    Every row written for an address (waitlist, grant, account) adopts this
    when there is one, so a person keeps one id from the waitlist onwards.
    The address is only the lookup key here; it never leaves the server."""
    addr = (email or "").strip().lower()
    if not addr:
        return None
    for sql in _ID_OF_ADDRESS:
        row = conn.execute(sql, (addr,)).fetchone()
        aid = dict(row).get("analytics_id") if row else None
        if aid:
            return aid
    return None


def id_for_new_row(conn, email: Optional[str]) -> str:
    """The analytics id a new waitlist, grant or users row for this address
    should carry: the one the address already has, else a fresh one."""
    return existing_id_for_email(conn, email) or new_id()


def id_for_email(email: Optional[str]) -> Optional[str]:
    """existing_id_for_email on its own connection. None on any failure."""
    if not email:
        return None
    try:
        from ..database import get_db_context
        with get_db_context() as conn:
            return existing_id_for_email(conn, email)
    except Exception:  # noqa: BLE001
        logger.debug("posthog: analytics id lookup failed", exc_info=True)
        return None


def capture_user(user_id, event: str, properties: Optional[dict] = None) -> None:
    """capture() for an account. The id is looked up on the sender thread,
    so a request never waits on it; an account without one sends nothing."""
    if not user_id:
        return
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return
    _enqueue(event, properties, {"_user_id": uid})


def capture_email(email: Optional[str], event: str, properties: Optional[dict] = None) -> None:
    """capture() for someone known so far only by address (the waitlist, a
    grant, a first sign-in). The sender thread swaps the address for the id
    stored for it, and drops the event when there is none; the address
    itself is never sent."""
    addr = (email or "").strip().lower()
    if not addr:
        return
    _enqueue(event, properties, {"_email": addr})


def _resolve(item: dict) -> Optional[dict]:
    """The event as it leaves: its distinct id an analytics id, the lookup
    keys gone. None when there is no id to send it under."""
    uid = item.pop("_user_id", None)
    addr = item.pop("_email", None)
    if uid is not None:
        item["distinct_id"] = id_for_user(uid)
    elif addr is not None:
        item["distinct_id"] = id_for_email(addr)
    if not is_safe_id(item.get("distinct_id")):
        return None
    item["properties"] = _without_identity(item.get("properties") or {})
    return item


# Person properties that would name someone. No caller sets them; they are
# stripped here as well, so one added later still can't reach PostHog.
_IDENTITY_KEYS = frozenset({"email", "$email", "name", "$name", "first_name", "last_name"})


def _without_identity(props: dict) -> dict:
    out = {k: v for k, v in props.items() if k.lower() not in _IDENTITY_KEYS}
    for k in ("$set", "$set_once"):
        if isinstance(out.get(k), dict):
            out[k] = {kk: vv for kk, vv in out[k].items() if kk.lower() not in _IDENTITY_KEYS}
    return out


# ─── Events ───────────────────────────────────────────────────────────

_q: "queue.Queue[dict]" = queue.Queue(maxsize=5000)
_worker: Optional[threading.Thread] = None
_worker_lock = threading.Lock()
BATCH_MAX = 100
FLUSH_EVERY_S = 3.0


def capture(distinct_id: str, event: str, properties: Optional[dict] = None) -> None:
    """Queue one event. Never raises, never blocks. `distinct_id` is an
    analytics id; anything that looks like an address is dropped."""
    if not distinct_id:
        return
    if not is_safe_id(distinct_id):
        logger.error("posthog: event %s dropped, its distinct id is not an analytics id", event)
        return
    _enqueue(event, properties, {"distinct_id": distinct_id})


def _enqueue(event: str, properties: Optional[dict], who: dict) -> None:
    if not enabled():
        return
    _ensure_worker()
    try:
        _q.put_nowait({
            "event": event,
            **who,
            "properties": {**(properties or {}), "$lib": "autome-backend"},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
    except queue.Full:
        pass  # analytics is the first thing to drop under pressure


def _ensure_worker() -> None:
    global _worker
    if _worker and _worker.is_alive():
        return
    with _worker_lock:
        if _worker and _worker.is_alive():
            return
        _worker = threading.Thread(target=_run, name="posthog-sender", daemon=True)
        _worker.start()


def _drain(block_s: float) -> list[dict]:
    batch: list[dict] = []
    try:
        batch.append(_q.get(timeout=block_s))
    except queue.Empty:
        return batch
    while len(batch) < BATCH_MAX:
        try:
            batch.append(_q.get_nowait())
        except queue.Empty:
            break
    return batch


def _send(batch: list[dict]) -> None:
    if not batch:  # the worker wakes every few seconds; an empty one reads nothing
        return
    from . import db_context
    with db_context.cross_user("analytics.resolve"):
        batch = [e for e in (_resolve(dict(item)) for item in batch) if e]
    if not batch:
        return
    try:
        httpx.post(f"{HOST}/batch/", json={"api_key": TOKEN, "batch": batch}, timeout=10)
    except Exception as e:  # an analytics outage must stay invisible
        logger.debug("posthog: batch of %d dropped: %s", len(batch), e)


def _run() -> None:
    while True:
        _send(_drain(FLUSH_EVERY_S))


@atexit.register
def _flush_at_exit() -> None:
    if enabled():
        rest: list[dict] = []
        while True:
            try:
                rest.append(_q.get_nowait())
            except queue.Empty:
                break
        _send(rest)


# ─── Feature flags ────────────────────────────────────────────────────

_flag_cache: dict[tuple[str, str], tuple[float, Optional[bool]]] = {}
_flag_cache_lock = threading.Lock()
_flag_key_locks: dict[tuple[str, str], tuple[threading.Lock, int]] = {}
_FLAG_CACHE_MAX = 4096
FLAG_TTL_S = 60.0


def _acquire_flag_lock(cache_key: tuple[str, str]) -> threading.Lock:
    """Per-(distinct_id, flag) single-flight lock so concurrent cache misses
    coalesce into one outbound PostHog HTTP call (HUD-524)."""
    with _flag_cache_lock:
        lock, waiters = _flag_key_locks.get(cache_key, (threading.Lock(), 0))
        _flag_key_locks[cache_key] = (lock, waiters + 1)
    lock.acquire()
    return lock


def _release_flag_lock(cache_key: tuple[str, str], lock: threading.Lock) -> None:
    lock.release()
    with _flag_cache_lock:
        entry = _flag_key_locks.get(cache_key)
        if entry and entry[0] is lock:
            if entry[1] <= 1:
                _flag_key_locks.pop(cache_key, None)
            else:
                _flag_key_locks[cache_key] = (lock, entry[1] - 1)


def _remote_flag(distinct_id: str, key: str, is_operator: bool) -> Optional[bool]:
    """PostHog's answer, or None when it has no such flag or can't be asked.

    The only person property sent is `operator`, so a flag like Operator-Personal-Modules
    can be conditioned on it for someone PostHog hasn't seen yet. Never the
    address (HUD-125)."""
    res = httpx.post(f"{HOST}/flags/?v=2", json={
        "api_key": TOKEN,
        "distinct_id": distinct_id,
        "person_properties": {"operator": bool(is_operator)},
    }, timeout=3)
    res.raise_for_status()
    flag = (res.json().get("flags") or {}).get(key)
    if flag is None:
        return None
    return bool(flag.get("enabled")) if isinstance(flag, dict) else bool(flag)


def feature_enabled(user_id, key: str, *, is_operator: bool) -> bool:
    """Whether flag `key` is on for this account. Operators only when
    PostHog is off, has no such flag, can't be asked, or the account has no
    analytics id — except DEFAULT_OFF_FLAGS, which fall back to False for
    everyone (operators included). An OPERATOR_ONLY_FLAGS flag is off for
    everyone else before PostHog is asked, so nothing PostHog answers can
    grant it."""
    if key in OPERATOR_ONLY_FLAGS and not is_operator:
        return False
    override = _env_flag_override(key)
    if override is not None:
        return override
    fallback = False if key in DEFAULT_OFF_FLAGS else is_operator
    if not enabled():
        return fallback
    aid = id_for_user(user_id)
    if not aid or not is_safe_id(aid):
        return fallback
    cache_key = (aid, key)
    now = time.time()
    hit = _flag_cache.get(cache_key)
    if hit and hit[0] > now:
        value = hit[1]
    else:
        key_lock = _acquire_flag_lock(cache_key)
        try:
            now = time.time()
            hit = _flag_cache.get(cache_key)
            if hit and hit[0] > now:
                value = hit[1]
            else:
                try:
                    value = _remote_flag(aid, key, is_operator)
                except Exception as e:
                    logger.warning("posthog: flag %s unavailable (%s); falling back to %s", key, e, fallback)
                    value = None
                with _flag_cache_lock:
                    if len(_flag_cache) >= _FLAG_CACHE_MAX:
                        expired = [k for k, (exp, _) in _flag_cache.items() if exp <= now]
                        for k in expired:
                            _flag_cache.pop(k, None)
                        if len(_flag_cache) >= _FLAG_CACHE_MAX:
                            oldest = sorted(_flag_cache.items(), key=lambda kv: kv[1][0])[: len(_flag_cache) // 2]
                            for k, _ in oldest:
                                _flag_cache.pop(k, None)
                    _flag_cache[cache_key] = (now + FLAG_TTL_S, value)
        finally:
            _release_flag_lock(cache_key, key_lock)
    return fallback if value is None else value


# ─── Deleting a person (HUD-34) ───────────────────────────────────────
#
# The project token above can only send events. Deleting a person needs the
# private API: a personal API key with person:write on the project, and the
# project's numeric id. Neither is configured yet, so until they are this
# says "not_configured", logs it, and the deletion runbook lists the PostHog
# person as a manual step. Nothing else about the deletion waits on it.
#
#   POSTHOG_PERSONAL_API_KEY   phx_…, scoped to person:write on the project
#   POSTHOG_PROJECT_ID         the numeric project id
#   POSTHOG_API_HOST           https://us.posthog.com (the private API host,
#                              not the us.i ingestion host)


def delete_person(distinct_id: str, client=None) -> str:
    """Delete the PostHog person with this distinct id, and their events.

    Returns "deleted", "not_found", "not_configured" or "error". Never
    raises: a deletion's other steps don't depend on this one."""
    key = os.getenv("POSTHOG_PERSONAL_API_KEY", "")
    project = os.getenv("POSTHOG_PROJECT_ID", "")
    host = os.getenv("POSTHOG_API_HOST", "https://us.posthog.com").rstrip("/")
    # Lowercased: an analytics id is a lowercase UUID already, and the
    # email-keyed persons from before HUD-125 were sent lowercase.
    distinct_id = (distinct_id or "").strip().lower()
    if not distinct_id:
        return "not_found"
    if not key or not project:
        logger.warning("posthog: person delete skipped, POSTHOG_PERSONAL_API_KEY / "
                       "POSTHOG_PROJECT_ID not set; delete the person by hand")
        return "not_configured"
    http = client or httpx
    headers = {"Authorization": f"Bearer {key}"}
    try:
        res = http.get(f"{host}/api/projects/{project}/persons/",
                       params={"distinct_id": distinct_id}, headers=headers, timeout=10)
        res.raise_for_status()
        people = res.json().get("results") or []
        if not people:
            return "not_found"
        for p in people:
            d = http.delete(f"{host}/api/projects/{project}/persons/{p['id']}/",
                            params={"delete_events": "true"}, headers=headers, timeout=10)
            if d.status_code >= 300 and d.status_code != 404:
                logger.error("posthog: person delete answered %s", d.status_code)
                return "error"
        return "deleted"
    except Exception as e:  # noqa: BLE001
        logger.error("posthog: person delete failed: %s", type(e).__name__)
        return "error"
