"""Per-person Postgres roles for SQL that somebody else wrote.

`run_sql_query` takes SQL from the caller (or from a model acting for them).
It used to be scoped by rewriting the query text: find each table name, swap
in a subquery filtered to the caller. Text can't be made safe that way —
`query_to_xml('select * from variants', …)` hides a table inside a string,
`WITH variants AS (SELECT * FROM variants)` shadows one, and the app's own
connection is a superuser, so whatever slipped past read every person's rows,
the token tables, and files on the database server (tenancy audit, Oct 2026).

So the database enforces it instead:

- Each person gets a login role `hh_reader_<user_id>`: not a superuser, a
  member of `hh_readers` and nothing else. Their SQL runs on a connection
  that logs in AS that role, so `session_user` names them and nothing inside
  a query can change it (SET ROLE needs membership they don't have).
- Owned tables get row-level security with a policy for `hh_readers`:
  `user_id = hh_reader_id()`, where `hh_reader_id()` reads the id out of
  `session_user`. Parent-owned tables go through their parent's owner.
- Shared reference tables are granted plainly. Nothing else is granted, so
  the credential tables, materialized views and anything new are simply not
  readable — the failure mode is "permission denied", not a leak.

The app keeps connecting as before. Its role owns every table, and an owner
bypasses RLS (nothing here uses FORCE), so enabling it changes nothing for
the app. That role is NOT a superuser (since Oct 2026): it holds CREATEROLE
to manage these readers and ADMIN over hh_readers, nothing more. Policies and grants live on the tables, so the
annotation pipelines can still DROP and rebuild a shared table — it comes back
without its grant, and `ensure` puts it back the next time a query is refused.

Upkeep alters only what differs from the wanted state (HUD-91). Rewriting
every policy on each process's first query needed ACCESS EXCLUSIVE on every
owned table, so one idle transaction anywhere failed every query. Now a
correct catalog takes no table lock; when upkeep can't get one, the query
runs on the policies that are there if they are right, and is refused if
they are not.

What "right" means (HUD-94): every policed table is owned by the app's role,
has RLS on and exactly one permissive SELECT policy — ours — whatever roles
another would name; readers hold SELECT through hh_readers on the listed
tables and no other privilege anywhere; hh_reader_id() and hh_topic_shown()
are the SQL functions defined here (and hh_pref_on(), HUD-140), search_path pinned; and the reader role
is checked before every connection: NOSUPERUSER, NOBYPASSRLS, a member of
hh_readers only. A clean verdict is trusted for RECHECK_S, then read again.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from typing import Optional

logger = logging.getLogger(__name__)

GROUP = "hh_readers"
ROLE_PREFIX = "hh_reader_"
TIMEOUT_MS = 30_000

_lock = threading.Lock()
# fingerprint of the table lists -> monotonic time the catalog was last found
# right for them. Older than RECHECK_S and the next query checks again.
_ensured_schema: dict[str, float] = {}
_ensured_roles: set[int] = set()
# user_id -> monotonic time `read_role` last verified the role clean (HUD-536).
# Trusts a clean verdict for RECHECK_S (matching `_ensured_schema`), cleared by
# `forget_schema()`, by `_ensured_roles.discard(uid)`, or on any check failure.
_role_verified_at: dict[int, float] = {}
# A process that verified the catalog once used to trust it for its whole
# life, so RLS disabled by hand an hour later went unnoticed (HUD-94). Every
# RECHECK_S the next query re-reads the catalog — reads only, no lock — and
# goes through upkeep or refuses like the first query did. Five minutes keeps
# it off the per-query path while bounding how long drift can go unseen.
RECHECK_S = 300.0
# What the last full check found that is worth fixing but doesn't make a
# reader query unsafe on its own (see warnings()).
last_warnings: list[str] = []


def role_name(user_id: int) -> str:
    return f"{ROLE_PREFIX}{int(user_id)}"


def _password(user_id: int) -> str:
    """Derived, never stored. Rotating JWT_SECRET_KEY changes it; `ensure_role`
    sets it again on the first use in each process, so a rotation heals."""
    key = (os.environ.get("JWT_SECRET_KEY") or "").encode()
    if not key:
        raise RuntimeError("JWT_SECRET_KEY is required to derive SQL reader passwords")
    return hmac.new(key, f"sql-reader:{int(user_id)}".encode(), hashlib.sha256).hexdigest()


# Postgres's own defaults for password_encryption = scram-sha-256.
SCRAM_ITERATIONS = 4096
SCRAM_SALT_BYTES = 16


def scram_verifier(password: str, salt: bytes | None = None,
                   iterations: int = SCRAM_ITERATIONS) -> str:
    """The SCRAM-SHA-256 verifier Postgres would store for `password`
    (RFC 5802 / 7677), in pg_authid's format:
    `SCRAM-SHA-256$<iterations>:<salt>$<StoredKey>:<ServerKey>`, base64.

    CREATE/ALTER ROLE … PASSWORD takes a value already in this format and
    stores it as given, whatever password_encryption says. So the reader's
    password itself never reaches the server in a statement — psycopg2
    interpolates parameters client-side, and a failed statement is written
    to the Postgres log whole (HUD-110). Login is unaffected: libpq proves
    knowledge of the password by SCRAM, which never sends it either.

    SASLprep is skipped: it is the identity on printable ASCII, and the only
    passwords this is called with are `_password`'s hex digests. Anything
    else is refused rather than hashed differently from how Postgres would."""
    if not (password and password.isascii() and password.isprintable()):
        raise ValueError("scram_verifier takes printable ASCII only (SASLprep is not implemented)")
    if salt is None:
        salt = os.urandom(SCRAM_SALT_BYTES)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    b64 = lambda b: base64.b64encode(b).decode("ascii")
    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


POLICY = "hh_reader_own_rows"
# The body of public.hh_reader_id(), exactly as it is stored in pg_proc.prosrc.
FUNCTION_BODY = (f" SELECT substring(session_user::text FROM '^{ROLE_PREFIX}([0-9]+)$')::integer ")
# Pinned (HUD-94): without it `substring` and `text` resolve through the
# caller's search_path, and a reader who can create objects could shadow
# them. Pinning also stops Postgres inlining the function, so policies call
# it as a scalar subquery — once per query, not once per row (see OWN_ROWS).
FUNCTION_CONFIG = ["search_path=pg_catalog"]
# hh_reader_id() as read_state reports it when it is as defined:
# (prosrc, provolatile, prosecdef, proconfig, language).
FUNCTION_ROW = (FUNCTION_BODY, "s", False, FUNCTION_CONFIG, "sql")
# The reader's id, evaluated once per query (an InitPlan).
READER_ID = "(SELECT public.hh_reader_id())"
OWN_ROWS = f"user_id = {READER_ID}"
UPKEEP_LOCK_TIMEOUT = "5s"
UPKEEP_BACKOFF_S = 60.0

# What upkeep last failed to change -> monotonic time before which it won't
# try again: one key per policed table, plus "<schema>" (role, functions) and
# "<grants>". Each try can queue an ACCESS EXCLUSIVE lock for up to
# UPKEEP_LOCK_TIMEOUT, which blocks the app's own reads of that table, so a
# held table is tried at most once per UPKEEP_BACKOFF_S per process — and in
# between, a query that needs it fixed is refused without trying (HUD-94).
_backoff: dict[str, float] = {}


# Results a person may choose not to see (HUD-66, backend/services/disclosure.py).
# `hh_topic_shown('apoe')` is true only when the reader's OWN preference row
# says "show". It runs as the reader (not SECURITY DEFINER), under
# user_preferences' own policy, in a read-only transaction, so nobody can flip
# it from a query and nobody else's row counts. A missing row or any other
# value is "not shown"; a missing grant on user_preferences makes the call —
# and so the reader's query — fail with permission denied. Either way closed.
# Its search_path is pinned, so a reader can't shadow user_preferences or
# hh_reader_id() with objects of their own. A gated table's APOE clause is part of
# its one reader policy — and so of the policy's hash — never a second policy.
TOPIC_BODY = (" SELECT COALESCE((SELECT p.value = to_jsonb('show'::text) "
              "FROM public.user_preferences p WHERE p.user_id = public.hh_reader_id() "
              "AND p.key = 'genome.' || topic || '_disclosure'), false) ")
TOPIC_CONFIG = ["search_path=pg_catalog, public"]
TOPIC_ROW = (TOPIC_BODY, "s", False, TOPIC_CONFIG, "sql")
# Tables a person switched on (HUD-140, security G3): `hh_pref_on('glp1.enabled')`
# is true only when the reader's OWN preference row holds exactly JSON true.
# Built like hh_topic_shown — not SECURITY DEFINER, search_path pinned, under
# user_preferences' own policy — and deliberately a separate function, so a
# change to one gate can't loosen the other. A missing row, any other value
# or a failed read hides the table's rows.
PREF_BODY = (" SELECT COALESCE((SELECT p.value = 'true'::jsonb "
             "FROM public.user_preferences p WHERE p.user_id = public.hh_reader_id() "
             "AND p.key = pref), false) ")
PREF_CONFIG = ["search_path=pg_catalog, public"]
PREF_ROW = (PREF_BODY, "s", False, PREF_CONFIG, "sql")
_PREF_KEY_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")
# The only functions of ours a reader may execute, as read_state names them.
ALLOWED_FUNCTIONS = frozenset({"hh_reader_id()", "hh_topic_shown(topic text)", "hh_pref_on(pref text)"})
# A gated table without the columns its condition needs is policed to no rows.
NO_ROWS = f"{OWN_ROWS} AND false"


def gated_using(condition: str, topic: str = "apoe", shown_hidden: Optional[str] = None) -> str:
    """The reader policy for an owned table some of whose rows are a gated
    result: the reader's own rows, minus those rows while not shown.

    The call is wrapped in a scalar subquery so Postgres evaluates it once
    per query (an InitPlan). The pinned search_path stops the function
    being inlined, and called bare it ran once per row: 0.11 s became 4.7 s
    over 2.5M variants."""
    using = (f"{OWN_ROWS} AND "
             f"((SELECT public.hh_topic_shown('{topic}')) OR NOT COALESCE(({condition}), false))")
    if shown_hidden:
        # And, while shown, the rows that are for hiding readers only
        # (HUD-109: APOE-excluded scores), so nobody reads both versions.
        using += (f" AND (NOT (SELECT public.hh_topic_shown('{topic}')) "
                  f"OR NOT COALESCE(({shown_hidden}), false))")
    return using


def pref_using(key: str) -> str:
    """The reader policy for an owned table shown only while the person has
    switched it on: their own rows, and none at all while the preference
    isn't exactly true (HUD-140, G3). A scalar subquery, so once per query."""
    if not _PREF_KEY_RE.match(key or ""):
        raise ValueError("preference keys are lowercase words joined by dots")
    return f"{OWN_ROWS} AND (SELECT public.hh_pref_on('{key}'))"


class ReaderSchemaUnsafe(RuntimeError):
    """Row-level security is not in the state reader queries rely on, and it
    could not be put right. The query is refused rather than run without it."""


def _using(table: str, parent: tuple[str, str] | None = None,
           using: str | None = None) -> str:
    if using is not None:
        return using
    if parent:
        parent_table, key = parent
        return (f"{key} IN (SELECT id FROM public.{parent_table} "
                f"WHERE {OWN_ROWS})")
    return OWN_ROWS


def policy_sql(table: str, parent: tuple[str, str] | None = None,
               using: str | None = None) -> list[str]:
    """The statements that put one table behind the reader policy: its own
    owner, its parent's owner, or an explicit condition."""
    return [
        f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY",
        f"DROP POLICY IF EXISTS {POLICY} ON public.{table}",
        f"CREATE POLICY {POLICY} ON public.{table} FOR SELECT "
        f"TO {GROUP} USING ({_using(table, parent, using)})",
        f"GRANT SELECT ON public.{table} TO {GROUP}",
    ]


def policy_marker(using: str, qual: str) -> str:
    """What the policy's comment says once upkeep has created it: a hash of the
    USING text it was created from and of the expression Postgres stored.

    Postgres keeps a deparsed qual (`(user_id = hh_reader_id())`), not the
    text it was given, so the two can't be compared directly. The marker ties
    them together: a policy counts as correct only when it was made from
    today's USING text and its stored qual has not changed since. A policy
    with no marker (made by older code, or by hand) is treated as wrong."""
    h = lambda t: hashlib.sha256(t.encode()).hexdigest()[:16]
    return f"{POLICY} v1 using={h(using)} qual={h(qual)}"


# ── What is there ──────────────────────────────────────────────────────────

# Who counts as "a reader" in a grant: the group, any one person's role, and
# PUBLIC (which every reader is a member of).
_READER_GRANTEE = (
    "(x.grantee = 0 OR pg_get_userbyid(x.grantee) = %s OR pg_get_userbyid(x.grantee) ~ %s)")
_GRANTEE_NAME = "CASE WHEN x.grantee = 0 THEN 'public' ELSE pg_get_userbyid(x.grantee)::text END"
_READER_ROLE_RE = f"^{ROLE_PREFIX}[0-9]+$"


def read_state(cur, owned_names, gated_names=(), pref_names=()) -> dict:
    """Catalog reads only; no relation is altered. Returns
    {"group": bool, "me": the connected (app) role,
     "function": (prosrc, volatile, secdef, config, language) | None,
     "tables": {relname: {kind, has_owner, rls, force, granted, owner}},
     "policies": {relname: [{name, permissive, cmd, roles, qual, comment}]},
     "reader_grants": [(schema, relation, column | None, grantee, privilege)]
                      for every privilege PUBLIC, hh_readers or a reader holds
                      on a relation or column outside the system schemas,
     "schema_create": [grantees among those holding CREATE on schema public],
     "reader_functions": [(schema, "name(args)", security definer?,
                           an extension's?, "grantees")] — see the query,
     "topic_function": (prosrc, volatile, secdef, config, language) | None,
     "pref_function": the same for hh_pref_on, read only when pref_names,
     "columns": {relname: {column, ...}} for the gated tables}"""
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (GROUP,))
    group = bool(cur.fetchone())
    cur.execute("SELECT current_user")
    me = cur.fetchone()[0]
    # The owner: whoever owns the migrations table. From HUD-438 (c) the app
    # connects as hh_app, which owns nothing, so "owned by the connected
    # role" stops being the test of "owned by the owner".
    cur.execute("SELECT pg_get_userbyid(c.relowner)::text FROM pg_class c "
                "WHERE c.relnamespace = 'public'::regnamespace AND c.relname = 'schema_migrations'")
    row = cur.fetchone()
    owner_role = row[0] if row else me

    def function(name, nargs):
        cur.execute(
            "SELECT p.prosrc, p.provolatile, p.prosecdef, p.proconfig, l.lanname FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "JOIN pg_language l ON l.oid = p.prolang "
            "WHERE n.nspname = 'public' AND p.proname = %s AND p.pronargs = %s", (name, nargs))
        row = cur.fetchone()
        return tuple(row) if row else None

    fn = function("hh_reader_id", 0)
    # Plain tables only are ever policed or granted: RLS can't be enabled on a
    # materialized view, and a grant on one would hand over every person's rows.
    cur.execute(
        "SELECT c.relname, c.relkind, "
        "EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid "
        "        AND a.attname = 'user_id' AND NOT a.attisdropped) AS has_owner, "
        "c.relrowsecurity, c.relforcerowsecurity, "
        "EXISTS (SELECT 1 FROM aclexplode(c.relacl) x JOIN pg_roles r ON r.oid = x.grantee "
        "        WHERE r.rolname = %s AND x.privilege_type = 'SELECT') AS granted, "
        "pg_get_userbyid(c.relowner)::text AS owner "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'm', 'v')",
        (GROUP,),
    )
    tables = {r[0]: {"kind": r[1], "has_owner": bool(r[2]), "rls": bool(r[3]),
                     "force": bool(r[4]), "granted": bool(r[5]), "owner": r[6]}
              for r in cur.fetchall()}
    cur.execute(
        "SELECT c.relname, p.polname, p.polpermissive, p.polcmd, "
        "ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_get_userbyid(r)::text END "
        "      FROM unnest(p.polroles) r) AS roles, "
        "pg_get_expr(p.polqual, p.polrelid) AS qual, "
        "obj_description(p.oid, 'pg_policy') AS comment, "
        "pg_get_expr(p.polwithcheck, p.polrelid) AS withcheck "
        "FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = ANY(%s)",
        (sorted(owned_names),),
    )
    policies: dict = {}
    for r in cur.fetchall():
        policies.setdefault(r[0], []).append(
            {"name": r[1], "permissive": bool(r[2]), "cmd": r[3],
             "roles": tuple(sorted(r[4] or ())), "qual": r[5], "comment": r[6], "withcheck": r[7]})
    # Every privilege a reader holds on anything, table- and column-level, in
    # every schema but the system ones (a user can't create a pg_* schema).
    # Sequences, views and foreign tables included: anything outside the lists
    # is a door upkeep didn't open (HUD-94).
    cur.execute(
        f"SELECT n.nspname, c.relname, NULL::text, {_GRANTEE_NAME}, x.privilege_type "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN LATERAL aclexplode(c.relacl) x "
        f"WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND {_READER_GRANTEE} "
        "UNION ALL "
        f"SELECT n.nspname, c.relname, a.attname::text, {_GRANTEE_NAME}, x.privilege_type "
        "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN LATERAL aclexplode(a.attacl) x "
        "WHERE a.attacl IS NOT NULL AND NOT a.attisdropped "
        f"AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND {_READER_GRANTEE}",
        (GROUP, _READER_ROLE_RE, GROUP, _READER_ROLE_RE),
    )
    reader_grants = [tuple(r) for r in cur.fetchall()]
    cur.execute(
        f"SELECT {_GRANTEE_NAME} FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) x "
        f"WHERE n.nspname = 'public' AND x.privilege_type = 'CREATE' AND {_READER_GRANTEE}",
        (GROUP, _READER_ROLE_RE),
    )
    schema_create = sorted(r[0] for r in cur.fetchall())
    # Functions a reader can EXECUTE that might not be ours or Postgres's
    # (HUD-94). A function with no ACL is executable by PUBLIC. Listed: any
    # SECURITY DEFINER one, wherever it lives; anything outside the system
    # schemas; and a system function whose EXECUTE for readers isn't the
    # one Postgres shipped (`GRANT EXECUTE ON FUNCTION pg_read_file … TO
    # PUBLIC`). Extension members are marked; problems() decides.
    cur.execute(
        "SELECT n.nspname, p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', "
        "p.prosecdef, EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass "
        "                     AND d.objid = p.oid AND d.deptype = 'e'), "
        f"string_agg(DISTINCT {_GRANTEE_NAME}, ', ') "
        "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "CROSS JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) x "
        f"WHERE x.privilege_type = 'EXECUTE' AND {_READER_GRANTEE} AND ("
        "  p.prosecdef"
        "  OR (n.nspname !~ '^pg_' AND n.nspname <> 'information_schema')"
        "  OR (p.proacl IS NOT NULL AND NOT EXISTS ("
        "      SELECT 1 FROM aclexplode(COALESCE("
        "          (SELECT ip.initprivs FROM pg_init_privs ip WHERE ip.objoid = p.oid "
        "           AND ip.classoid = 'pg_proc'::regclass AND ip.objsubid = 0), "
        "          acldefault('f', p.proowner))) y "
        "      WHERE y.grantee = x.grantee AND y.privilege_type = 'EXECUTE'))) "
        "GROUP BY 1, 2, 3, 4",
        (GROUP, _READER_ROLE_RE),
    )
    reader_functions = [tuple(r) for r in cur.fetchall()]
    topic_fn, columns = None, {}
    if gated_names:
        topic_fn = function("hh_topic_shown", 1)
        cur.execute("SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = ANY(%s)", (sorted(gated_names),))
        for t, c in cur.fetchall():
            columns.setdefault(t, set()).add(c)
    pref_fn = function("hh_pref_on", 1) if pref_names else None
    return {"group": group, "me": me, "function": fn,
            "tables": tables, "policies": policies, "owner_role": owner_role,
            "reader_grants": reader_grants, "schema_create": schema_create,
            "reader_functions": reader_functions,
            "topic_function": topic_fn, "pref_function": pref_fn, "columns": columns}


# ── What should be there ───────────────────────────────────────────────────

def desired(state: dict, owned: set[str], parent_owned: dict, shared: set[str],
            carried: dict, gated: dict | None = None,
            pref_gated: dict | None = None) -> tuple[dict, set[str]]:
    """({table: USING} for every table that must sit behind the reader policy,
    {tables granted plainly}). Same selection as always: plain tables only,
    owned ones only with a user_id column, parent-owned only when the parent
    is a plain table too."""
    present = state["tables"]
    plain = lambda t: present.get(t, {}).get("kind") in ("r", "p")
    # The app's own audiences' policies these lists imply (HUD-438, app_rls),
    # recorded on the state so problems() can accept exactly those and
    # nothing else beside the reader policy.
    from . import app_rls
    state["foreign"] = app_rls.desired(
        {n: {"kind": t.get("kind"), "has_user_id": t.get("has_owner")} for n, t in present.items()},
        owned=set(owned), parent_owned=dict(parent_owned), shared=set(shared), carried=dict(carried or {}),
    ).policies
    policed: dict = {}
    gated = gated or {}
    pref_gated = pref_gated or {}
    for table in sorted(owned):
        if plain(table) and present[table]["has_owner"]:
            if table in pref_gated:
                policed[table] = pref_using(pref_gated[table])
            elif table in gated:
                condition, needed, *shown = gated[table]
                have = state.get("columns", {}).get(table, set())
                if set(needed) <= have:
                    policed[table] = gated_using(condition, shown_hidden=shown[0] if shown else None)
                else:
                    # Fail closed: no rows at all, rather than unfiltered.
                    logger.error("sql_reader: %s lacks %s; its reader policy shows no rows",
                                 table, sorted(set(needed) - have))
                    policed[table] = NO_ROWS
            else:
                policed[table] = _using(table)
    for table, (parent, key) in sorted(parent_owned.items()):
        if plain(table) and plain(parent):
            policed[table] = _using(table, (parent, key))
    for table, using in sorted(carried.items()):
        if plain(table):
            policed[table] = _using(table, using=using)
    # Tables only. A view or materialized view runs as its owner — the app's
    # role, which owns the tables and so bypasses RLS — so a grant on one
    # would read past every policy above.
    granted = {t for t in shared if plain(t)}
    return policed, granted


def _function_ok(fn, row) -> bool:
    """A function as read_state reports it, against the row wanted: body,
    STABLE, not SECURITY DEFINER, its pinned settings, and its language."""
    if not fn or len(fn) < 5:
        return False
    return ((fn[0] or "").strip() == row[0].strip() and fn[1] == row[1] and bool(fn[2]) == row[2]
            and list(fn[3] or []) == list(row[3]) and fn[4] == row[4])


def problems(state: dict, policed: dict, granted: set[str]) -> dict:
    """{table or "<schema>": [reasons]} for everything that keeps reader
    queries from being safely filtered. Empty means safe to run a query.
    `policed` and `granted` are desired()'s: the only relations a reader may
    hold anything on, and then only SELECT through hh_readers.

    A missing GRANT is not here: without it the reader gets "permission
    denied", which is already closed, and the query path re-applies grants."""
    out: dict = {}
    if not state["group"]:
        out.setdefault("<schema>", []).append(f"role {GROUP} missing")
    if not _function_ok(state["function"], FUNCTION_ROW):
        out.setdefault("<schema>", []).append("hh_reader_id() missing or not as defined")
    if any("hh_topic_shown" in u for u in policed.values()):
        if not _function_ok(state.get("topic_function"), TOPIC_ROW):
            out.setdefault("<schema>", []).append("hh_topic_shown() missing or not as defined")
    if any("hh_pref_on" in u for u in policed.values()):
        if not _function_ok(state.get("pref_function"), PREF_ROW):
            out.setdefault("<schema>", []).append("hh_pref_on() missing or not as defined")
    me = state.get("owner_role") or state.get("me")
    foreign = state.get("foreign", {})
    from . import app_rls
    for table, using in policed.items():
        t = state["tables"][table]
        why = []
        if not t["rls"]:
            why.append("row-level security off")
        if t["force"]:
            why.append("FORCE row-level security set")
        # The owner must own it: upkeep can only repair what it owns, and any
        # other owner bypasses RLS on it (HUD-94). The owner, not whoever is
        # connected: from HUD-438 (c) that is hh_app, which owns nothing.
        if not me or t.get("owner") != me:
            why.append(f"owned by {t.get('owner')}, not {me}")
        pols = state["policies"].get(table, [])
        ours = [p for p in pols if p["name"] == POLICY]
        if not ours:
            why.append("no reader policy")
        else:
            p = ours[0]
            if not (p["permissive"] and p["cmd"] == "r" and p["roles"] == (GROUP,)
                    and p["qual"] and p["comment"] == policy_marker(using, p["qual"])):
                why.append("reader policy differs from the one wanted")
        # Permissive policies OR together, so any other one that can apply to
        # a SELECT widens what somebody sees — whoever it names: one person's
        # role (hh_reader_5) is as much a reader as the group (HUD-94).
        # Upkeep doesn't drop what it didn't make; it refuses until someone
        # looks. Restrictive policies only narrow, and other commands don't
        # filter a SELECT.
        # The one exception: the app's own audiences' policies (HUD-438),
        # each accepted only when it is exactly what app_rls wants on this
        # table: name, permissive, command, its one role (never a reader's)
        # and a marker over today's USING and WITH CHECK.
        for p in pols:
            if p["name"] != POLICY and p["permissive"] and p["cmd"] in ("r", "*"):
                if app_rls.matches(foreign.get(table, {}).get(p["name"]), p):
                    continue
                # One of the app's own, out of date (upkeep hit a lock, or a
                # deploy changed it) and naming only the app's roles: it can't
                # apply to a reader, since readers are members of hh_readers
                # alone (role_problems refuses anything else). Not a reason to
                # refuse; upkeep repairs it.
                if p["name"] in app_rls.AUDIENCE and p["roles"] and set(p["roles"]) <= set(app_rls.RUNTIME_ROLES):
                    continue
                why.append(f"another permissive policy {p['name']} "
                           f"({', '.join(p['roles']) or 'no roles'})")
        if why:
            out[table] = why
    # Readers hold SELECT through hh_readers on the listed tables and nothing
    # else, anywhere: no other privilege (TRUNCATE ignores RLS), no grant to
    # PUBLIC or to one person's role, no column grant, no unlisted relation.
    wanted = set(policed) | set(granted)
    for schema, rel, column, grantee, privilege in state["reader_grants"]:
        if (schema == "public" and rel in wanted and column is None
                and grantee == GROUP and privilege == "SELECT"):
            continue
        where = rel if schema == "public" else f"{schema}.{rel}"
        out.setdefault(where, []).append(
            f"{privilege} granted to {grantee}" + (f" on column {column}" if column else "")
            + ("" if schema == "public" and rel in wanted else " outside the reader lists"))
    # Functions (HUD-94). A reader may execute Postgres's own (as shipped),
    # an installed extension's (pg_trgm), and ours; nothing SECURITY DEFINER
    # at all, since that runs as its owner, past every policy.
    for schema, sig, secdef, extension, grantees in state["reader_functions"]:
        where = f"{schema}.{sig}"
        if secdef:
            out.setdefault(where, []).append(f"SECURITY DEFINER and executable by {grantees}")
        elif schema in ("pg_catalog", "information_schema"):
            out.setdefault(where, []).append(f"EXECUTE granted to {grantees} beyond Postgres's default")
        elif not extension and not (schema == "public" and sig in ALLOWED_FUNCTIONS):
            out.setdefault(where, []).append(
                f"executable by {grantees}, and not one of {', '.join(sorted(ALLOWED_FUNCTIONS))} "
                "or an extension's")
    return out


def warnings(state: dict) -> list[str]:
    """Worth fixing, but not a reason to refuse: reader transactions are
    read-only by default, and the functions policies call have pinned search
    paths, so CREATE on schema public can't turn into a wider read today."""
    out = []
    if state.get("schema_create"):
        out.append(f"CREATE on schema public held by {', '.join(state['schema_create'])} "
                   "(see docs/plans/hud-94-revoke-create.md)")
    return out


def plan(state: dict, policed: dict, granted: set[str]) -> dict:
    """What upkeep would change: {"group": bool, "function": bool,
    "policies": {table: (ENABLE?, NO FORCE?, recreate policy?)}, "grants": [tables]}.
    Only tables that differ appear; an empty plan takes no lock at all."""
    bad = problems(state, policed, granted)
    schema = bad.get("<schema>", [])
    pol = {}
    for table, using in policed.items():
        if table not in bad:
            continue
        t = state["tables"][table]
        ours = [p for p in state["policies"].get(table, []) if p["name"] == POLICY]
        p = ours[0] if ours else None
        recreate = not (p and p["permissive"] and p["cmd"] == "r" and p["roles"] == (GROUP,)
                        and p["qual"] and p["comment"] == policy_marker(using, p["qual"]))
        enable, noforce = not t["rls"], t["force"]
        if enable or noforce or recreate:
            pol[table] = (enable, noforce, recreate)
    grants = sorted(t for t in set(policed) | granted if not state["tables"][t]["granted"])
    return {"group": not state["group"],
            "function": any("hh_reader_id()" in r for r in schema),
            "topic_function": any("hh_topic_shown()" in r for r in schema),
            "pref_function": any("hh_pref_on()" in r for r in schema),
            "policies": pol, "grants": grants}


def _empty(p: dict) -> bool:
    return not (p["group"] or p["function"] or p.get("topic_function") or p.get("pref_function")
                or p["policies"] or p["grants"])


def _apply_schema(cur, p: dict) -> None:
    """Role, function and grants: none of these lock a table exclusively."""
    if p["group"]:
        cur.execute(f"CREATE ROLE {GROUP} NOLOGIN")
    if p["function"]:
        cur.execute("CREATE OR REPLACE FUNCTION public.hh_reader_id() RETURNS integer "
                    "LANGUAGE sql STABLE SET search_path = pg_catalog "
                    f"AS $${FUNCTION_BODY}$$")
    if p.get("topic_function"):
        # Before any policy that calls it.
        cur.execute("CREATE OR REPLACE FUNCTION public.hh_topic_shown(topic text) RETURNS boolean "
                    "LANGUAGE sql STABLE SET search_path = pg_catalog, public "
                    f"AS $${TOPIC_BODY}$$")
    if p.get("pref_function"):
        cur.execute("CREATE OR REPLACE FUNCTION public.hh_pref_on(pref text) RETURNS boolean "
                    "LANGUAGE sql STABLE SET search_path = pg_catalog, public "
                    f"AS $${PREF_BODY}$$")


def _apply_table(cur, table: str, change: tuple, using: str) -> None:
    """One table's RLS flag and policy. Takes ACCESS EXCLUSIVE on this table
    only, and runs in its own transaction, so the table changes all at once
    and one that can't be locked doesn't undo the others."""
    enable, noforce, recreate = change
    if enable:
        cur.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    if noforce:
        cur.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
    if recreate:
        cur.execute(f"DROP POLICY IF EXISTS {POLICY} ON public.{table}")
        cur.execute(f"CREATE POLICY {POLICY} ON public.{table} FOR SELECT "
                    f"TO {GROUP} USING ({using})")
        cur.execute("SELECT pg_get_expr(p.polqual, p.polrelid) FROM pg_policy p "
                    "WHERE p.polrelid = %s::regclass AND p.polname = %s",
                    (f"public.{table}", POLICY))
        qual = cur.fetchone()[0]
        cur.execute(f"COMMENT ON POLICY {POLICY} ON public.{table} IS %s",
                    (policy_marker(using, qual),))


def ensure_schema(conn, owned: set[str], parent_owned: dict, shared: set[str],
                  carried: dict | None = None, gated: dict | None = None,
                  pref_gated: dict | None = None) -> None:
    """Make sure reader queries are filtered, changing only what differs.

    Returns when it is safe to run a reader query; raises ReaderSchemaUnsafe
    (or whatever the catalog read raised) when it is not, so the caller's
    query fails closed.

    1. Read the catalog. If every policy, RLS flag and grant is already what
       it should be, nothing is altered and no table lock is taken — the
       normal case after the first run, and what keeps an open transaction
       elsewhere from blocking every query (HUD-91).
    2. Otherwise, under an advisory lock and a short lock_timeout, alter only
       the tables that differ.
    3. A table whose lock can't be had is skipped and the rest carry on;
       it isn't tried again for UPKEEP_BACKOFF_S, unsafe or not, so queries
       don't each queue an ACCESS EXCLUSIVE behind it (HUD-94). Then read
       again: if the policies are in place the query goes ahead on them; if
       they are not, refuse.
    4. A process trusts a clean result for RECHECK_S, then reads the
       catalog again on the next query, so drift after startup (RLS turned
       off by hand, a stray policy or grant) is noticed within minutes.
    `conn` must be the app's (privileged) connection."""
    global last_warnings
    carried = carried or {}
    # `gated` (HUD-66): {owned table: (condition, required columns)}; those
    # tables' policies hide the condition's rows unless hh_topic_shown().
    gated = {t: v for t, v in (gated or {}).items() if t in owned}
    # `pref_gated` (HUD-140): {owned table: preference key}; those tables'
    # policies show no rows unless hh_pref_on(key).
    pref_gated = {t: k for t, k in (pref_gated or {}).items() if t in owned}
    fingerprint = hashlib.sha256(repr((sorted(owned), sorted(parent_owned.items()),
                                       sorted(shared), sorted(carried.items()),
                                       sorted((t, c, tuple(n), tuple(x)) for t, (c, n, *x) in gated.items()),
                                       sorted(pref_gated.items()))).encode()).hexdigest()
    with _lock:
        verified = _ensured_schema.get(fingerprint)
    if verified is not None and time.monotonic() - verified < RECHECK_S:
        return
    names = set(owned) | set(parent_owned) | set(carried)
    cur = conn.cursor()

    def look():
        cur.execute(f"SET LOCAL lock_timeout = '{UPKEEP_LOCK_TIMEOUT}'")
        state = read_state(cur, names, sorted(gated), sorted(pref_gated))
        policed, granted = desired(state, owned, parent_owned, shared, carried, gated, pref_gated)
        return state, policed, granted

    state, policed, granted = look()
    todo = plan(state, policed, granted)
    conn.commit()

    upkeep_errors: list = []

    def due(key):
        with _lock:
            return _backoff.get(key, 0.0) <= time.monotonic()

    # An app-audience policy (HUD-438) that isn't today's makes problems()
    # refuse reader queries on its table. App upkeep runs at startup; if it
    # hit a lock there, nothing would fix it until a restart (QA a2a). So the
    # reader path repairs exactly those tables, through app_rls, under the
    # same backoff as its own.
    from . import app_rls
    stale = [t for t in app_rls.stale_on(state["policies"], state.get("foreign", {}), policed)
             if due(f"<app:{t}>")]
    app_attempted = False
    if stale:
        app_attempted = True
        logger.info("sql_reader: repairing the app's policy on %s", ", ".join(stale))
        try:
            r = app_rls.ensure(conn, {"owned": owned, "parent_owned": parent_owned, "shared": shared,
                                      "carried": carried}, only=stale)
            for t in stale:
                if t in r["failed"]:
                    upkeep_errors.append((f"<app:{t}>", RuntimeError(r["failed"][t])))
                    with _lock:
                        _backoff[f"<app:{t}>"] = time.monotonic() + UPKEEP_BACKOFF_S
                else:
                    with _lock:
                        _backoff.pop(f"<app:{t}>", None)
        except Exception as e:
            upkeep_errors.append(("<app>", e))
            try:
                conn.rollback()
            except Exception:
                pass

    def done(key):
        with _lock:
            _backoff.pop(key, None)

    def failed(key, e):
        upkeep_errors.append((key, e))
        with _lock:
            _backoff[key] = time.monotonic() + UPKEEP_BACKOFF_S
        try:
            conn.rollback()
        except Exception:
            pass

    def begin():
        # Don't queue behind a long import, and re-read under the advisory
        # lock: another process may have just done this.
        cur.execute(f"SET LOCAL lock_timeout = '{UPKEEP_LOCK_TIMEOUT}'")
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('hh_reader_schema'))")
        st = read_state(cur, names, sorted(gated), sorted(pref_gated))
        pol, gr = desired(st, owned, parent_owned, shared, carried, gated, pref_gated)
        return st, pol, gr, plan(st, pol, gr)

    # Each piece in its own transaction and its own try: a table that can't
    # be locked is skipped (and backed off), never the tables after it.
    attempted = False
    if (todo["group"] or todo["function"] or todo.get("topic_function")
            or todo.get("pref_function")) and due("<schema>"):
        attempted = True
        try:
            _, _, _, fresh = begin()
            _apply_schema(cur, fresh)
            conn.commit()
            done("<schema>")
        except Exception as e:
            failed("<schema>", e)
    tables = [t for t in sorted(todo["policies"]) if due(t)]
    if tables:
        logger.info("sql_reader: updating reader policy on %s", ", ".join(tables))
    for table in tables:
        attempted = True
        try:
            _, pol, _, fresh = begin()
            if table in fresh["policies"]:
                _apply_table(cur, table, fresh["policies"][table], pol[table])
            conn.commit()
            done(table)
        except Exception as e:
            failed(table, e)
    # Grants last: a table is only ever granted once its policy is in.
    if todo["grants"] and due("<grants>"):
        attempted = True
        try:
            st, pol, gr, fresh = begin()
            unfiltered = problems(st, pol, gr)
            for table in fresh["grants"]:
                if table not in unfiltered:
                    cur.execute(f"GRANT SELECT ON public.{table} TO {GROUP}")
            conn.commit()
            done("<grants>")
        except Exception as e:
            failed("<grants>", e)
    if attempted or app_attempted:
        # Whatever happened, decide on what is there now.
        state, policed, granted = look()
        todo = plan(state, policed, granted)
        conn.commit()
    upkeep_error = upkeep_errors[0][1] if upkeep_errors else None

    last_warnings = warnings(state)
    for w in last_warnings:
        logger.warning("sql_reader: %s", w)
    bad = problems(state, policed, granted)
    with _lock:
        waiting = sorted(k for k, until in _backoff.items() if until > time.monotonic())
    if bad:
        detail = "; ".join(f"{t}: {', '.join(r)}" for t, r in sorted(bad.items()))
        logger.error("sql_reader: refusing reader queries — %s%s%s", detail,
                     "".join(f" (upkeep of {k} failed: {e})" for k, e in upkeep_errors),
                     f" (next try at {', '.join(waiting)} after the backoff)" if waiting else "")
        raise ReaderSchemaUnsafe(
            "Reader policies are not in place"
            + (" and could not be updated just now" if upkeep_errors or waiting else "")
            + "; the query was not run.") from upkeep_error
    if upkeep_error is not None or waiting:
        # Policies are right; only a grant or similar is outstanding. Run on
        # what is there, and try again after the backoff.
        logger.warning("sql_reader: upkeep deferred (%s); policies already in place",
                       upkeep_error or ", ".join(waiting))
        return
    if _empty(todo):
        with _lock:
            _ensured_schema[fingerprint] = time.monotonic()


def forget_schema() -> None:
    """Make the next query re-check grants (a shared table was rebuilt), re-verify
    reader roles, and let upkeep try everything again at once."""
    with _lock:
        _ensured_schema.clear()
        _role_verified_at.clear()
        _backoff.clear()


_ROLE_FLAGS = (("rolsuper", "SUPERUSER"), ("rolbypassrls", "BYPASSRLS"),
               ("rolcreaterole", "CREATEROLE"), ("rolcreatedb", "CREATEDB"),
               ("rolreplication", "REPLICATION"))


def read_role(cur, role: str) -> dict:
    """{"exists": bool, "flags": [attributes the role holds that a reader
    must not], "groups": {every role it is a member of, directly or through
    another: [those attributes that one holds]}}. One catalog query."""
    cols = ", ".join(f"r.{c}" for c, _ in _ROLE_FLAGS)
    cur.execute(
        "WITH RECURSIVE up(oid) AS ("
        " SELECT m.roleid FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member"
        " WHERE r.rolname = %s"
        " UNION SELECT m.roleid FROM pg_auth_members m JOIN up ON m.member = up.oid) "
        f"SELECT r.rolname::text, r.rolname = %s, {cols} FROM pg_roles r "
        "WHERE r.rolname = %s OR r.oid IN (SELECT oid FROM up)",
        (role, role, role),
    )
    out = {"exists": False, "flags": [], "groups": {}}
    for row in cur.fetchall():
        held = [name for (_, name), on in zip(_ROLE_FLAGS, row[2:]) if on]
        if row[1]:
            out["exists"], out["flags"] = True, held
        else:
            out["groups"][row[0]] = held
    return out


def role_problems(info: dict, role: str) -> list[str]:
    """Why `role` is not safe to log in as. A reader is NOSUPERUSER and
    NOBYPASSRLS (either one reads past every policy), and a member of
    hh_readers and nothing else — not directly, not through hh_readers —
    because a membership brings that role's grants, and SET ROLE to it its
    attributes too (HUD-94)."""
    if not info["exists"]:
        return [f"{role} missing"]
    out = []
    if info["flags"]:
        out.append(f"{role} has {', '.join(info['flags'])}")
    other = sorted(set(info["groups"]) - {GROUP})
    if other:
        out.append(f"{role} is a member of {', '.join(other)}")
    if GROUP not in info["groups"]:
        out.append(f"{role} is not a member of {GROUP}")
    for g, held in sorted(info["groups"].items()):
        if held:
            out.append(f"{g} has {', '.join(held)}")
    return out


def ensure_role(conn, user_id: int) -> None:
    """Create or refresh the person's reader role, then confirm it is still
    safe to log in as (HUD-94). A clean verdict is trusted for RECHECK_S
    (matching `ensure_schema`, HUD-536) and re-checked immediately whenever
    `forget_schema()` is called or `user_id` is removed from `_ensured_roles`.
    Raises ReaderSchemaUnsafe when it isn't and can't be put right, so the
    query is refused."""
    role = role_name(user_id)
    with _lock:
        known = user_id in _ensured_roles
        verified = _role_verified_at.get(user_id)
    if known and verified is not None and time.monotonic() - verified < RECHECK_S:
        return
    cur = conn.cursor()
    if not known:
        # HUD-240: an agent never gets a reader role. Agents have no health
        # data and no SQL tool; a reader for one would be a login nobody
        # should hold. Asked once per process per id: a refused id is never
        # remembered as ensured, so it is asked again every time.
        cur.execute("SELECT kind FROM users WHERE id = %s", (user_id,))
        who = cur.fetchone()
        kind = (who.get("kind") if isinstance(who, dict) else who[0]) if who is not None else None
        if kind not in (None, "person"):
            logger.error("sql_reader: refusing a reader role for non-person user %s", user_id)
            raise ReaderSchemaUnsafe("Agents have no SQL reader; the query was not run.")
    info = read_role(cur, role)
    if not known or info["flags"]:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (role,))
        if info["exists"]:
            if info["flags"]:
                # Reassert, but only when one has drifted: Postgres (16+)
                # refuses an ALTER that so much as names SUPERUSER,
                # REPLICATION, BYPASSRLS or CREATEDB from a role that doesn't
                # hold them, which the app's doesn't since Oct 2026. So this
                # heals only where the app is privileged; elsewhere it fails
                # and the query is refused below.
                try:
                    cur.execute(f"ALTER ROLE {role} WITH NOSUPERUSER NOBYPASSRLS NOCREATEDB "
                                "NOCREATEROLE NOREPLICATION")
                except Exception as e:
                    conn.rollback()
                    with _lock:
                        _ensured_roles.discard(user_id)
                        _role_verified_at.pop(user_id, None)
                    logger.error("sql_reader: refusing reader queries for user %s — %s; "
                                 "could not reassert its attributes: %s",
                                 user_id, "; ".join(role_problems(info, role)), e)
                    raise ReaderSchemaUnsafe(
                        "The reader role is not in the state queries rely on; the query was not run."
                    ) from e
            # Login and the password (re-derived, which is how a
            # JWT_SECRET_KEY rotation heals). Sent as a SCRAM verifier, never
            # the password itself (HUD-110). A fresh salt each time means the
            # stored verifier changes once per process, as the ALTER always did.
            cur.execute(f"ALTER ROLE {role} WITH LOGIN CONNECTION LIMIT 4 PASSWORD %s",
                        (scram_verifier(_password(user_id)),))
        else:
            cur.execute(
                f"CREATE ROLE {role} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                f"NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 4 PASSWORD %s",
                (scram_verifier(_password(user_id)),),
            )
        cur.execute(f"GRANT {GROUP} TO {role}")
        cur.execute(f"ALTER ROLE {role} SET default_transaction_read_only = on")
        cur.execute(f"ALTER ROLE {role} SET statement_timeout = {TIMEOUT_MS}")
        cur.execute(f"ALTER ROLE {role} SET search_path = public")
        conn.commit()
        info = read_role(cur, role)
    conn.commit()
    bad = role_problems(info, role)
    if bad:
        with _lock:
            _ensured_roles.discard(user_id)
            _role_verified_at.pop(user_id, None)
        logger.error("sql_reader: refusing reader queries for user %s — %s", user_id, "; ".join(bad))
        raise ReaderSchemaUnsafe(
            "The reader role is not in the state queries rely on; the query was not run.")
    with _lock:
        _ensured_roles.add(user_id)
        _role_verified_at[user_id] = time.monotonic()


@contextmanager
def reader_connection(database_url: str, user_id: int):
    """A connection that logs in as the person's reader role, read-only."""
    import psycopg2
    import psycopg2.extras
    from psycopg2.extensions import make_dsn, parse_dsn

    dsn = make_dsn(**{**parse_dsn(database_url),
                      "user": role_name(user_id), "password": _password(user_id)})
    conn = psycopg2.connect(dsn, cursor_factory=psycopg2.extras.RealDictCursor,
                            application_name="hh-sql-reader")
    try:
        conn.set_session(readonly=True, autocommit=False)
        yield conn
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()
