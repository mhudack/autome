#!/usr/bin/env python3
"""Real Postgres upgrade test for m265_drop_team_and_tooling.

Simulates upgrading a populated pre-m265 production database (with live
pre-m265 RLS policies referencing agent_clients/agent_tokens, synthetic
agent/team users, agent/team wiki rows, and rows in all 15 dropped tables)
alongside a real kind='person' user with personal wiki pages, blocks, and
Claude AI notes.

Verifies:
  1. m265 drops all 15 tables, idx_team_pages_lower_title, obsolete RLS
     policies, and kind IN ('agent', 'team') users + their wiki rows.
  2. Running m265 a second time is idempotent.
  3. The person user and their wiki_pages, wiki_blocks, and wiki_ai_notes
     survive completely intact.
  4. app_rls.ensure() + sql_reader.ensure_schema() leave rls_catalog clean
     (0 problems) and hh_auth can still look up the surviving person in users.

`M265_TEST_DATABASE_URL` names a superuser login on a local throwaway cluster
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

URL = os.environ.get("M265_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs M265_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: M265_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_m265_upgrade_test"
APP_ROLE = "hh_m265_app"
APP_PASSWORD = "hh-m265-app-pw"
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
        sys.exit("FAIL: M265_TEST_DATABASE_URL must be a local throwaway cluster.")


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
        # 1. Create non-superuser app role and empty DB (matching production).
        c = _admin()
        cur = c.cursor()
        cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD %s CREATEROLE", (APP_PASSWORD,))
        cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
        c.close()

        # Pre-seed schema_migrations with 265 so initial bootstrap stops at m264
        # with all 15 team/tooling tables present.
        pre = psycopg2.connect(_app_url())
        pre.autocommit = True
        pre.cursor().execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)")
        pre.cursor().execute("INSERT INTO schema_migrations (version) VALUES (265) ON CONFLICT DO NOTHING")
        pre.close()

        os.environ["DATABASE_URL"] = _app_url()
        os.environ.setdefault("JWT_SECRET_KEY", "m265-upgrade-test-secret-key-0123456789abcdef")
        from backend import database  # noqa: E402
        from backend.migrations import m265_drop_team_and_tooling as m265  # noqa: E402
        from backend.services import app_rls, rls_catalog  # noqa: E402
        from mcp_server import dna_server  # noqa: E402

        with contextlib.redirect_stdout(io.StringIO()):
            database._get_pool()

        # Close pool connections so we can run DDL and verify cleanly.
        database.close_pools()

        conn = psycopg2.connect(_app_url())
        cur = conn.cursor()

        # Verify all 15 tables exist pre-m265.
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY(%s)",
            (list(m265.DROP_TABLES),),
        )
        present_before = {r[0] for r in cur.fetchall()}
        check("all 15 team/tooling tables exist at m264", present_before == set(m265.DROP_TABLES),
              sorted(set(m265.DROP_TABLES) - present_before))

        # 2. Install pre-m265 RLS policies referencing agent_clients & agent_tokens
        #    (matching what c0be8b53 had in production before upgrade).
        cur.execute("DROP POLICY IF EXISTS hh_auth_keyed ON public.users")
        cur.execute("""
            CREATE POLICY hh_auth_keyed ON public.users FOR ALL TO hh_auth
            USING (
                lower(email) = NULLIF(current_setting('hh.auth_email', true), '')
                OR EXISTS (SELECT 1 FROM public.agent_clients ac
                           WHERE ac.user_id = users.id
                             AND ac.client_id = NULLIF(split_part(current_setting('hh.auth_key', true), ':', 2), ''))
                OR EXISTS (SELECT 1 FROM public.agent_tokens at
                           WHERE at.user_id = users.id
                             AND at.jti = NULLIF(split_part(current_setting('hh.auth_key', true), ':', 2), ''))
            )
        """)
        cur.execute("""
            CREATE POLICY hh_app_principals ON public.users FOR SELECT TO hh_app
            USING (kind IN ('agent', 'team'))
        """)
        for t in ("wiki_pages", "wiki_blocks", "wiki_links"):
            cur.execute(f"DROP POLICY IF EXISTS hh_app_team_wiki_read ON public.{t}")
            cur.execute(f"DROP POLICY IF EXISTS hh_app_team_wiki_write ON public.{t}")
            cur.execute(f"CREATE POLICY hh_app_team_wiki_read ON public.{t} FOR SELECT TO hh_app USING (false)")
            cur.execute(f"CREATE POLICY hh_app_team_wiki_write ON public.{t} FOR ALL TO hh_app USING (false)")

        # 3. Seed a real person + synthetic agent + synthetic team rows, plus rows
        #    in all 15 dropped tables.
        cur.execute(
            "INSERT INTO users (email, name, kind) VALUES ('alice@example.test', 'Alice', 'person') RETURNING id"
        )
        person_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO users (email, name, kind, slug) "
            "VALUES ('agent-daniel@agents.invalid', 'Daniel', 'agent', 'daniel') RETURNING id"
        )
        agent_id = cur.fetchone()[0]
        cur.execute("SELECT id FROM users WHERE kind = 'team'")
        row = cur.fetchone()
        assert row is not None, "m212 should have seeded the team principal"
        team_id = row[0]

        # Person wiki page + block + Claude AI note (MUST SURVIVE).
        cur.execute(
            "INSERT INTO wiki_pages (user_id, title, content, mode) "
            "VALUES (%s, 'Personal Notes', 'Keep me', 'outline') RETURNING id",
            (person_id,),
        )
        person_page_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO wiki_blocks (page_id, user_id, content, position) "
            "VALUES (%s, %s, 'Personal bullet', 0) RETURNING id",
            (person_page_id, person_id),
        )
        person_block_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO wiki_ai_notes (page_id, user_id, content, author) "
            "VALUES (%s, %s, 'Claude personal note', 'claude') RETURNING id",
            (person_page_id, person_id),
        )
        person_ai_note_id = cur.fetchone()[0]

        # Agent diary page + block + link (MUST BE DELETED).
        cur.execute(
            "INSERT INTO wiki_pages (user_id, title, content, mode) "
            "VALUES (%s, '2026-12-10', 'Agent diary', 'outline') RETURNING id",
            (agent_id,),
        )
        agent_page_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO wiki_blocks (page_id, user_id, content, position) "
            "VALUES (%s, %s, 'Agent bullet', 0)",
            (agent_page_id, agent_id),
        )
        cur.execute(
            "INSERT INTO wiki_links (source_page_id, target_title, user_id) "
            "VALUES (%s, 'Some Target', %s)",
            (agent_page_id, agent_id),
        )

        # Team wiki page + team tables (MUST BE DELETED).
        cur.execute(
            "INSERT INTO wiki_pages (user_id, title, content, mode) "
            "VALUES (%s, 'Team Architecture', 'Team doc', 'outline') RETURNING id",
            (team_id,),
        )
        team_page_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO team_page_blocks (page_id, user_id, principal_kind, position, text_hash, author_kind, author_slug) "
            "VALUES (%s, %s, 'team', 0, 'deadbeef', 'agent', 'daniel')",
            (team_page_id, team_id),
        )
        cur.execute(
            "INSERT INTO team_page_revisions (page_id, user_id, principal_kind, content, author_kind, author_slug) "
            "VALUES (%s, %s, 'team', 'Team doc', 'agent', 'daniel')",
            (team_page_id, team_id),
        )
        cur.execute(
            "INSERT INTO team_write_log (author_slug) VALUES ('daniel')"
        )
        cur.execute(
            "INSERT INTO agent_clients (client_id, user_id, principal_kind, secret_hash, label, scopes) "
            "VALUES ('hh_agent_client_test', %s, 'agent', 'hash', 'daniel', 'wiki')",
            (agent_id,),
        )
        cur.execute(
            "INSERT INTO agent_tokens (jti, user_id, client_id, expires_at) "
            "VALUES ('jti-test-1', %s, 'hh_agent_client_test', now() + interval '10 minutes')",
            (agent_id,),
        )
        cur.execute(
            "INSERT INTO agent_enrollments (id, slug, label, user_code, poll_secret_hash, expires_at) "
            "VALUES ('enr-1', 'daniel', 'devbox', 'BCDFGHJK', 'psh', now() + interval '10 minutes')"
        )
        cur.execute(
            "INSERT INTO rituals (name, owner, schedule, timeout_s) "
            "VALUES ('weekly-digest', 'daniel', '0 9 * * 1', 120)"
        )
        cur.execute("INSERT INTO ritual_state (id, pause_all) VALUES (1, false) ON CONFLICT (id) DO NOTHING")
        cur.execute(
            "INSERT INTO ritual_runs (ritual_name, started_at, result) VALUES ('weekly-digest', now(), 'ok')"
        )
        cur.execute(
            "INSERT INTO ritual_alerts (ritual_name, kind, hour_key) "
            "VALUES ('weekly-digest', 'failed', '2026-12-11-11')"
        )
        cur.execute(
            "INSERT INTO ritual_budget_changes (scope) VALUES ('daily')"
        )
        cur.execute(
            "INSERT INTO rules_edits (path, base_commit, new_content, summary, status, author_user_id) "
            "VALUES ('CLAUDE.md', repeat('a', 40), 'body', 'seed', 'pending', %s)",
            (person_id,),
        )
        cur.execute(
            "INSERT INTO team_goals (id, vision, updated_by) VALUES (1, 'Ship cleanup', %s) "
            "ON CONFLICT (id) DO UPDATE SET vision = EXCLUDED.vision",
            (person_id,),
        )
        cur.execute(
            "INSERT INTO linear_agent_apps (role, application_id, client_id) "
            "VALUES ('daniel', 'app-1', 'lin-cid')"
        )
        cur.execute(
            "INSERT INTO linear_agent_events (delivery_id, role, action, session_id, issue_identifier) "
            "VALUES ('evt-1', 'daniel', 'created', 'sess-1', 'HUD-1')"
        )
        cur.execute("DELETE FROM schema_migrations WHERE version = 265")
        conn.commit()

        # 4. Run m265 twice (upgrade + idempotency check).
        wrapper = database.ConnectionWrapper(conn)
        with contextlib.redirect_stdout(io.StringIO()):
            m265.migrate(wrapper)
            m265.migrate(wrapper)
        cur.execute("INSERT INTO schema_migrations (version) VALUES (265) ON CONFLICT DO NOTHING")
        conn.commit()

        # 5. Assert dropped tables, index, policies, and agent/team rows are gone.
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY(%s)",
            (list(m265.DROP_TABLES),),
        )
        leftover_tables = [r[0] for r in cur.fetchall()]
        check("all 15 team/tooling tables dropped", not leftover_tables, leftover_tables)

        cur.execute("SELECT 1 FROM pg_indexes WHERE schemaname = 'public' AND indexname = 'idx_team_pages_lower_title'")
        check("idx_team_pages_lower_title dropped", cur.fetchone() is None)

        cur.execute(
            "SELECT count(*) FROM users WHERE kind IN ('agent', 'team')"
        )
        check("synthetic agent/team users deleted", cur.fetchone()[0] == 0)

        cur.execute("SELECT count(*) FROM wiki_pages WHERE id IN (%s, %s)", (agent_page_id, team_page_id))
        check("agent and team wiki pages deleted", cur.fetchone()[0] == 0)

        cur.execute("SELECT count(*) FROM wiki_blocks WHERE page_id = %s", (agent_page_id,))
        check("agent wiki blocks cascade-deleted", cur.fetchone()[0] == 0)

        cur.execute("SELECT count(*) FROM wiki_links WHERE source_page_id = %s", (agent_page_id,))
        check("agent wiki links cascade-deleted", cur.fetchone()[0] == 0)

        # 6. Assert person user + personal wiki + Claude AI note survived intact.
        cur.execute("SELECT email, kind FROM users WHERE id = %s", (person_id,))
        check("person user survived intact", cur.fetchone() == ("alice@example.test", "person"))

        cur.execute("SELECT title, content FROM wiki_pages WHERE id = %s", (person_page_id,))
        check("person wiki page survived intact", cur.fetchone() == ("Personal Notes", "Keep me"))

        cur.execute("SELECT content FROM wiki_blocks WHERE id = %s", (person_block_id,))
        check("person wiki block survived intact", cur.fetchone() == ("Personal bullet",))

        cur.execute("SELECT content, author FROM wiki_ai_notes WHERE id = %s", (person_ai_note_id,))
        check("person Claude AI note survived intact", cur.fetchone() == ("Claude personal note", "claude"))

        # 7. Run app_rls + sql_reader upkeep (same sequence as database.py boot)
        #    and verify rls_catalog reports zero problems and hh_auth can look up Alice.
        from backend.services import sql_reader  # noqa: E402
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
        check("rls_catalog clean after m265 + app_rls upkeep", not problems, problems)

        # Verify hh_auth can still look up Alice using hh.auth_email.
        app_rls.ensure_runtime_logins(conn)
        auth_url = app_rls.role_dsn(_app_url(), "hh_auth")
        auth_conn = psycopg2.connect(auth_url)
        auth_cur = auth_conn.cursor()
        auth_cur.execute("SELECT set_config('hh.auth_email', 'alice@example.test', true)")
        auth_cur.execute("SELECT set_config('hh.auth_key', '', true)")
        auth_cur.execute("SELECT id, email FROM public.users")
        rows = auth_cur.fetchall()
        auth_conn.rollback()
        auth_conn.close()
        check("hh_auth looks up surviving person after m265 + upkeep", rows == [(person_id, "alice@example.test")], rows)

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
