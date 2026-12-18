#!/usr/bin/env python3
"""Every table with a user_id is behind row-level security, read from a real catalog (HUD-437).

The bootstrap test checks the tables dna_server lists. This checks every
table the code's migrations make: a table in `public` with a `user_id`
column must have RLS on and the reader policy, or be named in
rls_catalog.EXEMPT with a reason (and then be unreadable by the readers). It
also checks no role but the bootstrap superuser holds SUPERUSER or
BYPASSRLS, and the app role holds neither.

  1. a non-superuser app role with CREATEROLE (production's shape) and an
     empty database it owns, booted the way the app boots
     (backend/database.py: schema, then every migration);
  2. the SQL reader upkeep with dna_server's real lists
     (dna_server.prepare_sql_readers -> sql_reader.ensure_schema);
  3. rls_catalog.catalog_problems() over the catalog must be empty, and so
     must sql_reader.problems() over the real lists (the two are
     complementary; HUD-441 runs both);
  4. canary: twelve breaks, each a way readers could read past their own
     rows (RLS off, a policy dropped, a policy recreated USING (true), a
     second permissive policy, an unlisted user_id table, a BYPASSRLS role,
     a table grant and a column grant on exempt tables, a grant to one
     person's reader role, a granted matview, a granted view that renames
     user_id, hh_readers made a member of pg_read_all_data), and eleven more
     against the app's own roles (HUD-438 a2): an hh_app policy recreated
     WITH CHECK (true) under its old comment, a plain view granted to
     hh_app, a grant WITH GRANT OPTION, hh_app made a member of hh_readers,
     a stray SECURITY DEFINER function, CREATE on public for hh_app, a
     default privilege, a hand-made policy naming hh_app, a role-level
     setting on hh_app, RLS off on a team table, and a dropped user_id
     index, a PUBLIC policy (no TO clause) on a credential table and on a
     team table, and seven more on hh_auth's keyed policies and column grants
     (HUD-438 a2b). The check must name each and nothing else. Then the strays are
     undone, upkeep restores the policies, and both checks must be clean
     again. So the check is shown able to fail, in every run.

`RLS_CATALOG_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (scripts/pg-suite.sh, which ship.sh runs; not in CI, see
PG_SUITE_ONLY in scripts/test_pg_suite.py). Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.

Locally:

  docker run -d --rm --name cat-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55437:5432 postgres:16
  RLS_CATALOG_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55437/postgres \\
      .venv/bin/python backend/test_rls_catalog_pg.py
  docker stop cat-pg
"""

import contextlib
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

URL = os.environ.get("RLS_CATALOG_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs RLS_CATALOG_TEST_DATABASE_URL; run scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: RLS_CATALOG_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_rls_catalog_test"
APP_ROLE = "hh_rls_catalog_app"
APP_PASSWORD = "hh-rls-catalog-app"
CANARY_ROLE = "hh_rls_catalog_canary"
CANARY_TABLE = "hh_rls_catalog_canary_rows"
GROUP = "hh_readers"   # sql_reader.GROUP; upkeep creates it, cluster-wide
MARKER = "created by backend/test_rls_catalog_pg.py"
READER_ID = 9437      # one person's reader role, for the direct-grant canary
CANARY_VIEW = "hh_rls_catalog_canary_view"
# Policed tables the canary breaks: one loses RLS, one its policy, one gets
# its policy recreated USING (true), one gains a second permissive policy.
RLS_OFF, POLICY_DROPPED, POLICY_TRUE, SECOND_POLICY = "food_log", "variants", "blood_test_reports", "daily_diary"
# The app's own roles' canary (HUD-438 a2).
APP_CHECK_TRUE, APP_STRAY_POLICY, APP_GRANTABLE = "habits", "supplement_definitions", "gratitude_entries"
APP_TEAM_RLS_OFF, APP_INDEX_DROPPED = "tasks", "support_grants"
APP_POLICY_DROPPED = "media_recommendations"
APP_MATVIEW = "hh_rls_catalog_canary_mv"
APP_VIEW = "hh_rls_catalog_canary_app_view"
APP_DEFINER = "hh_rls_catalog_canary_definer"

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:1500]}"))
    if not cond:
        failures.append(name)


def _admin(db=None):
    if db:
        d = parse_dsn(URL)
        c = psycopg2.connect(dbname=db, user=d.get("user", "postgres"), password=d.get("password", ""),
                             host=d.get("host"), port=d.get("port", "5432"))
    else:
        c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _refuse_unless_throwaway():
    for var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        if os.environ.get(var):
            sys.exit(f"FAIL: {var} is set; unset it so the URL alone decides where this connects.")
    d = parse_dsn(URL)
    if d.get("host", "") not in ("localhost", "127.0.0.1", "::1") or d.get("hostaddr") not in (None, "127.0.0.1", "::1"):
        sys.exit("FAIL: RLS_CATALOG_TEST_DATABASE_URL must be a local throwaway cluster.")
    c = _admin()
    cur = c.cursor()
    # A `fly proxy` to production also listens on localhost.
    cur.execute("SELECT shobj_description(oid, 'pg_authid') FROM pg_roles WHERE rolname = %s", (GROUP,))
    row = cur.fetchone()
    if row and row[0] != MARKER:
        sys.exit(f"FAIL: this cluster already has an {GROUP} role this test did not create; refusing to touch it.")
    cur.execute("SELECT datname FROM pg_database WHERE datname NOT IN ('postgres', 'template0', 'template1', %s)",
                (TEST_DB,))
    other = [r[0] for r in cur.fetchall()]
    c.close()
    if other:
        sys.exit(f"FAIL: the cluster holds other databases ({other}); refusing to touch it.")


def _drop_all():
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in (CANARY_ROLE, f"hh_reader_{READER_ID}", GROUP, "hh_app", "hh_auth", "hh_ops", APP_ROLE):
        cur.execute(f"DROP ROLE IF EXISTS {role}")
    c.close()


def _reset():
    _drop_all()
    c = _admin()
    cur = c.cursor()
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN CREATEROLE NOSUPERUSER PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    c.close()


def _app_url():
    d = parse_dsn(URL)
    return f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{d.get('host')}:{d.get('port', '5432')}/{TEST_DB}"


def _catalog():
    from backend.services import rls_catalog
    c = psycopg2.connect(_app_url())
    try:
        return rls_catalog.read_catalog(c.cursor())
    finally:
        c.close()


def _expected(cat):
    import dna_server as D
    from backend.services import rls_catalog
    L = D.reader_lists()
    return rls_catalog.expected_policies(cat, owned=L["owned"], parent_owned=L["parent_owned"], shared=L["shared"],
                                         carried=L["carried"], gated=L["gated"], pref_gated=L["pref_gated"])


def _app_wanted(cat):
    import dna_server as D
    from backend.services import app_rls
    rels = {n: {"kind": r["kind"], "has_user_id": r["has_user_id"]} for n, r in cat["relations"].items()}
    return app_rls.desired_from_lists(rels, D.reader_lists())


def _problems(cat):
    import dna_server as D
    from backend.services import rls_catalog
    superuser = parse_dsn(URL).get("user", "postgres")
    expected, granted = _expected(cat)
    return rls_catalog.catalog_problems(cat, expected=expected, granted=granted, parent_owned=D._SQL_PARENT_OWNED,
                                        privileged_ok={superuser}, app_role=APP_ROLE, app=_app_wanted(cat))


def _reader_problems():
    """sql_reader.problems() over dna_server's real lists, as upkeep checks them."""
    import dna_server as D
    from backend.services import sql_reader
    L = D.reader_lists()
    names = set(L["owned"]) | set(L["parent_owned"]) | set(L["carried"])
    gated = {t: v for t, v in L["gated"].items() if t in L["owned"]}
    pref = {t: k for t, k in L["pref_gated"].items() if t in L["owned"]}
    c = psycopg2.connect(_app_url())
    try:
        state = sql_reader.read_state(c.cursor(), names, sorted(gated), sorted(pref))
        policed, granted = sql_reader.desired(state, L["owned"], L["parent_owned"], L["shared"], L["carried"],
                                              gated, pref)
        return sql_reader.problems(state, policed, granted)
    finally:
        c.close()


def _upkeep():
    import dna_server as D
    from backend.services import sql_reader
    sql_reader.forget_schema()
    D.DATABASE_URL = _app_url()
    D.prepare_sql_readers()


def _run_checks():
    from backend import database
    from backend.services import rls_catalog, sql_reader

    print("bootstrap as a non-superuser app role")
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        database._get_pool()
    database._pool.closeall()
    database._pool = None
    bad = [line.strip() for line in log.getvalue().splitlines() if "failed" in line.lower()]
    check("schema and migrations bootstrap with nothing failed", not bad, bad)

    print("reader upkeep with dna_server's lists")
    _upkeep()
    a = _admin()
    a.cursor().execute(f"COMMENT ON ROLE {GROUP} IS '{MARKER}'")
    a.close()

    import dna_server as D
    print("the catalog")
    cat = _catalog()
    expected, _granted = _expected(cat)
    s = rls_catalog.summary(cat, expected=expected, app=_app_wanted(cat))
    print(f"  {s['user_id_tables']} tables with user_id: {s['policed_with_user_id']} policed, {s['exempt']} exempt; "
          f"{s['policed']} policed in all (parent-owned and carried included)")
    check("not vacuous: over 100 user_id tables, almost all policed",
          s["user_id_tables"] > 100 and s["policed_with_user_id"] >= 100 and s["policed"] > s["policed_with_user_id"], s)
    probs = _problems(cat)
    check("every user_id table has RLS and the reader policy, or a reasoned exemption; readers read only what "
          "upkeep grants; no stray privileged role", not probs, "\n    ".join(probs))
    rp = _reader_problems()
    check("sql_reader.problems() over the real lists is empty too", not rp, rp)
    check("the app role is not a superuser and has no BYPASSRLS",
          not cat["roles"][APP_ROLE]["superuser"] and not cat["roles"][APP_ROLE]["bypassrls"], cat["roles"][APP_ROLE])
    check("the canary's tables are policed to start with",
          all(t in expected for t in (RLS_OFF, POLICY_DROPPED, POLICY_TRUE, SECOND_POLICY)))
    app_want = _app_wanted(cat)
    check("the app's canary tables are policed for hh_app to start with",
          all(t in app_want.policies for t in (APP_CHECK_TRUE, APP_STRAY_POLICY, APP_GRANTABLE,
                                               APP_TEAM_RLS_OFF, APP_INDEX_DROPPED)))
    n_app = sum(len(v) for v in app_want.policies.values())
    check("not vacuous: the app's roles have hundreds of policies", n_app > 200, n_app)
    for line in rls_catalog.notices(cat):
        print(f"  notice {line}")

    print("canary: break twelve things, the check must name each")
    app = psycopg2.connect(_app_url())
    app.autocommit = True
    cur = app.cursor()
    sql_reader.ensure_role(app, READER_ID)
    reader = sql_reader.role_name(READER_ID)
    P = sql_reader.POLICY
    breaks = [
        f"ALTER TABLE public.{RLS_OFF} DISABLE ROW LEVEL SECURITY",
        f"DROP POLICY {P} ON public.{POLICY_DROPPED}",
        f"DROP POLICY {P} ON public.{POLICY_TRUE}",
        f"CREATE POLICY {P} ON public.{POLICY_TRUE} FOR SELECT TO {GROUP} USING (true)",
        f"CREATE POLICY hh_canary_open ON public.{SECOND_POLICY} FOR SELECT TO {GROUP} USING (true)",
        f"CREATE TABLE public.{CANARY_TABLE} (id serial PRIMARY KEY, user_id integer NOT NULL)",
        f"GRANT SELECT ON public.oauth_tokens TO {GROUP}",
        f"GRANT SELECT (id) ON public.mcp_tokens TO {GROUP}",
        f"GRANT SELECT ON public.user_sessions TO {reader}",
        f"GRANT SELECT ON public.user_clinvar_variants TO {GROUP}",
        f"CREATE VIEW public.{CANARY_VIEW} AS SELECT user_id AS owner, entry_date FROM public.daily_diary",
        f"GRANT SELECT ON public.{CANARY_VIEW} TO {GROUP}",
    ]
    for stmt in breaks:
        cur.execute(stmt)
    cur.execute("SELECT obj_description(p.oid, 'pg_policy') FROM pg_policy p "
                "WHERE p.polrelid = %s::regclass AND p.polname = 'hh_app_own_rows'", (f"public.{APP_CHECK_TRUE}",))
    old_comment = cur.fetchone()[0]
    me = "(SELECT public.hh_app_user_id())"
    cur.execute("SELECT obj_description(p.oid, 'pg_policy') FROM pg_policy p "
                "WHERE p.polrelid = 'public.mcp_tokens'::regclass AND p.polname = 'hh_auth_keyed'")
    old_auth_comment = cur.fetchone()[0]
    app_breaks = [
        f"DROP POLICY hh_app_own_rows ON public.{APP_CHECK_TRUE}",
        f"CREATE POLICY hh_app_own_rows ON public.{APP_CHECK_TRUE} FOR ALL TO hh_app "
        f"USING (user_id = {me}) WITH CHECK (true)",
        f"COMMENT ON POLICY hh_app_own_rows ON public.{APP_CHECK_TRUE} IS '{old_comment}'",
        f"CREATE VIEW public.{APP_VIEW} AS SELECT user_id, entry_date FROM public.daily_diary",
        f"GRANT SELECT ON public.{APP_VIEW} TO hh_app",
        f"GRANT SELECT ON public.{APP_GRANTABLE} TO hh_app WITH GRANT OPTION",
        "GRANT hh_readers TO hh_app",
        f"CREATE FUNCTION public.{APP_DEFINER}() RETURNS bigint LANGUAGE sql SECURITY DEFINER "
        "AS $$ SELECT count(*) FROM public.variants $$",
        "GRANT CREATE ON SCHEMA public TO hh_app",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO hh_app",
        f"CREATE POLICY hh_canary_app ON public.{APP_STRAY_POLICY} FOR SELECT TO hh_app USING (true)",
        "ALTER ROLE hh_app SET search_path = public",
        f"ALTER TABLE public.{APP_TEAM_RLS_OFF} DISABLE ROW LEVEL SECURITY",
        "ALTER TABLE public.waitlist DISABLE ROW LEVEL SECURITY",
        "DROP POLICY hh_auth_keyed ON public.invite_codes",
        "DROP POLICY hh_auth_keyed ON public.mcp_tokens",
        "CREATE POLICY hh_auth_keyed ON public.mcp_tokens FOR ALL TO hh_auth USING (true) WITH CHECK (true)",
        f"COMMENT ON POLICY hh_auth_keyed ON public.mcp_tokens IS '{old_auth_comment}'",
        "GRANT SELECT (access_token) ON public.oauth_tokens TO hh_auth",
        "GRANT UPDATE (user_id) ON public.revoked_sessions TO hh_auth",
        "GRANT SELECT ON public.access_grants TO hh_auth",
        "GRANT SELECT (flow) ON public.oauth_states TO hh_auth WITH GRANT OPTION",
        "DROP POLICY hh_auth_keyed ON public.oauth_refresh_tokens",
        "CREATE POLICY hh_auth_keyed ON public.oauth_refresh_tokens FOR ALL TO hh_auth "
        "USING (current_setting('hh.auth_key', true) IS NOT NULL) WITH CHECK (current_setting('hh.auth_key', true) IS NOT NULL)",
        "GRANT SELECT ON public.email_suppressions TO PUBLIC",
        f"DROP INDEX public.idx_{APP_INDEX_DROPPED}_user_id",
        # No TO clause: stored as PUBLIC, so it applies to hh_app (a2a review).
        "CREATE POLICY hh_canary_public ON public.mcp_tokens USING (true)",
        f"DROP POLICY hh_app_own_rows ON public.{APP_POLICY_DROPPED}",
        f"CREATE MATERIALIZED VIEW public.{APP_MATVIEW} AS SELECT user_id FROM public.daily_diary",
        f"CREATE POLICY hh_canary_public_team ON public.{APP_TEAM_RLS_OFF} FOR SELECT USING (true)",
    ]
    for stmt in app_breaks:
        cur.execute(stmt)
    a = _admin()
    a.cursor().execute(f"CREATE ROLE {CANARY_ROLE} NOLOGIN BYPASSRLS")
    a.cursor().execute(f"GRANT pg_read_all_data TO {GROUP}")
    a.close()
    try:
        broken = _problems(_catalog())
        print("    " + "\n    ".join(broken))

        def named(label, table, *needles):
            check(label, any(p.startswith(f"{table}:") and all(n in p for n in needles) for p in broken), broken)

        named(f"RLS off on {RLS_OFF} is reported", RLS_OFF, "row-level security is off")
        named(f"the dropped policy on {POLICY_DROPPED} is reported", POLICY_DROPPED, f"no {P}")
        named(f"{P} recreated USING (true) on {POLICY_TRUE} is reported", POLICY_TRUE, "USING is not the one")
        named(f"a second permissive policy on {SECOND_POLICY} is reported", SECOND_POLICY,
              "another permissive policy hh_canary_open")
        named("an unlisted table with user_id is reported", CANARY_TABLE, "in no reader list")
        named("a table grant on an exempt table is reported", "oauth_tokens", "exempt", "can read it")
        named("a column grant on an exempt table is reported", "mcp_tokens", "exempt", "on column id")
        named("a direct grant to one person's reader role is reported", "user_sessions", reader)
        named("a granted materialized view is reported", "user_clinvar_variants", "materialized view")
        named("a granted view that renames user_id is reported", CANARY_VIEW, "view")
        check("a BYPASSRLS role is reported", any(CANARY_ROLE in p and "BYPASSRLS" in p for p in broken), broken)
        check("hh_readers in pg_read_all_data is reported",
              any(p.startswith(f"role {GROUP} is a member of pg_read_all_data") for p in broken), broken)

        # The app's own roles (HUD-438 a2).
        named("an hh_app policy recreated WITH CHECK (true) under its old comment is reported",
              APP_CHECK_TRUE, "hh_app_own_rows is not what app upkeep makes")
        named("a plain view granted to hh_app is reported as running as its owner", APP_VIEW, "security_invoker")
        named("and its grant to hh_app, which upkeep doesn't make", APP_VIEW, "hh_app's privileges")
        named("a grant WITH GRANT OPTION to hh_app is reported", APP_GRANTABLE, "hh_app's privileges")
        check("hh_app made a member of hh_readers is reported",
              any(p.startswith("membership: hh_app in hh_readers") for p in broken), broken)
        named("a stray SECURITY DEFINER function is reported", f"public.{APP_DEFINER}()", "SECURITY DEFINER")
        check("CREATE on public for hh_app is reported",
              any(p.startswith("schema public: hh_app may CREATE") for p in broken), broken)
        check("a default privilege is reported", any(p.startswith("default privileges for") for p in broken), broken)
        named("a hand-made policy naming hh_app is reported", APP_STRAY_POLICY, "hh_canary_app applies to hh_app")
        named("and as a second permissive policy for readers too", APP_STRAY_POLICY,
              "another permissive policy hh_canary_app")
        check("a role-level setting on hh_app is reported",
              any(p.startswith("role hh_app has role-level settings") for p in broken), broken)
        named("RLS off on a team table is reported", APP_TEAM_RLS_OFF, "row-level security is off")
        named("a dropped user_id index is reported", APP_INDEX_DROPPED, "no index led by user_id")
        named("a PUBLIC policy (no TO clause) on a credential table is reported", "mcp_tokens",
              "hh_canary_public applies to public")
        named("a table whose hh_app_own_rows policy was dropped is reported", APP_POLICY_DROPPED,
              "no hh_app_own_rows policy")
        named("a materialized view with a user_id the fixed refresh doesn't cover is reported", APP_MATVIEW,
              "doesn't refresh")
        named("a PUBLIC policy on a team table is reported", APP_TEAM_RLS_OFF,
              "hh_canary_public_team applies to public")

        # hh_auth (HUD-438 a2b).
        named("RLS off on a credential table with no user_id is reported", "waitlist", "row-level security is off")
        named("a dropped hh_auth policy is reported", "invite_codes", "no hh_auth_keyed policy")
        named("an hh_auth policy recreated USING (true) under its old comment is reported",
              "mcp_tokens", "hh_auth_keyed is not what app upkeep makes")
        named("and as no longer comparing the presented credential", "mcp_tokens",
              "doesn't compare the presented credential")
        named("a provider token column granted to hh_auth is reported", "oauth_tokens", "hh_auth can read access_token")
        named("an owner column granted for UPDATE is reported", "revoked_sessions", "hh_auth can UPDATE user_id")
        named("a table-level grant to hh_auth is reported", "access_grants", "hh_auth holds table-level SELECT")
        named("and as not what upkeep makes", "access_grants", "hh_auth's privileges")
        named("a column grant WITH GRANT OPTION is reported", "oauth_states", "hh_auth's SELECT is on columns")
        named("a policy that only tests the key is set is reported", "oauth_refresh_tokens", "doesn't compare the presented credential")
        named("a grant to PUBLIC is reported, as PUBLIC", "email_suppressions", "PUBLIC")

        # Nothing else: every problem is one a break explains. Some breaks
        # are seen by both checks (RLS off on food_log is the readers' and
        # the app's; the unlisted table and the readers' view lack app
        # policies and invoker too).
        explained = [
            (RLS_OFF,), (POLICY_DROPPED,), (POLICY_TRUE,), (SECOND_POLICY,), (CANARY_TABLE,), ("oauth_tokens",),
            ("mcp_tokens",), ("user_sessions",), ("user_clinvar_variants",), (CANARY_VIEW,), (APP_CHECK_TRUE,),
            (APP_VIEW,), (APP_GRANTABLE,), (APP_STRAY_POLICY,), (APP_TEAM_RLS_OFF,), (APP_INDEX_DROPPED,),
            (APP_POLICY_DROPPED,), (APP_MATVIEW,),
            (f"public.{APP_DEFINER}()",), ("role " + CANARY_ROLE,), (f"role {GROUP} is a member of pg_read_all_data",),
            ("membership: hh_app in hh_readers",), ("schema public: hh_app",), ("default privileges for",),
            ("role hh_app has role-level settings",), ("waitlist",), ("invite_codes",), ("revoked_sessions",),
            ("access_grants",), ("oauth_states",), ("oauth_refresh_tokens",), ("email_suppressions",),
        ]
        stray = [p for p in broken if not any(p.startswith(e[0]) for e in explained)]
        check("and nothing else", not stray, stray)
    finally:
        for stmt in (f"DROP VIEW IF EXISTS public.{APP_VIEW}", f"REVOKE ALL ON public.{APP_GRANTABLE} FROM hh_app",
                     "REVOKE hh_readers FROM hh_app", f"DROP FUNCTION IF EXISTS public.{APP_DEFINER}()",
                     "REVOKE CREATE ON SCHEMA public FROM hh_app",
                     "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE SELECT ON TABLES FROM hh_app",
                     f"DROP POLICY IF EXISTS hh_canary_app ON public.{APP_STRAY_POLICY}",
                     "DROP POLICY IF EXISTS hh_canary_public ON public.mcp_tokens",
                     f"DROP MATERIALIZED VIEW IF EXISTS public.{APP_MATVIEW}",
                     f"DROP POLICY IF EXISTS hh_canary_public_team ON public.{APP_TEAM_RLS_OFF}",
                     "ALTER ROLE hh_app RESET search_path",
                     f"CREATE INDEX IF NOT EXISTS idx_{APP_INDEX_DROPPED}_user_id ON public.{APP_INDEX_DROPPED} (user_id)",
                     f"DROP TABLE IF EXISTS public.{CANARY_TABLE}", f"DROP VIEW IF EXISTS public.{CANARY_VIEW}",
                     f"DROP POLICY IF EXISTS hh_canary_open ON public.{SECOND_POLICY}",
                     f"REVOKE ALL ON public.oauth_tokens FROM {GROUP}",
                     f"REVOKE ALL (id) ON public.mcp_tokens FROM {GROUP}",
                     f"REVOKE ALL ON public.user_sessions FROM {reader}",
                     f"REVOKE ALL ON public.user_clinvar_variants FROM {GROUP}"):
            cur.execute(stmt)
        app.close()
        a = _admin()
        a.cursor().execute(f"DROP ROLE IF EXISTS {CANARY_ROLE}")
        a.cursor().execute(f"REVOKE pg_read_all_data FROM {GROUP}")
        a.close()

    print("restore: upkeep puts the policies back, the check is clean again")
    _upkeep()
    after = _problems(_catalog())
    check("clean after restore", not after, after)
    rp = _reader_problems()
    check("sql_reader.problems() clean after restore", not rp, rp)
    last = rls_catalog.last_check()
    check("the startup check ran and found nothing, and says when",
          last.get("problems") == 0 and bool(last.get("at")), last)


def _run() -> int:
    _refuse_unless_throwaway()
    _reset()
    # Only now, and only for this process: app modules read DATABASE_URL at import.
    os.environ["DATABASE_URL"] = _app_url()
    os.environ.setdefault("JWT_SECRET_KEY", "rls-catalog-test-secret")
    os.environ.pop("FLY_APP_NAME", None)
    # Upkeep logs every table it polices at INFO; the checks below say what matters.
    import logging
    logging.getLogger("backend.services.sql_reader").setLevel(logging.WARNING)
    sys.path.insert(0, ROOT)
    sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
    try:
        _run_checks()
    except Exception as e:  # a crash is a failure, not a skip
        import traceback
        traceback.print_exc()
        failures.append(f"raised {type(e).__name__}: {e}")
    finally:
        try:
            import dna_server as D
            if getattr(D, "_pg_conn", None) is not None:
                D._pg_conn.close()
        except Exception:
            pass
        try:
            _drop_all()
        except Exception as e:  # cleanup must not hide the result
            print(f"  (cleanup: {e})")
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
