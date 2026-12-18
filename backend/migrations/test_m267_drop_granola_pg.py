#!/usr/bin/env python3
"""Real Postgres upgrade test for m267_drop_granola (HUD-564).

Simulates upgrading a populated pre-m267 production database (with live rows
and RLS policies on granola_transcripts, granola_auth, and granola_oauth_state)
alongside a real kind='person' user with personal wiki rows.

Verifies:
  1. All 3 Granola tables exist at m266 with populated rows and RLS policies.
  2. m267 drops all 3 Granola tables and their indexes/policies cleanly.
  3. Running m267 a second time is idempotent.
  4. The person user and unrelated tables survive intact.
  5. app_rls + sql_reader upkeep leave rls_catalog clean (0 problems).

`M267_TEST_DATABASE_URL` names a superuser login on a local throwaway cluster
(scripts/pg-suite.sh provides one). Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("M267_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs M267_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: M267_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_m267_upgrade_test"
APP_ROLE = "hh_m267_app"
APP_PASSWORD = "hh-m267-app-pw"
GROUP = "hh_readers"

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:600]}")
        failures.append(name)


def _admin(db: str | None = None):
    if db:
        d = parse_dsn(URL)
        c = psycopg2.connect(
            dbname=db,
            user=d.get("user", "postgres"),
            password=d.get("password", ""),
            host=d.get("host"),
            port=d.get("port", "5432"),
        )
    else:
        c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _app_url() -> str:
    d = parse_dsn(URL)
    return (
        f"postgresql://{APP_ROLE}:{APP_PASSWORD}@"
        f"{d.get('host', 'localhost')}:{d.get('port', '5432')}/{TEST_DB}"
    )


def _refuse_unless_throwaway() -> None:
    for var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        if os.environ.get(var):
            sys.exit(f"FAIL: {var} is set; unset it before running.")
    d = parse_dsn(URL)
    if d.get("host", "") not in ("localhost", "127.0.0.1", "::1") or d.get("hostaddr") not in (None, "127.0.0.1", "::1"):
        sys.exit("FAIL: M267_TEST_DATABASE_URL must be a local throwaway cluster.")


def _drop_all() -> None:
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in (GROUP, "hh_app", "hh_auth", "hh_ops", APP_ROLE):
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
        if cur.fetchone():
            cur.execute(f"DROP ROLE {role}")
    c.close()


def main() -> int:
    _refuse_unless_throwaway()
    _drop_all()
    try:
        c = _admin()
        cur = c.cursor()
        cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD %s CREATEROLE", (APP_PASSWORD,))
        cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
        c.close()

        # Pre-seed schema_migrations with 267 so initial bootstrap stops at m266
        # with all 3 Granola tables present.
        pre = psycopg2.connect(_app_url())
        pre.autocommit = True
        pre.cursor().execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)")
        pre.cursor().execute("INSERT INTO schema_migrations (version) VALUES (267) ON CONFLICT DO NOTHING")
        pre.close()

        os.environ["DATABASE_URL"] = _app_url()
        os.environ.setdefault("JWT_SECRET_KEY", "m267-upgrade-test-secret-key-0123456789abcdef")
        from backend import database  # noqa: E402
        from backend.migrations import m267_drop_granola as m267  # noqa: E402
        from backend.services import app_rls, rls_catalog, sql_reader  # noqa: E402
        from mcp_server import dna_server  # noqa: E402

        with contextlib.redirect_stdout(io.StringIO()):
            database._get_pool()
        database.close_pools()

        conn = psycopg2.connect(_app_url())
        cur = conn.cursor()

        # 1. Verify all 3 Granola tables exist pre-m267.
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY(%s)",
            (list(m267.DROP_TABLES),),
        )
        present_before = {r[0] for r in cur.fetchall()}
        check("all 3 Granola tables exist at m266", present_before == set(m267.DROP_TABLES),
              sorted(set(m267.DROP_TABLES) - present_before))

        # 2. Seed a person user, unrelated wiki page, and rows + pre-m267 RLS policies
        #    on all 3 Granola tables.
        cur.execute(
            "INSERT INTO users (email, name, kind) VALUES ('alice@example.test', 'Alice', 'person') RETURNING id"
        )
        person_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO wiki_pages (user_id, title, content) VALUES (%s, 'Keep Me', 'Still here') RETURNING id",
            (person_id,),
        )
        page_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO granola_auth (user_id, refresh_token, access_token, client_id) "
            "VALUES (%s, 'rtok', 'atok', 'cid')",
            (person_id,),
        )
        cur.execute(
            "INSERT INTO granola_oauth_state (state, code_verifier, redirect_uri, user_id) "
            "VALUES ('st-1', 'cv-1', 'https://example.com/api/granola/oauth/callback', %s)",
            (person_id,),
        )
        cur.execute(
            "INSERT INTO granola_transcripts (id, user_id, title, notes_markdown, transcript_text) "
            "VALUES ('doc-1', %s, 'Standup', 'Notes', 'Transcript')",
            (person_id,),
        )
        for tbl in m267.DROP_TABLES:
            cur.execute(f"ALTER TABLE public.{tbl} ENABLE ROW LEVEL SECURITY")
            cur.execute(f"DROP POLICY IF EXISTS hh_pre_m267 ON public.{tbl}")
            cur.execute(
                f"CREATE POLICY hh_pre_m267 ON public.{tbl} FOR ALL TO hh_app "
                "USING (user_id = NULLIF(current_setting('hh.user_id', true), '')::integer)"
            )
        cur.execute("DELETE FROM schema_migrations WHERE version = 267")
        conn.commit()

        # 3. Run database._run_migrations(conn) for real discovery + version recording,
        #    then re-run m267.migrate(wrapper) to prove idempotency.
        wrapper = database.ConnectionWrapper(conn)
        with contextlib.redirect_stdout(io.StringIO()):
            database._run_migrations(conn)
            m267.migrate(wrapper)
        conn.commit()

        cur.execute("SELECT 1 FROM schema_migrations WHERE version = 267")
        check("schema_migrations recorded version 267", cur.fetchone() is not None)

        # 4. Verify all 3 Granola tables, their indexes, and their policies are gone.
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY(%s)",
            (list(m267.DROP_TABLES),),
        )
        leftover = [r[0] for r in cur.fetchall()]
        check("all 3 Granola tables dropped", not leftover, leftover)

        cur.execute(
            "SELECT tablename, indexname FROM pg_indexes WHERE schemaname = 'public' AND tablename = ANY(%s)",
            (list(m267.DROP_TABLES),),
        )
        leftover_indexes = cur.fetchall()
        check("all Granola indexes dropped", not leftover_indexes, leftover_indexes)

        cur.execute(
            "SELECT tablename, policyname FROM pg_policies WHERE tablename = ANY(%s)",
            (list(m267.DROP_TABLES),),
        )
        leftover_policies = cur.fetchall()
        check("all Granola RLS policies dropped", not leftover_policies, leftover_policies)

        # 5. Verify person user and unrelated data survived intact.
        cur.execute("SELECT email, kind FROM users WHERE id = %s", (person_id,))
        check("person user survived intact", cur.fetchone() == ("alice@example.test", "person"))
        cur.execute("SELECT title, content FROM wiki_pages WHERE id = %s", (page_id,))
        check("person wiki page survived intact", cur.fetchone() == ("Keep Me", "Still here"))

        # 6. Run app_rls + sql_reader upkeep and verify rls_catalog reports 0 problems.
        with contextlib.redirect_stdout(io.StringIO()):
            database._ensure_policies_on_owner(conn)
            sql_reader.forget_schema()
            dna_server.DATABASE_URL = _app_url()
            dna_server.prepare_sql_readers()
        conn.commit()

        cat = rls_catalog.read_catalog(cur)
        L = dna_server.reader_lists()
        expected, granted = rls_catalog.expected_policies(
            cat,
            owned=L["owned"],
            parent_owned=L["parent_owned"],
            shared=L["shared"],
            carried=L["carried"],
            gated=L["gated"],
            pref_gated=L["pref_gated"],
        )
        rels = {n: {"kind": r["kind"], "has_user_id": r["has_user_id"]} for n, r in cat["relations"].items()}
        app_wanted = app_rls.desired_from_lists(rels, L)
        superuser = parse_dsn(URL).get("user", "postgres")
        problems = rls_catalog.catalog_problems(
            cat,
            expected=expected,
            granted=granted,
            parent_owned=dna_server._SQL_PARENT_OWNED,
            privileged_ok={superuser},
            app_role=APP_ROLE,
            app=app_wanted,
        )
        check("rls_catalog clean after m267 + app_rls upkeep", not problems, problems)

        conn.close()
    finally:
        _drop_all()

    if failures:
        print(f"\n{len(failures)} failed: {failures}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
