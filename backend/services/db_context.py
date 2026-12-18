"""Whose rows a database statement may see: the person, carried to Postgres (HUD-438).

The app's role owns every table and so bypasses row-level security; HUD-438
moves it to a non-owner role (`hh_app`) whose policies compare `user_id` to
`hh.user_id`, a transaction-local setting. This module is how that setting
gets there. Design: docs/design/hud-438-app-rls.md.

The principal
  One ContextVar, `_principal`, default None. It holds a `Person` (a user id
  and a kind: person, agent, operator), a `CrossUser(reason)` for code that
  reads across people under a registered reason, or `MAINTENANCE` for
  migrations and upkeep. It is set by:
    - the auth dependency that hands the user to the route (`_bind_principal`,
      set-once per request: the same person again is a no-op, a different
      person raises `PrincipalConflict`);
    - MCP's `set_caller_email`;
    - `as_user(uid)` and `spawn(..., as_user=uid)` for jobs;
    - `cross_user(reason)`, `maintenance()`, `pre_auth()`;
    - `auth_bound(...)` and `bind_auth_for_request(...)`: the credential a
      lookup before a person is known may match (`AuthKey`, hh_auth's rows).

The hook
  Every app connection is an `HHConnection`. It overrides `cursor()`, so every
  cursor factory (plain, RealDictCursor, named) gets the hooked mixin, which
  decides before each statement:
    - a NEW transaction (status IDLE) is bound to the current principal, by a
      `set_config(..., true)` prefix in the same round trip. No principal is
      bound as explicit EMPTY values, so a stray session-level setting never
      applies (security review finding 2).
    - INSIDE a transaction, a different principal than the one it was bound
      to raises `PrincipalChanged`. It is never re-bound: ROLLBACK TO
      SAVEPOINT would put the server back on the old person while Python
      believed the new one, and a named cursor evaluates its policy at the
      first FETCH (finding 1).
    - `SELECT 1` (pool liveness) and `DISCARD ALL` pass through. A transaction
      a liveness probe opened is recorded as unbound, and its first real
      statement binds it.
    - WITH HOLD cursors are refused: they outlive the transaction's binding.

Modes (`configure`, or HH_DB_CONTEXT / HH_DB_CONTEXT_STRICT)
  shadow   the default. SQL is never changed. A transaction with no principal,
           and a principal change inside one, are counted and logged (caller
           only: no SQL, no values). This is production while the app still
           connects as the owner, so the paths tests miss get named.
  bound    the prefix is applied, and a change inside a transaction raises.
  strict   (with bound) a transaction with no principal raises NoDbContext.

Nothing here touches the network or the database on import.
"""

from __future__ import annotations

import contextvars
import logging
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import psycopg2
import psycopg2.extensions
import psycopg2.sql

logger = logging.getLogger(__name__)

KINDS = ("person", "agent", "operator")
REASON_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")


# ── Principals ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Person:
    user_id: int
    kind: str = "person"

    def __post_init__(self):
        if isinstance(self.user_id, bool) or not isinstance(self.user_id, int) or self.user_id <= 0:
            raise ValueError("Person needs a positive integer user id")
        if self.kind not in KINDS:
            raise ValueError(f"unknown principal kind {self.kind!r}")


@dataclass(frozen=True)
class CrossUser:
    reason: str
    subject: Optional[int] = None     # whose behalf, when a policy narrows by it

    def __post_init__(self):
        if not REASON_RE.match(self.reason or ""):
            raise ValueError("a cross-user reason is a dotted lowercase name")


# Which credential a transaction presents to hh_auth (design 3.4). Who may
# bind what is enforced here, by source: an address from something signed (or
# the public waitlist form, which never reads or returns existing rows for an
# unverified address), a jti only after the JWT verified, the Oura account only
# after the webhook's signature checked. backend/test_db_context_lint.py pins
# the call sites that bind an address.
AUTH_EMAIL_SOURCES = frozenset({"jwt", "google_callback", "waitlist_token", "waitlist_email", "server_config"})
# {table: the sources allowed to name a row of it}. The table namespaces the
# value (`mcp_tokens:<jti>`), so a value presented for one table can never
# match a column of another; app_rls's policies read the same prefix.
AUTH_KEY_TABLES: dict[str, frozenset] = {
    "mcp_tokens": frozenset({"jwt"}),
    "revoked_sessions": frozenset({"jwt"}),
    "oura_accounts": frozenset({"oura_signature"}),
    "oauth_refresh_tokens": frozenset({"presented"}),
    "oauth_authorization_codes": frozenset({"presented"}),
    "oauth_clients": frozenset({"presented", "minted"}),
    "oauth_states": frozenset({"presented", "minted", "waitlist_token"}),
    "invite_codes": frozenset({"presented"}),
    "bio_age_cards": frozenset({"presented"}),
}
_AUTH_MAX = 512


def _presentable(value) -> bool:
    """Can this value be presented at all? Raw request input reaches here. An
    over-long value, a NUL or text that won't encode binds nothing, so the
    lookup finds no row and the route refuses as it always did, instead of the
    binder raising a 500."""
    if not isinstance(value, str) or len(value) > _AUTH_MAX or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


@dataclass(frozen=True)
class AuthKey:
    """What this transaction presents. Never logged: repr hides both."""
    email: Optional[str] = field(default=None, repr=False)
    key: Optional[str] = field(default=None, repr=False)

    def __post_init__(self):
        for name in ("email", "key"):
            v = getattr(self, name)
            if v is not None and (not isinstance(v, str) or len(v) > _AUTH_MAX):
                raise ValueError(f"AuthKey.{name} must be a short string")


class _Marker:
    def __init__(self, name: str):
        self.name = name

    def __repr__(self):
        return self.name


MAINTENANCE = _Marker("MAINTENANCE")   # migrations, upkeep: never prefixed
PRE_AUTH = _Marker("PRE_AUTH")         # credential lookups before a person is known
_UNBOUND = _Marker("UNBOUND")          # a transaction a liveness probe opened
_EMPTY = _Marker("EMPTY")              # a transaction bound to nobody

_principal: contextvars.ContextVar = contextvars.ContextVar("hh_db_principal", default=None)


class NoDbContext(RuntimeError):
    """A statement ran on an app connection with no principal (strict mode)."""


class PrincipalChanged(RuntimeError):
    """A transaction bound to one principal was used by another."""


class PrincipalConflict(RuntimeError):
    """One request or job tried to act as two different people."""


def current():
    return _principal.get()


def role_for_principal(p=None) -> str:
    """Which Postgres role should execute statements for `p` (HUD-438 (c)).

    Person (and unset) -> 'hh_app'; AuthKey / PRE_AUTH -> 'hh_auth';
    CrossUser -> 'hh_ops'; MAINTENANCE -> 'owner'.
    """
    if p is None:
        p = _principal.get()
    if p is MAINTENANCE:
        return "owner"
    if isinstance(p, AuthKey) or p is PRE_AUTH:
        return "hh_auth"
    if isinstance(p, CrossUser):
        return "hh_ops"
    return "hh_app"


def _same_person(a, b) -> bool:
    return isinstance(a, Person) and isinstance(b, Person) and a.user_id == b.user_id


def _bind_principal(user_id: int, kind: str = "person") -> Person:
    """Bind the request's person. Called only by the auth dependencies that hand
    the user to the route (backend/auth/dependencies.py): set-once, so the same
    person again is a no-op (an operator dependency over `require_auth` upgrades
    person to operator), and a different person raises PrincipalConflict."""
    p = Person(int(user_id), kind)
    cur = _principal.get()
    if cur is None or cur is PRE_AUTH:
        _principal.set(p)
        return p
    if _same_person(cur, p):
        if cur.kind == p.kind or cur.kind == "operator" or p.kind == "person":
            return cur
        if cur.kind == "person" and p.kind == "operator":
            _principal.set(p)
            return p
    raise PrincipalConflict("this request already acts for someone else")


@contextmanager
def as_user(user_id: int, kind: str = "person"):
    """Act as one person for the block (jobs, and per-person work in a sweep).
    Raises inside a different bound person: a job can't borrow a request."""
    p = Person(int(user_id), kind)
    cur = _principal.get()
    if isinstance(cur, Person) and cur.user_id != p.user_id:
        raise PrincipalConflict("as_user inside a different person's context")
    token = _principal.set(p)
    try:
        yield p
    finally:
        _principal.reset(token)


def _auth_principal(source: str, email=None, key=None) -> AuthKey:
    """The AuthKey for one binding, with what an enclosing binding already
    presents (a route binds the address, a lookup inside it adds the key)."""
    if email:
        if source not in AUTH_EMAIL_SOURCES:
            raise ValueError(f"an address can't be bound from {source!r}")
        email = str(email).strip().lower()
        if not _presentable(email):
            email = None
    value = None
    if key is not None:
        table, raw = key
        allowed = AUTH_KEY_TABLES.get(table)
        if allowed is None or source not in allowed:
            raise ValueError(f"{table!r} can't be bound from {source!r}")
        value = f"{table}:{raw}" if raw not in (None, "") else None
        if value is not None and not _presentable(value):
            value = None
    cur = _principal.get()
    if isinstance(cur, AuthKey):
        email = email or cur.email
        value = value or cur.key
    return AuthKey(email or None, value)


@contextmanager
def auth_bound(*, source: str, email=None, key=None):
    """Present a credential for the block: `email`, and/or `key` as
    (table, value). Runs as hh_auth from HUD-438 (c); the owner ignores it."""
    token = _principal.set(_auth_principal(source, email, key))
    try:
        yield
    finally:
        _principal.reset(token)


def bind_auth_for_request(*, source: str, email=None, key=None) -> None:
    """auth_bound for the rest of this request or task, where a block would
    re-indent a whole route. The context dies with the request."""
    _principal.set(_auth_principal(source, email, key))


@contextmanager
def maybe_as_user(user_id):
    """as_user, or nothing when there is no person (`None`, an unbound client
    or an unresolved sign-in). Until the app connects as hh_app, a request
    bound to a different person is counted and left alone rather than refused:
    no call that works today may start failing before HUD-438 (c)."""
    if not user_id:
        yield None
        return
    cur = _principal.get()
    if isinstance(cur, Person) and cur.user_id != int(user_id) and _config["mode"] != "bound":
        # Counted apart: it must be zero through a soak before HUD-438 (c),
        # where this same call raises.
        _event("person_conflicts", "maybe_as_user")
        yield None
        return
    with as_user(user_id) as p:
        yield p


@contextmanager
def maintenance():
    """Migrations and upkeep: statements pass through unprefixed."""
    token = _principal.set(MAINTENANCE)
    try:
        yield
    finally:
        _principal.reset(token)


@contextmanager
def pre_auth():
    """Credential lookups before a person is known (resolve a token or an
    address). Under hh_app these see no person's rows; HUD-438 (b) moves them
    to the hh_auth role, keyed to the presented credential."""
    token = _principal.set(PRE_AUTH)
    try:
        yield
    finally:
        _principal.reset(token)


# ── Cross-user reasons ─────────────────────────────────────────────────────

@dataclass(frozen=True)
class Reason:
    """One registered reason to act across people. `sites` pins the call sites
    ("path/from/repo.py:function") allowed to use it, and `writes` names the
    tables it may change. What the database allows it is app_rls.OPS_SPEC: a
    reason with an entry there can write what that entry lists, and the
    policy is FOR ALL across a table's reasons until the gate before HUD-438
    (c) splits it. backend/test_db_context_lint.py checks sites both ways."""
    description: str
    sites: frozenset = field(default_factory=frozenset)
    writes: frozenset = field(default_factory=frozenset)
    # True only for a reason that really reads across every person's tables
    # (hh_ops_all). Everything else gets exactly what app_rls.OPS_SPEC lists.
    reads_all: bool = False
    # Reads one person's rows, across their tables, for the person named in
    # cross_user(..., subject=). Never anyone else's.
    reads_subject: bool = False
    live_grant: bool = False     # reads_subject only while the person has a live support grant
    owned_writes: bool = False   # may DELETE the subject's rows in every table that has them


# Reviewed: a new entry is a security review item. Each pairs with the
# app_rls.OPS_SPEC entry that says what it may touch.
CROSS_USER_REASONS: dict[str, Reason] = {
    "auth.allowlist": Reason(
        "the sign-in gate's cached list of live grants",
        sites=frozenset({"backend/auth/config.py:load_access_grants"})),
    "auth.revoked_sessions": Reason(
        "the cached list of signed-out session ids",
        sites=frozenset({"backend/auth/token_manager.py:session_is_revoked"})),
    "oauth.approve_client": Reason(
        "binding a registered, unclaimed client to the first person who approves it",
        sites=frozenset({"backend/auth/token_manager.py:approve_oauth_client"}),
        writes=frozenset({"oauth_clients"})),
    "invite.redeemed_names": Reason(
        "first names of people who joined with a person's own invite codes",
        sites=frozenset({"backend/services/invites.py:first_names"})),
    "auth.purge": Reason(
        "the hourly sweep of expired credentials and sign-in state",
        sites=frozenset({"backend/services/credential_purge.py:sweep"}),
        writes=frozenset({"oauth_states", "oauth_refresh_tokens", "oauth_authorization_codes",
                          "revoked_sessions"})),
    "op.waitlist": Reason(
        "the operator's waitlist and access pages: every entry and grant, approvals and revocations",
        sites=frozenset({"backend/routers/waitlist.py:list_waitlist", "backend/routers/waitlist.py:approve_waitlist",
                         "backend/routers/waitlist.py:decline_waitlist", "backend/routers/waitlist.py:revoke_waitlist",
                         "backend/routers/waitlist.py:list_access", "backend/routers/waitlist.py:revoke_access",
                         "backend/routers/waitlist.py:revoke_access_email"}),
        writes=frozenset({"waitlist", "access_grants", "email_outbox"})),
    "op.invites": Reason(
        "the operator's invite page: mint, list and revoke codes",
        sites=frozenset({"backend/routers/invites.py:mint_invites", "backend/routers/invites.py:list_invites",
                         "backend/routers/invites.py:revoke_invites"}),
        writes=frozenset({"invite_codes"})),
    "op.biomarkers": Reason(
        "the biomarker review queue and the aliases it approves; no person's results",
        sites=frozenset({"backend/routers/biomarkers.py:review_queue", "backend/routers/biomarkers.py:approve_alias"}),
        writes=frozenset({"biomarker_review_queue", "biomarker_aliases"})),
    "account.delete": Reason(
        "one person's account, erased: every row that is theirs, from their request or a resume",
        sites=frozenset({"backend/services/account_data.py:request_own_deletion",
                         "backend/services/account_data.py:run_deletion"}),
        reads_subject=True, owned_writes=True,
        writes=frozenset({"account_deletions", "account_exports", "access_grants", "waitlist", "invite_codes",
                          "mcp_tokens", "oauth_refresh_tokens", "support_grants", "tasks", "task_projects",
                          "task_labels", "task_label_links", "task_comments", "task_project_members",
                          "email_outbox", "email_events", "email_preferences", "users", "user_identities"})),
    "account.export": Reason(
        "the address-keyed rows of one person's own archive",
        sites=frozenset({"backend/services/account_data.py:_address_rows", "backend/services/account_data.py:_team_rows",
                         "backend/services/account_data.py:write_export"}),
        writes=frozenset()),
    "analytics.resolve": Reason(
        "the sender thread swaps a user id or an address for its stored analytics id",
        sites=frozenset({"backend/services/analytics.py:_send"}), writes=frozenset()),
    "account.file_guard": Reason(
        "before a deletion removes files: who else holds an address or wiki image, so a shared file survives",
        sites=frozenset({"backend/services/account_data.py:read_file_guard"}), writes=frozenset()),
    "costs.snapshot": Reason(
        "per-person row counts for the storage bill: an owner column only, on every table with one",
        sites=frozenset({"backend/routers/costs.py:_run_snapshot"}), writes=frozenset({"usage_storage_snapshots"})),
    "upload.biomarker_names": Reason(
        "the biomarker registry's reference rows and the name tally an upload adds to; no person's results",
        sites=frozenset({"backend/services/biomarker_registry.py:seed_reference",
                         "backend/services/biomarker_registry.py:apply_deferred"}),
        writes=frozenset({"biomarker_registry", "biomarker_aliases", "biomarker_review_queue"})),
    "supplements.seed_mappings": Reason(
        "the biomarker-to-supplement reference rows, seeded when missing",
        sites=frozenset({"backend/services/supplement_engine.py:_ensure_biomarker_mappings"}),
        writes=frozenset({"biomarker_supplement_mappings"})),
    "op.support": Reason(
        "the operator's support inbox: requests, messages and grant state, never the referenced record",
        sites=frozenset({"backend/routers/support.py:inbox", "backend/routers/support.py:operator_thread",
                         "backend/routers/support.py:operator_reply", "backend/routers/support.py:operator_update",
                         "backend/routers/support.py:granted", "backend/routers/support.py:operator_attachment"}),
        writes=frozenset({"support_requests", "support_messages", "support_grants", "email_outbox"})),
    "op.support_granted": Reason(
        "one record a person granted an operator, read for that person, and the log of the read",
        sites=frozenset({"backend/routers/support.py:granted"}), reads_subject=True, live_grant=True,
        writes=frozenset({"support_access_log"})),
    "op.costs": Reason(
        "the operator's cost page: usage events and snapshots across accounts",
        sites=frozenset({"backend/routers/costs.py:get_costs"})),
    "op.oura_webhooks": Reason(
        "the operator's copy of Oura's app-level webhook subscriptions",
        sites=frozenset({"backend/services/oura_webhooks.py:stored", "backend/services/oura_webhooks.py:_mirror"}),
        writes=frozenset({"oura_webhook_subscriptions"})),
    "sweep.weather": Reason("who has weather to refresh; ids only", sites=frozenset({"backend/main.py:_weather_and_location_pass"})),
    "sweep.location": Reason("who has location days to enrich; ids only", sites=frozenset({"backend/main.py:_weather_and_location_pass"})),
    "sweep.oura": Reason("who has Oura connected; ids only", sites=frozenset({"backend/main.py:_oura_sync_pass"})),
    "sweep.peloton": Reason("who has Peloton connected; ids only", sites=frozenset({"backend/main.py:_peloton_sync_pass"})),
    "sweep.nutrition": Reason(
        "ending abandoned nutrition imports, for everyone",
        sites=frozenset({"backend/routers/food_import.py:sweep_abandoned"}), writes=frozenset({"nutrition_imports"})),
    "sweep.genome_connect": Reason(
        "connections to poll Genome Computer for; the refresh runs as the person",
        sites=frozenset({"backend/routers/genome_connect.py:poll_all"})),
    "sweep.account": Reason(
        "expired exports, deletion records past retention, finished deletion notices, past procedure dates",
        sites=frozenset({"backend/main.py:_account_jobs_once", "backend/services/account_data.py:_deletion_owner",
                         "backend/services/account_data.py:resume_open_deletions"}),
        writes=frozenset({"account_exports", "account_deletions", "email_outbox", "email_events", "glp1_context"})),
    "sweep.heal_runs": Reason(
        "insights runs a restart killed, marked failed",
        sites=frozenset({"backend/main.py:_heal_runs_pass"}), writes=frozenset({"dna_insights_runs", "life_insights_runs"})),
    "sweep.uploads": Reason(
        "upload jobs a restart interrupted, and raw files they left",
        sites=frozenset({"backend/routers/upload.py:_fail_orphaned_jobs", "backend/routers/upload.py:_delete_stranded_raw_files"}),
        writes=frozenset({"upload_jobs"})),
    "sweep.import_worker": Reason(
        "standalone import worker claiming queued jobs, healing stale heartbeats, and sweeping expired temp files",
        sites=frozenset({
            "backend/workers/import_worker.py:claim_next_job",
            "backend/workers/import_worker.py:heal_stale_jobs",
            "backend/workers/import_worker.py:sweep_expired_files",
            "backend/workers/import_worker.py:sweep_expired_confirmations",
        }),
        writes=frozenset({"import_jobs"})),
    "cron.find_person": Reason("the id of the account a cron job names", sites=frozenset({"backend/services/cron_lookup.py:person_by_address"})),
    "sweep.gratitude": Reason("who has gratitude prompts on; ids only", sites=frozenset({"backend/services/gratitude_prompts.py:run"})),
    "sweep.digest": Reason("who gets the weekly digest; ids only", sites=frozenset({"backend/services/weekly_digest.py:run"})),
    "sweep.cost_retention": Reason(
        "deleting usage rows past retention",
        sites=frozenset({"backend/services/usage_retention.py:run_sweep"}),
        writes=frozenset({"usage_events", "usage_storage_snapshots"})),
    "sweep.support_prune": Reason(
        "support drafts past 24 hours and requests resolved over 2 years ago",
        sites=frozenset({"backend/services/support.py:prune_sweep"}),
        writes=frozenset({"support_requests", "support_messages", "support_grants", "support_attachments",
                          "support_access_log", "support_drafts"})),
    "mail.dispatch": Reason(
        "the email dispatcher: claims, sends and records every queued message",
        sites=frozenset({"backend/services/mail/dispatcher.py:dispatch"}),
        writes=frozenset({"email_outbox", "email_suppressions"})),
    "mail.events": Reason(
        "delivery events from the provider's queue",
        sites=frozenset({"backend/services/mail/events.py:pull_once"}),
        writes=frozenset({"email_events", "email_outbox", "email_suppressions"})),
    "mail.retention": Reason(
        "clearing old bodies and rows, reducing old event payloads",
        sites=frozenset({"backend/services/mail/retention.py:run_sweep"}),
        writes=frozenset({"email_outbox", "email_events", "email_suppressions"})),
    "webhook.genome_connect": Reason(
        "resolve a signed Genome Computer webhook to its owner and record delivery",
        sites=frozenset({"backend/routers/genome_connect.py:_process_webhook"}),
        writes=frozenset({"genome_connection_events"})),
}


@contextmanager
def cross_user(reason: str, subject: Optional[int] = None):
    """Read across people for a registered reason, logged once per block.
    `subject`: the person it is on behalf of, for a policy that narrows by it."""
    if reason not in CROSS_USER_REASONS:
        raise ValueError(f"cross_user: {reason!r} is not a registered reason")
    before = _principal.get()
    started = time.monotonic()
    token = _principal.set(CrossUser(reason, int(subject) if subject else None))
    _bump("cross_user_blocks")
    try:
        yield
    finally:
        _principal.reset(token)
        logger.info("cross_user reason=%s caller=%s by=%s ms=%d", reason, _caller(),
                    _describe(before), int((time.monotonic() - started) * 1000))


# ── Threads ────────────────────────────────────────────────────────────────

def spawn(target: Callable, *args, as_user_id: Optional[int] = None, name: Optional[str] = None,
          daemon: bool = True, **kwargs) -> threading.Thread:
    """Start a thread in a FRESH context, acting for `as_user_id` if given.
    Never inherits the starter's principal (a lazily started worker would
    otherwise keep the first request's person for its whole life)."""
    def run():
        if as_user_id is not None:
            with as_user(as_user_id):
                target(*args, **kwargs)
        else:
            target(*args, **kwargs)
    ctx = contextvars.Context()
    t = threading.Thread(target=ctx.run, args=(run,), name=name, daemon=daemon)
    t.start()
    return t


def spawn_inheriting(target: Callable, *args, name: Optional[str] = None, daemon: bool = True, **kwargs) -> threading.Thread:
    """A helper thread of the same job: same principal, in a copy of this
    context. Use for a job's heartbeat or worker, never for new work."""
    ctx = contextvars.copy_context()
    t = threading.Thread(target=ctx.run, args=(target, *args), kwargs=kwargs, name=name, daemon=daemon)
    t.start()
    return t


def submit_inheriting(pool, fn: Callable, *args, **kwargs):
    """pool.submit in a copy of this context: a worker of the same job."""
    return pool.submit(contextvars.copy_context().run, fn, *args, **kwargs)


def detached(fn: Callable, *args, **kwargs):
    """Call `fn` in a fresh, empty context."""
    return contextvars.Context().run(fn, *args, **kwargs)


# ── Mode and counters ──────────────────────────────────────────────────────

_default_app = os.environ.get("HH_DB_ROLE") == "app"
_config = {
    "mode": os.environ.get("HH_DB_CONTEXT", "bound" if _default_app else "shadow"),
    "strict": (
        os.environ.get("HH_DB_CONTEXT_STRICT") != "0"
        if _default_app
        else os.environ.get("HH_DB_CONTEXT_STRICT") == "1"
    ),
}
if _config["mode"] not in ("shadow", "bound"):
    raise RuntimeError("HH_DB_CONTEXT must be 'shadow' or 'bound'")

_stats_lock = threading.Lock()
_stats = {"context_missing": 0, "principal_changes": 0, "thread_changes": 0, "cross_user_blocks": 0,
          "person_conflicts": 0}
_logged: dict[str, float] = {}
LOG_EVERY_S = 600.0
# Which callers had no principal, and how often: what HUD-438 (b) has to
# fix, and what the isolation test compares with KNOWN_MISSING_CONTEXT.
# module:function only. Capped so an unbounded caller can't grow it.
_missing_callers: dict[str, int] = {}
_MISSING_CALLERS_CAP = 2000


def configure(mode: Optional[str] = None, strict: Optional[bool] = None) -> None:
    if mode is not None:
        if mode not in ("shadow", "bound"):
            raise ValueError("mode is 'shadow' or 'bound'")
        _config["mode"] = mode
    if strict is not None:
        _config["strict"] = bool(strict)


def mode() -> str:
    return _config["mode"]


def is_strict() -> bool:
    return _config["mode"] == "bound" and _config["strict"]


def stats() -> dict:
    with _stats_lock:
        return dict(_stats)


def missing_callers() -> dict[str, int]:
    """{module:function: count} of the transactions that had no principal."""
    with _stats_lock:
        return dict(_missing_callers)


def _bump(key: str) -> None:
    with _stats_lock:
        _stats[key] += 1


# dna_server is imported both as `dna_server` (the web app puts mcp_server/ on
# the path) and as `mcp_server.dna_server`; its execute wrapper is plumbing.
_SKIP_MODULES = ("backend.services.db_context", "backend.database", "psycopg2", "contextlib",
                 "mcp_server.dna_server", "dna_server")


def _caller() -> str:
    """module:function of the first frame outside the database plumbing."""
    f = sys._getframe(1)
    while f is not None:
        mod = f.f_globals.get("__name__", "")
        if not mod.startswith(_SKIP_MODULES):
            return f"{mod}:{f.f_code.co_name}"
        f = f.f_back
    return "unknown"


def _describe(p) -> str:
    if isinstance(p, Person):
        return f"{p.kind} {p.user_id}"
    if isinstance(p, CrossUser):
        return f"cross_user {p.reason}"
    if isinstance(p, AuthKey):
        return "auth_key"
    return "none" if p is None else repr(p)


def _event(kind: str, detail: str = "") -> None:
    _bump(kind)
    where = _caller()
    if kind == "context_missing":
        with _stats_lock:
            if where in _missing_callers or len(_missing_callers) < _MISSING_CALLERS_CAP:
                _missing_callers[where] = _missing_callers.get(where, 0) + 1
    now = time.monotonic()
    key = f"{kind}:{where}"
    if now - _logged.get(key, -1e9) >= LOG_EVERY_S:
        _logged[key] = now
        logger.warning("db_%s caller=%s %s", kind, where, detail)


# ── The decision (pure) ────────────────────────────────────────────────────

PASSTHROUGH = frozenset({"SELECT 1", "DISCARD ALL"})


@dataclass(frozen=True)
class Decision:
    bind: Any            # what to bind this statement's transaction to, or None for "leave it"
    record: Any          # the connection's new record for the current transaction
    event: Optional[str] = None   # "context_missing" | "principal_changes"
    error: Optional[type] = None  # exception to raise instead of running


def decide(*, idle: bool, recorded: Any, principal: Any, passthrough: bool,
           mode: str, strict: bool) -> Decision:
    """What the hook does before one statement. `idle`: no transaction is open,
    so this statement starts one. `recorded`: what the open transaction was
    bound to (meaningless when idle)."""
    if passthrough:
        return Decision(bind=None, record=_UNBOUND if idle else recorded)
    want = _EMPTY if principal is None else principal
    if principal is MAINTENANCE:
        if idle or recorded is _UNBOUND:
            # Bound mode binds maintenance too, to empty values, so a stray
            # session-level setting never reaches a migration (a1 review).
            return Decision(bind=MAINTENANCE if mode == "bound" else None, record=MAINTENANCE)
        if recorded is MAINTENANCE:
            return Decision(bind=None, record=MAINTENANCE)
        return _changed(recorded, mode)
    if idle or recorded is _UNBOUND:
        # PRE_AUTH is deliberate (a credential lookup), so it is not "missing";
        # it binds the same empty values as nobody.
        event = "context_missing" if principal is None else None
        err = NoDbContext if (event and mode == "bound" and strict) else None
        return Decision(bind=want if mode == "bound" else None, record=want, event=event, error=err)
    if recorded == want:
        return Decision(bind=None, record=recorded)
    return _changed(recorded, mode)


def _changed(recorded, mode) -> Decision:
    return Decision(bind=None, record=recorded, event="principal_changes",
                    error=PrincipalChanged if mode == "bound" else None)


def _text_expr(value: Optional[str]) -> str:
    """A SQL expression for `value`, hex-encoded: a presented credential can
    hold any character, and this text is joined to the caller's query, whose
    parameters psycopg2 interpolates afterwards (so a % must not appear)."""
    if not value:
        return "''"
    return f"pg_catalog.convert_from(pg_catalog.decode('{value.encode('utf-8').hex()}', 'hex'), 'UTF8')"


def setting_sql(bound) -> str:
    """The binding statement. Every value is constrained (an int, a fixed kind,
    a pattern-checked reason), so it is built as text, never as a parameter:
    psycopg2 then never sees a % of ours in the caller's query."""
    uid = kind = reason = subject = ""
    email_expr = key_expr = "''"
    if isinstance(bound, AuthKey):
        email_expr, key_expr = _text_expr(bound.email), _text_expr(bound.key)
    elif isinstance(bound, Person):
        uid, kind = str(int(bound.user_id)), bound.kind
        if kind not in KINDS:
            raise ValueError("bad kind")
    elif isinstance(bound, CrossUser):
        if not REASON_RE.match(bound.reason):
            raise ValueError("bad reason")
        reason = bound.reason
        subject = str(int(bound.subject)) if bound.subject else ""
    elif bound not in (_EMPTY, PRE_AUTH, MAINTENANCE):
        raise ValueError(f"cannot bind {bound!r}")
    # The credential settings are written on every binding, so a transaction
    # that isn't presenting one has them explicitly empty (the a2b gate).
    return ("SELECT pg_catalog.set_config('hh.user_id', '%s', true), "
            "pg_catalog.set_config('hh.principal_kind', '%s', true), "
            "pg_catalog.set_config('hh.ops_reason', '%s', true), "
            "pg_catalog.set_config('hh.ops_subject', '%s', true), "
            "pg_catalog.set_config('hh.auth_email', %s, true), "
            "pg_catalog.set_config('hh.auth_key', %s, true)" % (uid, kind, reason, subject, email_expr, key_expr))


def _as_text(query, conn):
    """The statement as str or bytes. Composable is rendered; anything else is
    refused rather than guessed at."""
    if isinstance(query, (str, bytes)):
        return query
    if isinstance(query, psycopg2.sql.Composable):
        return query.as_string(conn)
    raise TypeError(f"unsupported query type {type(query).__name__}")


def _is_passthrough(text) -> bool:
    s = text.decode("utf-8", "replace") if isinstance(text, bytes) else text
    return s.strip().rstrip(";").strip().upper() in PASSTHROUGH


_SET_TRANSACTION = re.compile(r"\s*SET\s+TRANSACTION\b", re.I)


def prefixed(text, bound):
    """The binding, ahead of the statement. Except SET TRANSACTION, which has
    to be the transaction's first statement: the binding follows it. Bytes
    stay bytes, byte for byte."""
    sql = setting_sql(bound)
    if isinstance(text, bytes):
        pre = sql.encode("ascii")
        if _SET_TRANSACTION.match(text.decode("latin-1")):
            return text.rstrip().rstrip(b";") + b"; " + pre
        return pre + b"; " + text
    if _SET_TRANSACTION.match(text):
        return text.rstrip().rstrip(";") + "; " + sql
    return sql + "; " + text


# ── The connection and its cursors ─────────────────────────────────────────

class _HookMixin:
    """Mixed into every cursor class an HHConnection hands out."""

    def _hh_lock(self):
        lock = getattr(self.connection, "_hh_lock", None)
        return lock if lock is not None else _NO_LOCK

    def _hh_decide(self, text):
        """Decide, check the transaction's thread, record. Called with the
        connection's lock held, and the statement runs before it is released:
        a decision made on one thread can't be executed after another thread
        opened a transaction in between (a1 review: A's transaction ran bound
        to B)."""
        conn = self.connection
        p = _principal.get()
        idle = conn.info.transaction_status == psycopg2.extensions.TRANSACTION_STATUS_IDLE
        me = threading.get_ident()
        owner = getattr(conn, "_hh_thread", None)
        if not idle and not conn.autocommit and owner is not None and owner != me:
            # Another thread's open transaction. Not an identity leak by itself
            # (the principal check below still applies), but two threads in one
            # transaction commit and roll back each other's work.
            _event("thread_changes", f"principal={_describe(p)}")
            if _config["mode"] == "bound":
                raise PrincipalChanged("PrincipalChanged: a statement from another thread inside an open "
                                       "transaction (HUD-438)")
        d = decide(idle=idle, recorded=getattr(conn, "_hh_txn", _UNBOUND), principal=p,
                   passthrough=text is not None and _is_passthrough(text),
                   mode=_config["mode"], strict=_config["strict"])
        if d.event:
            _event(d.event, f"principal={_describe(p)}")
        if d.error is not None:
            raise d.error(f"{d.error.__name__}: principal={_describe(p)} (HUD-438)")
        conn._hh_txn = d.record
        if idle:
            conn._hh_thread = None if conn.autocommit else me
        return d

    def _hh_after(self):
        """After a statement, still under the lock: if it left a transaction
        open that no thread owns, this thread owns it. That happens when the
        decision was made in autocommit and autocommit was turned off before
        the statement ran (a1 re-review): psycopg2 then opened the
        transaction, and _hh_decide had recorded no owner."""
        conn = self.connection
        if (getattr(conn, "_hh_thread", None) is None and not conn.autocommit
                and conn.info.transaction_status != psycopg2.extensions.TRANSACTION_STATUS_IDLE):
            conn._hh_thread = threading.get_ident()

    def _hh_plain(self, sql_text):
        plain = psycopg2.extensions.cursor(self.connection)
        try:
            psycopg2.extensions.cursor.execute(plain, sql_text)
        finally:
            plain.close()

    def _hh_bind_alone(self, bound):
        if self.connection.autocommit:
            raise RuntimeError("COPY and named cursors need a transaction to carry the binding (HUD-438)")
        self._hh_plain(setting_sql(bound))

    def execute(self, query, vars=None):
        text = _as_text(query, self.connection)
        if isinstance(text, (str, bytes)) and not text.strip():
            return super().execute(query, vars)
        with self._hh_lock():
            try:
                d = self._hh_decide(text)
                if d.bind is None:
                    return super().execute(text, vars)
                if d.bind is MAINTENANCE and self.connection.autocommit:
                    # A maintenance statement may be one that can't run inside a
                    # transaction block (CREATE INDEX CONCURRENTLY, VACUUM), which a
                    # multi-statement prefix would make it. Clear the session's
                    # values on their own first; in autocommit that holds for it.
                    self._hh_plain(setting_sql(MAINTENANCE).replace(", true)", ", false)"))
                    return super().execute(text, vars)
                if self.name is not None:          # a named cursor: DECLARE takes one statement
                    self._hh_bind_alone(d.bind)
                    return super().execute(text, vars)
                return super().execute(prefixed(text, d.bind), vars)
            finally:
                self._hh_after()

    def executemany(self, query, vars_list):
        text = _as_text(query, self.connection)
        if _config["mode"] == "bound" and self.connection.autocommit:
            # Each statement is its own transaction; each needs its own binding.
            for v in vars_list:
                self.execute(text, v)
            return None
        with self._hh_lock():
            try:
                d = self._hh_decide(text)
                if d.bind is not None:
                    self._hh_bind_alone(d.bind)
                return super().executemany(text, vars_list)
            finally:
                self._hh_after()

    def _hh_copy(self, sql_text):
        d = self._hh_decide(sql_text)
        if d.bind is not None:
            self._hh_bind_alone(d.bind)

    def copy_expert(self, sql, file, size=8192):
        text = _as_text(sql, self.connection)
        with self._hh_lock():
            self._hh_copy(text)
            try:
                return super().copy_expert(text, file, size)
            finally:
                self._hh_after()

    def copy_from(self, file, table, sep="\t", null="\\N", size=8192, columns=None):
        with self._hh_lock():
            self._hh_copy(f"COPY {table}")
            try:
                return super().copy_from(file, table, sep=sep, null=null, size=size, columns=columns)
            finally:
                self._hh_after()

    def copy_to(self, file, table, sep="\t", null="\\N", columns=None):
        with self._hh_lock():
            self._hh_copy(f"COPY {table}")
            try:
                return super().copy_to(file, table, sep=sep, null=null, columns=columns)
            finally:
                self._hh_after()

    def callproc(self, procname, parameters=None):
        with self._hh_lock():
            self._hh_copy(f"CALL {procname}")
            try:
                return super().callproc(procname, parameters)
            finally:
                self._hh_after()


_hooked_classes: dict[type, type] = {}
_hooked_lock = threading.Lock()


def hooked(factory: type) -> type:
    if issubclass(factory, _HookMixin):
        return factory
    with _hooked_lock:
        cls = _hooked_classes.get(factory)
        if cls is None:
            cls = type(f"HH{factory.__name__}", (_HookMixin, factory), {})
            _hooked_classes[factory] = cls
        return cls


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


_NO_LOCK = _NoLock()


class HHConnection(psycopg2.extensions.connection):
    """psycopg2's connection, with every cursor hooked (see the module doc).

    `_hh_lock` is held from the decision to the end of the statement it was
    made for. `_hh_thread` is the thread that opened the current
    (non-autocommit) transaction; another thread's statement inside it raises
    PrincipalChanged in bound mode."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._hh_lock = threading.RLock()
        self._hh_txn = _UNBOUND
        self._hh_thread = None

    def cursor(self, *args, **kwargs):
        if len(args) > 4:
            raise TypeError("cursor() takes at most 4 positional arguments")
        kw = dict(zip(("name", "cursor_factory", "scrollable", "withhold"), args))
        for k, v in kwargs.items():
            if k in kw:
                raise TypeError(f"cursor() got multiple values for {k!r}")
            kw[k] = v
        if kw.get("withhold"):
            raise ValueError("WITH HOLD cursors outlive their transaction's binding; refused (HUD-438)")
        factory = kw.get("cursor_factory") or self.cursor_factory or psycopg2.extensions.cursor
        kw["cursor_factory"] = hooked(factory)
        return super().cursor(**kw)


def discard(conn) -> None:
    """DISCARD ALL on an idle connection: session settings, temp tables, held
    cursors, prepared statements and session advisory locks a caller left
    behind (finding 2). Needs autocommit for the one statement: DISCARD ALL
    can't run inside a transaction block."""
    was = conn.autocommit
    try:
        conn.autocommit = True
        cur = conn.cursor()
        try:
            cur.execute("DISCARD ALL")
        finally:
            cur.close()
    finally:
        conn.autocommit = was
    if isinstance(conn, HHConnection):
        conn._hh_txn = _UNBOUND
        conn._hh_thread = None


# ── Bulk loads ─────────────────────────────────────────────────────────────

_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def current_mode() -> str:
    """'shadow' (the owner's connection, nothing bound) or 'bound'."""
    return _config["mode"]


def bulk_copy(cur, table: str, columns, file, null: str = "\\N") -> None:
    """COPY into a policed table. As the owner, COPY as it always was; bound
    to a role, COPY FROM is refused under RLS, so through copy_via_temp."""
    if _config["mode"] == "bound":
        copy_via_temp(cur, table, list(columns), file)
    else:
        cur.copy_from(file, table, columns=list(columns), null=null)


def indexes_may_be_juggled() -> bool:
    """Whether a load may drop and rebuild indexes (only the table's owner can)."""
    return _config["mode"] != "bound"


def copy_via_temp(cur, table: str, columns, file) -> int:
    """COPY into a policed table. COPY FROM is refused on a table with RLS
    (finding 3), so the rows go into a temp table that dies at commit and then
    through INSERT … SELECT, which applies the policy's WITH CHECK. Returns the
    number of rows inserted. `cur` must be in a transaction (not autocommit)."""
    if not _IDENT.match(table) or not columns or not all(_IDENT.match(c) for c in columns):
        raise ValueError("copy_via_temp takes plain lowercase identifiers")
    staging = f"_hh_copy_{table}"[:63]
    cols = ", ".join(columns)
    # Only the listed columns, their types and nothing else: no constraints
    # or defaults, so an unlisted NOT NULL id can't refuse a staged row.
    cur.execute(f"CREATE TEMP TABLE IF NOT EXISTS {staging} ON COMMIT DROP AS "
                f"SELECT {cols} FROM public.{table} WITH NO DATA")
    cur.execute(f"TRUNCATE {staging}")
    cur.copy_expert(f"COPY {staging} ({cols}) FROM STDIN", file)
    cur.execute(f"INSERT INTO public.{table} ({cols}) SELECT {cols} FROM {staging}")
    n = cur.rowcount
    cur.execute(f"TRUNCATE {staging}")
    return n
