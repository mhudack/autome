#!/usr/bin/env python3
"""An empty Postgres becomes the live schema from the code alone (HUD-72).

Production's database was migrated from SQLite and has only ever moved
forward one migration at a time, so nothing showed whether the repo could
build one from nothing. It couldn't, for a while: m001 read sqlite_master and
poisoned the transaction every later migration ran in. After that was fixed,
m001 and m140 still failed on every fresh boot, and 34 schema statements
naming the dropped user_email column failed on every boot of a migrated
database, live included. This file keeps all of that at zero.

What it does, against a throwaway cluster:

  1. creates a non-superuser app role with CREATEROLE — prod's `fulldna`
     shape since Oct 2026 — and an empty database it owns;
  2. boots it the way the app does (backend/database.py: the schema, then
     every migration) and asserts no schema statement was skipped, no
     migration failed, and schema_migrations holds every MIGRATION_VERSION
     in backend/migrations, so its max is the repo's max;
  3. boots it again — now a migrated database, which is what live is on
     every boot — and asserts nothing is skipped and nothing runs;
  4. checks a sample of tables exist and user_email survives nowhere m103
     meant to drop it. (Not every table the SQL tool can read: reference
     tables like gwas_associations are made by their pipeline loaders, not
     by the schema or a migration, and an empty database has none);
  5. runs the SQL reader upkeep the app runs at startup
     (dna_server.prepare_sql_readers) and asserts, from the catalog, that
     every table it polices has row-level security on and the reader policy
     in place.

HOW IT IS OPTED INTO — the same contract as test_sql_reader_rls.py
--------------------------------------------------------------------
It runs only against `BOOTSTRAP_TEST_DATABASE_URL`, never the ambient
`DATABASE_URL`: it creates and drops roles, which are cluster-wide. The URL
must be a superuser (or CREATEROLE + CREATEDB) login on localhost, on a
cluster holding nothing but the stock databases; anything else is refused.
CI's `bootstrap` job (.github/workflows/tests.yml) sets it, with its own
postgres:16 service container.

With the variable unset it exits 1 — a test that cannot run is a failure —
except under ./scripts/test.sh, which exports `FULLDNA_TEST_SUITE=1`: there
it prints "needs BOOTSTRAP_TEST_DATABASE_URL; run in CI" and exits 0. The CI
job runs this file directly, without that marker.

Locally:

  docker run -d --rm --name boot-pg -e POSTGRES_PASSWORD=pw -p 55433:5432 postgres:16
  BOOTSTRAP_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55433/postgres \\
      .venv/bin/python backend/test_fresh_database_bootstrap.py
  docker stop boot-pg
"""

import contextlib
import io
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

URL = os.environ.get("BOOTSTRAP_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs BOOTSTRAP_TEST_DATABASE_URL; run in CI (tests.yml job 'bootstrap')")
        sys.exit(0)
    print("FAIL: BOOTSTRAP_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_bootstrap_test"
APP_ROLE = "hh_bootstrap_app"
APP_PASSWORD = "hh-bootstrap-app"
GROUP = "hh_readers"   # sql_reader.GROUP; the upkeep creates it, cluster-wide
MARKER = "created by backend/test_fresh_database_bootstrap.py"

# Tables from across the schema's history: the pre-migration schema, early
# and late migrations, and the ones the RLS test seeds.
SAMPLE_TABLES = (
    "users", "user_sessions", "oauth_states", "schema_migrations", "variants",
    "food_log", "blood_test_reports", "blood_test_results", "daily_diary",
    "oura_daily_sleep", "withings_measurements", "supplements", "upload_jobs",
    "snpedia_annotations", "pgs_catalog_scores", "prs_scores", "email_outbox",
    "health_actions", "user_addresses",
    # HUD-118 (m194): the opt-in to support replies emailed in full.
    "support_email_consents",
    # HUD-140 (m197, m198): GLP-1 tracking.
    "glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context",
    # HUD-392 (m234): books, movies and TV recommendations.
    "media_recommendations",
)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:400]}")
        failures.append(name)


def _app_url():
    d = parse_dsn(URL)
    return (f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{d.get('host', 'localhost')}:"
            f"{d.get('port', '5432')}/{TEST_DB}")


def _refuse_unless_throwaway():
    # libpq lets these override where the URL below actually connects.
    for var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        if os.environ.get(var):
            sys.exit(f"FAIL: {var} is set, and libpq would let it decide where this test "
                     "connects. Unset it; the test takes its target from the URL alone.")
    dsn = parse_dsn(URL)
    host = dsn.get("host", "")
    if dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
        sys.exit("FAIL: BOOTSTRAP_TEST_DATABASE_URL sets hostaddr to somewhere other than "
                 "loopback; this test only runs against a local throwaway cluster.")
    if host not in ("localhost", "127.0.0.1", "::1"):
        sys.exit(f"FAIL: BOOTSTRAP_TEST_DATABASE_URL host is {host!r}; this test drops roles "
                 "and will only run against a local throwaway cluster.")
    conn = psycopg2.connect(URL)
    try:
        cur = conn.cursor()
        # A reader group this file didn't make means somebody's real database
        # (a `fly proxy` to prod is also localhost).
        cur.execute("SELECT shobj_description(oid, 'pg_authid') FROM pg_roles WHERE rolname = %s",
                    (GROUP,))
        row = cur.fetchone()
        if row and row[0] != MARKER:
            sys.exit(f"FAIL: this cluster already has an {GROUP} role this test did not create. "
                     "Point BOOTSTRAP_TEST_DATABASE_URL at a throwaway Postgres.")
        cur.execute("SELECT datname FROM pg_database WHERE datname NOT IN "
                    "('postgres', 'template0', 'template1', %s)", (TEST_DB,))
        others = [r[0] for r in cur.fetchall()]
        if others:
            sys.exit(f"FAIL: this cluster holds other databases ({', '.join(others)}). "
                     "Point BOOTSTRAP_TEST_DATABASE_URL at a throwaway Postgres.")
    finally:
        conn.close()


def _drop_all():
    conn = psycopg2.connect(URL)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in (GROUP, APP_ROLE):
        cur.execute(f"DROP ROLE IF EXISTS {role}")
    conn.close()


def _reset():
    _drop_all()
    conn = psycopg2.connect(URL)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN CREATEROLE NOSUPERUSER PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    conn.close()


def _repo_versions() -> dict:
    """{MIGRATION_VERSION: module} for every migration module, read from the
    files rather than imported, so the expectation can't share a bug with
    the runner that discovers them."""
    out = {}
    mdir = os.path.join(ROOT, "backend", "migrations")
    for name in sorted(os.listdir(mdir)):
        if not (name.startswith("m") and name.endswith(".py")):
            continue
        with open(os.path.join(mdir, name)) as f:
            m = re.search(r"^MIGRATION_VERSION\s*=\s*(\d+)", f.read(), re.M)
        if m:
            out.setdefault(int(m.group(1)), []).append(name[:-3])
    return out


def _boot() -> list[str]:
    """One app boot of the schema and migrations; returns what it printed."""
    from backend import database
    database._pool = None
    database._initialized = False
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        database._get_pool()
    database._pool.closeall()
    database._pool = None
    return log.getvalue().splitlines()


def _noise(lines):
    return [l.strip() for l in lines
            if re.search(r"^Migration \S+ failed|^Schema: .*skipped", l.strip())]


def _run_checks():
    versions = _repo_versions()
    dupes = {v: mods for v, mods in versions.items() if len(mods) > 1}
    check("no two migration modules share a MIGRATION_VERSION", not dupes, dupes)

    print("first boot: an empty database")
    lines = _boot()
    check("no schema statement skipped and no migration failed", not _noise(lines), _noise(lines))
    applied = sum("applied successfully" in l for l in lines)
    check(f"every migration applied ({len(versions)} modules)", applied == len(versions),
          f"{applied} applied")

    conn = psycopg2.connect(APP_URL)
    cur = conn.cursor()
    cur.execute("SELECT version FROM schema_migrations")
    recorded = {r[0] for r in cur.fetchall()}
    check(f"schema version is the repo's max (m{max(versions)})",
          recorded and max(recorded) == max(versions), max(recorded or {0}))
    check("schema_migrations holds every version in backend/migrations",
          recorded == set(versions), sorted(set(versions) ^ recorded))

    print("second boot: what live does on every start")
    lines = _boot()
    check("nothing skipped, nothing failed", not _noise(lines), _noise(lines))
    ran = [l.strip() for l in lines if l.startswith("Running migration")]
    check("no migration runs again", not ran, ran)

    print("tables")
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
    present = {r[0] for r in cur.fetchall()}
    missing = [t for t in SAMPLE_TABLES if t not in present]
    check(f"sample of {len(SAMPLE_TABLES)} tables exists", not missing, missing)
    cur.execute("SELECT count(*) FROM pgs_catalog_scores WHERE trait_description IS NOT NULL")
    check("m140 loaded the vendored PGS catalog and m141 described it", cur.fetchone()[0] > 0)
    # m180 makes the tables only; the startup background task fills them.
    from backend.services import panel_alleles as _pa
    from backend.database import ConnectionWrapper as _CW
    cur.execute("SELECT count(*) FROM prs_panel_alleles")
    check("m180 creates the panel tables and leaves the load to the background task", cur.fetchone()[0] == 0)
    _conn = psycopg2.connect(APP_URL)
    try:
        t0 = time.time()
        _pa.ensure_loaded(_CW(_conn), log=lambda _m: None)
        took = time.time() - t0
        again = _pa.ensure_loaded(_CW(_conn), log=lambda _m: None)
    finally:
        _conn.close()
    print(f"  panel alleles loaded in {took:.1f}s")
    check("a second ensure_loaded is a no-op", again is None)
    want = _pa.read_header()
    cur.execute("SELECT count(*), count(*) FILTER (WHERE chrom = 'chr19' AND pos BETWEEN 44800000 AND 45000000) "
                "FROM prs_panel_alleles")
    n, region = cur.fetchone()
    cur.execute("SELECT selection_hash, n_sites FROM prs_panel_allele_builds")
    builds = cur.fetchall()
    check("ensure_loaded loaded the pinned PRS panel alleles, none in the APOE region",
          n == want["n_sites"] and region == 0 and builds == [(want["selection_hash"], n)],
          (n, region, builds))
    cur.execute("SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' "
                "AND column_name = 'user_email' AND table_name <> 'oauth_states' "
                "AND table_name IN (SELECT table_name FROM information_schema.tables "
                "                   WHERE table_schema = 'public' AND table_type = 'BASE TABLE')")
    left = sorted(r[0] for r in cur.fetchall())
    check("m103 left user_email on no table it meant to drop it from", not left, left)

    # HUD-30, D-04: the demo person lives in committed fixtures only. No
    # migration or seed may ever put it in a database.
    cur.execute("SELECT count(*) FROM users WHERE id = -1 OR lower(email) = 'robin.sample@example.com'")
    n_users = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM user_identities WHERE user_id = -1 "
                "OR lower(email) = 'robin.sample@example.com'")
    n_ids = cur.fetchone()[0]
    check("no demo person in users or user_identities", n_users == 0 and n_ids == 0, (n_users, n_ids))

    conn.close()

    print("row-level security, after the startup upkeep")
    import dna_server as D
    from backend.services import sql_reader
    D.DATABASE_URL = APP_URL
    D.prepare_sql_readers()
    admin = psycopg2.connect(URL)
    admin.autocommit = True
    admin.cursor().execute(f"COMMENT ON ROLE {GROUP} IS '{MARKER}'")
    admin.close()

    conn = psycopg2.connect(APP_URL)
    cur = conn.cursor()
    # The same lists upkeep used (dna_server.reader_lists), the APOE gate
    # included (HUD-66): checking without it reads every gated policy as wrong.
    L = D.reader_lists()
    names = set(L["owned"]) | set(L["parent_owned"]) | set(L["carried"])
    gated = {t: v for t, v in L["gated"].items() if t in L["owned"]}
    pref_gated = {t: k for t, k in L["pref_gated"].items() if t in L["owned"]}
    state = sql_reader.read_state(cur, names, sorted(gated), sorted(pref_gated))
    policed, granted = sql_reader.desired(state, L["owned"], L["parent_owned"], L["shared"],
                                          L["carried"], gated, pref_gated)
    check("the reader group exists", state["group"])
    check("tables are policed (not vacuous)", len(policed) >= 20, len(policed))
    probs = sql_reader.problems(state, policed, granted)
    # HUD-140, G3: the GLP-1 tables' one policy also needs the person's own
    # glp1.enabled, through hh_pref_on (pinned search_path, not SECURITY DEFINER).
    check("the GLP-1 policies call hh_pref_on('glp1.enabled')",
          all("hh_pref_on('glp1.enabled')" in policed.get(t, "") for t in pref_gated if t.startswith("glp1_"))
          and pref_gated == {"glp1_regimens": "glp1.enabled", "glp1_doses": "glp1.enabled",
                             "glp1_symptoms": "glp1.enabled", "glp1_context": "glp1.enabled",
                             "gratitude_entries": "gratitude.enabled"}, pref_gated)
    # HUD-320: the gratitude journal is behind its own preference, the same way.
    check("the gratitude policy calls hh_pref_on('gratitude.enabled')",
          "hh_pref_on('gratitude.enabled')" in policed.get("gratitude_entries", ""),
          policed.get("gratitude_entries"))
    check("hh_pref_on() is as defined", state.get("pref_function") is not None
          and sql_reader._function_ok(state["pref_function"], sql_reader.PREF_ROW), state.get("pref_function"))
    check("every policed table has RLS on and the reader policy as wanted", not probs, probs)
    for t in ("food_log", "variants", "blood_test_results", "snpedia_annotations",
              "apple_health_samples", "apple_health_daily_totals", "apple_health_heart_rate_hourly",
              "apple_health_sleep_segments", "apple_health_sleep_sessions", "apple_health_sync_state",
              "glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context",
              "gratitude_entries", "media_recommendations"):
        pols = [p["name"] for p in state["policies"].get(t, [])]
        check(f"{t} has {sql_reader.POLICY}", t in policed and sql_reader.POLICY in pols, pols)
    conn.rollback()
    conn.close()


APP_URL = None


def _run():
    global APP_URL
    _refuse_unless_throwaway()
    _reset()
    APP_URL = _app_url()
    # Only now, and only for this process: the app modules read DATABASE_URL
    # at import, and it must be the throwaway database, never the shell's.
    os.environ["DATABASE_URL"] = APP_URL
    os.environ.setdefault("JWT_SECRET_KEY", "bootstrap-test-secret")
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
            if D._pg_conn is not None:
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
