"""
Migration 241: the app's runtime roles and its context functions (HUD-438 a1).

The app still connects as the owner after this; nothing here changes what a
query returns. It lays the ground HUD-438's later steps stand on
(docs/design/hud-438-app-rls.md):

  roles      hh_app (requests, MCP, per-person jobs), hh_auth (credential
             lookups before a person is known), hh_ops (registered cross-user
             reasons). NOLOGIN until the flip (c). Not superusers, no
             BYPASSRLS, CREATEROLE, CREATEDB or REPLICATION, NOINHERIT, own
             nothing, members of nothing. Roles are cluster-wide, so one may
             already exist (another database on the cluster made it): it is
             checked, and a wrong one fails the migration rather than being
             trusted. Postgres 16 refuses an ALTER naming SUPERUSER,
             BYPASSRLS, REPLICATION or CREATEDB from a non-superuser, so a
             wrong one can't be healed from here anyway.
  functions  public.hh_app_user_id(), hh_principal_kind(), hh_ops_reason():
             the transaction-local settings the app's policies will read
             (backend/services/db_context.py sets them). STABLE SQL, search
             path pinned to `pg_catalog, pg_temp` (pg_temp last: unlisted it
             is searched FIRST, and a temp table can shadow a catalog), so not
             inlined and called once per query as an InitPlan. EXECUTE
             revoked from PUBLIC: no reader role may run them
             (sql_reader.problems() would refuse an unknown function).
  hh_admin   hh_admin.ensure_reader(uid, verifier): creates or refreshes the
             caller's OWN reader role, for when hh_app (without CREATEROLE)
             replaces the owner at (c). SECURITY DEFINER, so it is built to
             review: search path pinned, every name qualified, the uid must
             be the bound person's, the verifier must be a whole SCRAM-SHA-256
             verifier, statements built only with format(%I, %L), EXECUTE for
             hh_app alone. Nothing calls it yet.

`hh_readers` is created here if missing (sql_reader makes it on first use
otherwise) so the function has a group to grant.

Run as the owner, which holds CREATEROLE. Raw cursor: the app's
ConnectionWrapper would rewrite the `%I` / `%L` in the function body.
HUD-438 claims m241 and m242.
"""

MIGRATION_VERSION = 241

RUNTIME_ROLES = ("hh_app", "hh_auth", "hh_ops")

# The attributes every runtime role must have, as pg_roles names them.
WANTED = {
    "rolsuper": False, "rolinherit": False, "rolcreaterole": False, "rolcreatedb": False,
    "rolcanlogin": False, "rolreplication": False, "rolbypassrls": False,
}

FN_CONFIG = "SET search_path = pg_catalog, pg_temp"

CONTEXT_FUNCTIONS = {
    # name: (body, roles allowed to EXECUTE)
    "hh_app_user_id": (
        "SELECT NULLIF(pg_catalog.current_setting('hh.user_id', true), '')::integer",
        ("hh_app",)),
    "hh_principal_kind": (
        "SELECT NULLIF(pg_catalog.current_setting('hh.principal_kind', true), '')",
        ("hh_app",)),
    "hh_ops_reason": (
        "SELECT NULLIF(pg_catalog.current_setting('hh.ops_reason', true), '')",
        ("hh_ops",)),
}
RETURNS = {"hh_app_user_id": "integer", "hh_principal_kind": "text", "hh_ops_reason": "text"}

# A whole SCRAM-SHA-256 verifier as sql_reader.scram_verifier writes it:
# iterations, a 16-byte salt and two 32-byte keys, base64.
VERIFIER_RE = r"^SCRAM-SHA-256\$[0-9]{4,7}:[A-Za-z0-9+/]{22}==\$[A-Za-z0-9+/]{43}=:[A-Za-z0-9+/]{43}=$"

ENSURE_READER = r"""
CREATE OR REPLACE FUNCTION hh_admin.ensure_reader(uid integer, verifier text)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    me   integer := public.hh_app_user_id();
    who  text;
    r    text;
BEGIN
    IF uid IS NULL OR me IS NULL OR uid <> me THEN
        RAISE EXCEPTION 'ensure_reader: only the bound person''s own reader'
            USING ERRCODE = '42501';
    END IF;
    IF verifier IS NULL OR verifier !~ '__VERIFIER_RE__' THEN
        RAISE EXCEPTION 'ensure_reader: not a SCRAM-SHA-256 verifier'
            USING ERRCODE = '22023';
    END IF;
    -- HUD-240: an agent never gets a reader role.
    SELECT u.kind INTO who FROM public.users AS u WHERE u.id = uid;
    IF who IS NOT NULL AND who <> 'person' THEN
        RAISE EXCEPTION 'ensure_reader: not a person' USING ERRCODE = '42501';
    END IF;
    r := 'hh_reader_' || uid::text;
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext(r));
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles AS pr WHERE pr.rolname = r) THEN
        EXECUTE pg_catalog.format('ALTER ROLE %I WITH LOGIN CONNECTION LIMIT 4 PASSWORD %L', r, verifier);
    ELSE
        EXECUTE pg_catalog.format(
            'CREATE ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION '
            'NOBYPASSRLS CONNECTION LIMIT 4 PASSWORD %L', r, verifier);
    END IF;
    EXECUTE pg_catalog.format('GRANT %I TO %I', 'hh_readers', r);
    EXECUTE pg_catalog.format('ALTER ROLE %I SET default_transaction_read_only = on', r);
    EXECUTE pg_catalog.format('ALTER ROLE %I SET statement_timeout = %L', r, '30000');
    EXECUTE pg_catalog.format('ALTER ROLE %I SET search_path = public', r);
END
$fn$
""".replace("__VERIFIER_RE__", VERIFIER_RE)


class RoleUnsafe(RuntimeError):
    pass


def _ensure_role(cur, role: str) -> None:
    cur.execute("SELECT rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin, "
                "rolreplication, rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = %s", (role,))
    row = cur.fetchone()
    if row is None:
        cur.execute(f"CREATE ROLE {role} WITH NOLOGIN NOSUPERUSER NOINHERIT NOCREATEDB "
                    "NOCREATEROLE NOREPLICATION NOBYPASSRLS")
        return
    have = dict(zip(WANTED, row))
    wrong = [k for k, v in WANTED.items() if have[k] != v]
    # Member of nothing: a runtime role that inherits or can SET ROLE into
    # another (the owner, pg_read_all_data) would read past every policy.
    cur.execute("SELECT g.rolname FROM pg_catalog.pg_auth_members m "
                "JOIN pg_catalog.pg_roles g ON g.oid = m.roleid "
                "JOIN pg_catalog.pg_roles r ON r.oid = m.member WHERE r.rolname = %s", (role,))
    member_of = [r[0] for r in cur.fetchall()]
    if member_of:
        wrong.append(f"member of {', '.join(sorted(member_of))}")
    # Its only member may be the owner: Postgres 16 grants each new role to
    # the role that created it, WITH ADMIN, which is how the owner later sets
    # its LOGIN and password. Nobody else may be able to become it. (A role
    # left behind by another database's owner has no member at all.)
    cur.execute("SELECT r.rolname FROM pg_catalog.pg_auth_members m "
                "JOIN pg_catalog.pg_roles g ON g.oid = m.roleid "
                "JOIN pg_catalog.pg_roles r ON r.oid = m.member "
                "WHERE g.rolname = %s AND r.rolname <> current_user", (role,))
    others = [r[0] for r in cur.fetchall()]
    if others:
        wrong.append(f"held by {', '.join(sorted(others))}")
    # No per-role settings (a search_path, a role-level hh.user_id).
    cur.execute("SELECT r.rolconfig FROM pg_catalog.pg_roles r WHERE r.rolname = %s", (role,))
    config = cur.fetchone()[0]
    if config:
        wrong.append("role-level settings")
    cur.execute("SELECT count(*) FROM pg_catalog.pg_db_role_setting s "
                "JOIN pg_catalog.pg_roles r ON r.oid = s.setrole WHERE r.rolname = %s", (role,))
    if cur.fetchone()[0]:
        wrong.append("per-database role settings")
    if wrong:
        raise RoleUnsafe(f"{role} exists with {'; '.join(wrong)}; refusing to use it")


def migrate(conn) -> None:
    raw = conn._conn
    cur = raw.cursor()
    for role in RUNTIME_ROLES:
        _ensure_role(cur, role)
    cur.execute("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'hh_readers'")
    if cur.fetchone() is None:
        cur.execute("CREATE ROLE hh_readers NOLOGIN")

    for name, (body, roles) in CONTEXT_FUNCTIONS.items():
        cur.execute(f"CREATE OR REPLACE FUNCTION public.{name}() RETURNS {RETURNS[name]} "
                    f"LANGUAGE sql STABLE {FN_CONFIG} AS $fn$ {body} $fn$")
        cur.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
        for role in roles:
            cur.execute(f"GRANT EXECUTE ON FUNCTION public.{name}() TO {role}")

    cur.execute("CREATE SCHEMA IF NOT EXISTS hh_admin")
    cur.execute("REVOKE ALL ON SCHEMA hh_admin FROM PUBLIC")
    cur.execute("GRANT USAGE ON SCHEMA hh_admin TO hh_app")
    cur.execute(ENSURE_READER)
    cur.execute("REVOKE ALL ON FUNCTION hh_admin.ensure_reader(integer, text) FROM PUBLIC")
    cur.execute("GRANT EXECUTE ON FUNCTION hh_admin.ensure_reader(integer, text) TO hh_app")
    raw.commit()
    print(f"  Migration {MIGRATION_VERSION}: runtime roles {', '.join(RUNTIME_ROLES)} (NOLOGIN), "
          "context functions, hh_admin.ensure_reader")
