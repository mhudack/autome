#!/usr/bin/env python3
"""One person's reader role cannot read another person's rows — on a real
Postgres, not a fake cursor (HUD-86).

test_sql_reader.py pins the SQL that sql_reader emits;
mcp_server/test_sql_reader_dispatch.py pins that run_sql_query reaches it.
This file is the part neither can show: that the policies and grants, as the
app configures them, actually keep two people apart when the database
enforces them. Until it existed the only proof was a run against prod.

What it does, against a throwaway cluster:

  1. creates a non-superuser app role with CREATEROLE — the shape of prod's
     `fulldna` role since Oct 2026 — and a fresh database it owns;
  2. bootstraps that database with the app's own schema and migrations
     (backend/database.py), as that role;
  3. seeds two people: food_log (owned), blood_test_reports/_results
     (parent-owned), variants plus snpedia_annotations (carried);
  4. runs `_ensure_reader` — sql_reader.ensure_schema and ensure_role with
     the table lists dna_server really uses — for both;
  5. asserts person 1's reader sees exactly person 1's rows, and that
     query_to_xml, pg_stats/pg_statistic, SET ROLE and writes don't get
     around it; then the same through run_sql_query and describe_table;
  6. deletes person 1 (HUD-34): their rows and reader role go, person 2's
     reader still works, and the live schema has no table the deletion
     classification doesn't know.
  7. APOE (HUD-66): each person carries rs429358 and has a user_apoe row
     and an Alzheimer's score. Their own rows are visible only while their
     OWN `genome.apoe_disclosure` is "show"; the other person's choice
     changes nothing, and a reader can't change their own from a query.
  8. HUD-94: makes each unsafe state for real — another permissive policy
     for one person's role, a reader role with BYPASSRLS or an extra
     membership, a policed table owned by someone else, stray grants, an
     unpinned hh_reader_id(), RLS turned off after the verdict was cached —
     and asserts the query is refused (or, for CREATE on schema public,
     warned about), and that the good state passes again afterwards.

Dropping a policy, granting a table plainly, or moving a table to the wrong
list makes this red.

HOW IT IS OPTED INTO — read this before touching the exit codes
---------------------------------------------------------------
It runs only against `RLS_TEST_DATABASE_URL`, never the ambient
`DATABASE_URL`: it creates and drops roles, which are cluster-wide, and a
shell's DATABASE_URL may well point at production. The URL must be a
superuser (or CREATEROLE + CREATEDB) login on localhost; anything else is
refused. CI's `rls` job (.github/workflows/tests.yml) sets it, with a
postgres:16 service container.

With the variable unset, the house rule applies — a test that cannot run is
a failure, not a skip — so it exits 1. The one exception is discovery by
./scripts/test.sh, which exports `FULLDNA_TEST_SUITE=1`: there it prints
"needs RLS_TEST_DATABASE_URL; run in CI" and exits 0, so the suite stays
green on a laptop with no database. The `rls` job runs this file directly,
without that marker, so a job that lost its URL fails rather than passing.

Locally:

  docker run -d --rm --name rls-pg -e POSTGRES_PASSWORD=pw -p 55432:5432 postgres:16
  RLS_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55432/postgres \\
      .venv/bin/python backend/services/test_sql_reader_rls.py
  docker stop rls-pg
"""

import base64
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

URL = os.environ.get("RLS_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs RLS_TEST_DATABASE_URL; run in CI (tests.yml job 'rls')")
        sys.exit(0)
    print("FAIL: RLS_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_rls_test"
APP_ROLE = "hh_rls_app"
APP_PASSWORD = "hh-rls-app"
MARKER = "created by backend/services/test_sql_reader_rls.py"
P1, P2 = 900001, 900002   # ids nobody real has, in case a role name collides
OTHER_ROLE = "hh_rls_other"   # a role that is neither the app nor a reader (HUD-94)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:300]}")
        failures.append(name)


def _app_url():
    """A postgresql:// URL, as prod's DATABASE_URL is. (A keyword DSN once
    took the get_db() path, the owner's connection, past every policy; the
    dispatch now recognizes SQLite instead of Postgres, so it fails closed.
    That is how the first run of this file found it.)"""
    d = parse_dsn(URL)
    return (f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{d.get('host', 'localhost')}:"
            f"{d.get('port', '5432')}/{TEST_DB}")


def _refuse_unless_throwaway():
    dsn = parse_dsn(URL)
    host = dsn.get("host", "")
    # libpq connects to hostaddr when it is set, whatever host says.
    if dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
        sys.exit("FAIL: RLS_TEST_DATABASE_URL sets hostaddr to somewhere other than "
                 "loopback; this test only runs against a local throwaway cluster.")
    if host not in ("localhost", "127.0.0.1", "::1"):
        sys.exit(f"FAIL: RLS_TEST_DATABASE_URL host is {host!r}; this test drops roles and "
                 "will only run against a local throwaway cluster.")
    conn = psycopg2.connect(URL)
    try:
        cur = conn.cursor()
        # A cluster with a reader group this file didn't make is somebody's
        # real database (a `fly proxy` to prod is also localhost). Refuse it.
        cur.execute("SELECT shobj_description(oid, 'pg_authid') FROM pg_roles "
                    "WHERE rolname = 'hh_readers'")
        row = cur.fetchone()
        if row and row[0] != MARKER:
            sys.exit("FAIL: this cluster already has an hh_readers role this test did not "
                     "create. Point RLS_TEST_DATABASE_URL at a throwaway Postgres.")
        # Any database beyond the stock ones and this test's own is somebody's
        # data (staging, a proxied cluster without the reader group yet).
        cur.execute("SELECT datname FROM pg_database WHERE datname NOT IN "
                    "('postgres', 'template0', 'template1', %s)", (TEST_DB,))
        others = [r[0] for r in cur.fetchall()]
        if others:
            sys.exit(f"FAIL: this cluster holds other databases ({', '.join(others)}). "
                     "Point RLS_TEST_DATABASE_URL at a throwaway Postgres.")
    finally:
        conn.close()


def _reset():
    """Drop what a previous run left, then make the app role and database."""
    _drop_all()
    conn = psycopg2.connect(URL)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN CREATEROLE NOSUPERUSER PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    conn.close()


def _drop():
    try:
        _drop_all()
    except Exception as e:  # cleanup must not hide the result
        print(f"  (cleanup: {e})")


def _drop_all():
    conn = psycopg2.connect(URL)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    for role in (f"hh_reader_{P1}", f"hh_reader_{P2}", "hh_readers", OTHER_ROLE, APP_ROLE):
        cur.execute(f"DROP ROLE IF EXISTS {role}")
    conn.close()


APP_URL = None


def _bootstrap():
    """The app's own schema and migrations, as the app role."""
    import contextlib
    import io
    from backend import database
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        database._get_pool()
    database._pool.closeall()
    database._pool = None
    # ~170 migrations print as they go; keep only what went wrong. There
    # should be nothing: backend/test_fresh_database_bootstrap.py fails on
    # any skipped statement or failed migration (HUD-72).
    lines = log.getvalue().splitlines()
    for line in lines:
        if "failed" in line.lower() or "skipped" in line.lower():
            print(f"  {line.strip()}")
    print(f"  {sum('applied successfully' in l for l in lines)} migrations applied")


def _seed():
    conn = psycopg2.connect(APP_URL)
    cur = conn.cursor()
    for uid, tag in ((P1, "p1"), (P2, "p2")):
        cur.execute("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"{tag}@rls.test"))
        cur.execute("INSERT INTO food_log (user_id, log_date, meal, food_name) "
                    "VALUES (%s, '2026-10-01', 'lunch', %s)", (uid, f"{tag}-food"))
        cur.execute("INSERT INTO blood_test_reports (user_id, test_date, lab_name) "
                    "VALUES (%s, '2026-10-01', %s) RETURNING id", (uid, f"{tag}-lab"))
        report = cur.fetchone()[0]
        cur.execute("INSERT INTO blood_test_results (report_id, biomarker_name, value) "
                    "VALUES (%s, %s, 1.0)", (report, f"{tag}-marker"))
        rsid = f"rs{uid}"
        cur.execute("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, rsid) "
                    "VALUES (%s, 'chr1', %s, 'A', 'G', '0/1', %s)", (uid, uid, rsid))
        cur.execute("INSERT INTO snpedia_annotations (rsid, summary) VALUES (%s, %s)",
                    (rsid, f"{tag}-snp"))
        # Apple Health (HUD-25): a raw sample and a derived sleep session.
        cur.execute("INSERT INTO apple_health_samples (user_id, hk_uuid, metric, start_at, end_at, "
                    "day, value, unit, source_name) VALUES (%s, %s, 'hrv_sdnn', now(), now(), "
                    "'2026-10-01', 50, 'ms', %s)", (uid, f"{tag}-uuid", f"{tag}-watch"))
        cur.execute("INSERT INTO apple_health_sleep_sessions (user_id, day, source_bundle_id, "
                    "source_name, start_at, end_at) VALUES (%s, '2026-10-01', 'com.apple.x', %s, "
                    "now(), now())", (uid, f"{tag}-sleep"))
        # HUD-66: an APOE site, the stored call and an Alzheimer's score.
        cur.execute("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, rsid) "
                    "VALUES (%s, 'chr19', 44908684, 'T', 'C', '0/1', 'rs429358')", (uid,))
        # An ε2 proxy with no ID (rs1065853, r² 1.00 with rs7412), by position.
        cur.execute("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, rsid) "
                    "VALUES (%s, 'chr19', 44909976, 'G', 'T', '0/1', '.') RETURNING id", (uid,))
        proxy = cur.fetchone()[0]
        # A binding to it (no rsID on the row), and one with Alzheimer's text
        # at a site outside the region.
        cur.execute("SELECT id FROM variants WHERE user_id = %s AND rsid = %s", (uid, rsid))
        plain = cur.fetchone()[0]
        cur.execute("INSERT INTO user_allele_matches (user_id, source, variant_id, source_id, strand, summary) "
                    "VALUES (%s, 'snpedia', %s, 0, 'forward', %s), (%s, 'snpedia', %s, 0, 'forward', %s), "
                    "(%s, 'snpedia', %s, 0, 'forward', %s)",
                    (uid, proxy, f"{tag}-proxy-page", uid, plain, f"{tag}-ApoE4 Alzheimer page",
                     uid, plain, f"{tag}-plain-page"))
        cur.execute("INSERT INTO user_gene_variant_counts (user_id, symbol, variant_count) VALUES (%s, 'TOMM40', 2)",
                    (uid,))
        cur.execute("INSERT INTO user_apoe (user_id, diplotype, status) VALUES (%s, %s, 'called')",
                    (uid, f"{tag}-e3/e4"))
        cur.execute("INSERT INTO prs_scores (user_id, pgs_id, trait, run_id, config_hash, genome_version) "
                    "VALUES (%s, 'PGS000334', %s, 'rls', 'rls', 'rls')",
                    (uid, f"{tag}-alz"))
        # Support (HUD-68): a thread, an operator reply (written by person
        # 2's id as the operator, owned by this person), a grant, a logged
        # read, a screenshot row and a draft. Each row is the OWNER's.
        cur.execute("INSERT INTO support_requests (user_id, kind, entry, ref_table, ref_id) "
                    "VALUES (%s, 'problem', 'record', 'blood_test_reports', %s) RETURNING id", (uid, report))
        req = cur.fetchone()[0]
        cur.execute("INSERT INTO support_messages (user_id, request_id, author, body) "
                    "VALUES (%s, %s, 'person', %s)", (uid, req, f"{tag}-support-msg"))
        cur.execute("INSERT INTO support_messages (user_id, request_id, author, author_operator_id, body) "
                    "VALUES (%s, %s, 'operator', %s, %s)", (uid, req, P1 + P2 - uid, f"{tag}-support-reply"))
        cur.execute("INSERT INTO support_grants (user_id, request_id, scope, ref_table, ref_id, expires_at) "
                    "VALUES (%s, %s, 'record', 'blood_test_reports', %s, now() + interval '7 days') "
                    "RETURNING id", (uid, req, report))
        grant = cur.fetchone()[0]
        cur.execute("INSERT INTO support_access_log (user_id, request_id, grant_id, author_operator_id, "
                    "table_name, record_id, row_count) VALUES (%s, %s, %s, %s, %s, '1', 1)",
                    (uid, req, grant, P1 + P2 - uid, f"{tag}-support-log"))
        cur.execute("INSERT INTO support_attachments (user_id, request_id, file_path, content_type, "
                    "size_bytes, width, height) VALUES (%s, %s, %s, 'image/png', 1, 1, 1)",
                    (uid, req, f"/data/uploads/{tag}-support-shot.png"))
        cur.execute("INSERT INTO support_drafts (id, user_id, kind, body, content_hash, expires_at) "
                    "VALUES (%s, %s, 'idea', %s, 'h', now() + interval '1 day')",
                    (f"{tag}-draft-id-0000000000", uid, f"{tag}-support-draft"))
        # Opt-in to support replies by email in full (HUD-118).
        cur.execute("INSERT INTO support_email_consents (user_id, consent_version) VALUES (%s, %s)",
                    (uid, f"{tag}-email-consent"))
        # GLP-1 tracking (HUD-140): one row in each table.
        cur.execute("INSERT INTO glp1_regimens (user_id, drug_id, route, dose_mg, schedule, weekday, started_on) "
                    "VALUES (%s, 'ozempic_inj', 'injection', 1, 'weekly', 0, '2026-09-07') RETURNING id", (uid,))
        reg = cur.fetchone()[0]
        cur.execute("INSERT INTO glp1_doses (user_id, client_id, regimen_id, status, taken_at, tz, local_date, "
                    "dose_mg, note) VALUES (%s, gen_random_uuid(), %s, 'taken', now(), 'UTC', '2026-09-07', 1, %s)",
                    (uid, reg, f"{tag}-glp1-note"))
        cur.execute("INSERT INTO glp1_symptoms (user_id, local_date, symptom, severity) "
                    "VALUES (%s, '2026-09-08', 'nausea', %s)", (uid, 1 if uid == P1 else 2))
        cur.execute("INSERT INTO glp1_context (user_id, kind) VALUES (%s, 'insulin_or_sulfonylurea')", (uid,))
        # Gratitude journal (HUD-320).
        cur.execute("INSERT INTO gratitude_entries (user_id, entry_date, items) VALUES (%s, '2026-09-08', %s::jsonb)",
                    (uid, '["%s-gratitude", "", ""]' % tag))
        # Books, movies and TV recommendations (HUD-392).
        cur.execute("INSERT INTO media_recommendations (user_id, media_type, title) VALUES (%s, 'book', %s)",
                    (uid, f"{tag}-book"))
        # Terms and privacy acceptance (HUD-62).
        cur.execute("INSERT INTO legal_acceptances (user_id, document, version, source) "
                    "VALUES (%s, 'terms', %s, 'web')", (uid, f"{tag}-terms-v"))
    # Reference rows nobody carries: no reader should see them.
    cur.execute("INSERT INTO snpedia_annotations (rsid, summary) VALUES ('rs1', 'nobody-snp')")
    conn.commit()
    conn.autocommit = True
    for t in ("food_log", "blood_test_results", "blood_test_reports", "snpedia_annotations"):
        cur.execute(f"ANALYZE {t}")
    conn.close()


def _one_col(conn, sql, params=None):
    cur = conn.cursor()
    cur.execute(sql, params)
    rows = cur.fetchall()
    return sorted(str(list(r.values())[0] if isinstance(r, dict) else r[0]) for r in rows)


def _refused(conn, sql, sqlstate="42501"):
    """True when the statement is refused with `sqlstate` (default 42501,
    insufficient privilege), so a missing table or a typo can't pass as a
    refusal. sqlstate=None accepts any error. Leaves the connection usable."""
    try:
        conn.cursor().execute(sql)
        conn.rollback()
        return False
    except psycopg2.Error as e:
        conn.rollback()
        return sqlstate is None or e.pgcode == sqlstate


def _checks():
    import dna_server as D
    from backend.services import sql_reader
    D.DATABASE_URL = APP_URL

    D._ensure_reader(P1)
    D._ensure_reader(P2)
    # Stamp the group so a re-run can tell this cluster is ours.
    admin = psycopg2.connect(URL)
    admin.autocommit = True
    admin.cursor().execute(f"COMMENT ON ROLE hh_readers IS '{MARKER}'")
    admin.close()

    print("the roles")
    owner = psycopg2.connect(APP_URL)
    cur = owner.cursor()
    cur.execute("SELECT rolname, rolsuper, rolbypassrls, rolcreaterole FROM pg_roles "
                "WHERE rolname IN (%s, %s, %s)", (f"hh_reader_{P1}", f"hh_reader_{P2}", APP_ROLE))
    roles = {r[0]: r[1:] for r in cur.fetchall()}
    check("readers are neither superuser nor BYPASSRLS nor CREATEROLE",
          roles.get(f"hh_reader_{P1}") == (False, False, False)
          and roles.get(f"hh_reader_{P2}") == (False, False, False), roles)
    check("the app role is not a superuser (as in prod)", roles.get(APP_ROLE, (True,))[0] is False, roles)
    # Not vacuous: the owner sees both people, and its stats name person 2.
    check("the owner sees both people's food_log rows",
          _one_col(owner, "SELECT food_name FROM food_log") == ["p1-food", "p2-food"])
    cur.execute("SELECT row_to_json(s)::text FROM pg_stats s WHERE tablename = 'food_log'")
    check("ANALYZE left stats that mention person 2 (so the pg_stats check means something)",
          any("p2-food" in r[0] for r in cur.fetchall()))
    owner.close()
    _password_checks()

    for me, them, mine, theirs in ((P1, P2, "p1", "p2"), (P2, P1, "p2", "p1")):
        print(f"person {me}'s reader")
        with sql_reader.reader_connection(APP_URL, me) as r:
            check("session_user is the person's role",
                  _one_col(r, "SELECT session_user") == [f"hh_reader_{me}"])
            check("owned (food_log): only my rows",
                  _one_col(r, "SELECT food_name FROM food_log") == [f"{mine}-food"])
            check("owned, asking for theirs by id: nothing",
                  _one_col(r, "SELECT food_name FROM food_log WHERE user_id = %s", (them,)) == [])
            # HUD-43: digest bodies hold the person's own numbers for 30 days.
            # The outbox and the unsubscribe list must stay out of the reader.
            for table in ("email_outbox", "email_preferences"):
                try:
                    _one_col(r, f"SELECT 1 FROM {table} LIMIT 1")
                    check(f"the reader can't read {table}", False)
                except psycopg2.Error as e:
                    r.rollback()
                    check(f"the reader can't read {table}", "permission denied" in str(e), str(e)[:200])
            check("owned (blood_test_reports): only my rows",
                  _one_col(r, "SELECT lab_name FROM blood_test_reports") == [f"{mine}-lab"])
            check("parent-owned (blood_test_results): only my rows",
                  _one_col(r, "SELECT biomarker_name FROM blood_test_results") == [f"{mine}-marker"])
            check("carried (snpedia_annotations): only what I carry",
                  _one_col(r, "SELECT summary FROM snpedia_annotations") == [f"{mine}-snp"])
            # No preference rows yet: APOE is hidden ("ask"), the rest is not.
            check("variants: only mine, APOE hidden", _one_col(r, "SELECT rsid FROM variants") == [f"rs{me}"])
            check("owned (apple_health_samples): only my rows",
                  _one_col(r, "SELECT source_name FROM apple_health_samples") == [f"{mine}-watch"])
            check("owned (apple_health_sleep_sessions): only my rows",
                  _one_col(r, "SELECT source_name FROM apple_health_sleep_sessions") == [f"{mine}-sleep"])

            # Support (HUD-68): every table is the owner's alone, operator
            # replies included.
            check("support_messages: only my thread, our reply included",
                  _one_col(r, "SELECT body FROM support_messages")
                  == sorted([f"{mine}-support-msg", f"{mine}-support-reply"]))
            check("support_requests: only mine", len(_one_col(r, "SELECT id FROM support_requests")) == 1)
            check("support_access_log: only reads of my records",
                  _one_col(r, "SELECT table_name FROM support_access_log") == [f"{mine}-support-log"])
            check("support_attachments: only mine",
                  _one_col(r, "SELECT file_path FROM support_attachments")
                  == [f"/data/uploads/{mine}-support-shot.png"])
            check("support_drafts: only mine", _one_col(r, "SELECT body FROM support_drafts") == [f"{mine}-support-draft"])
            check("support_grants: only mine", len(_one_col(r, "SELECT id FROM support_grants")) == 1)
            check("support_email_consents: only mine",
                  _one_col(r, "SELECT consent_version FROM support_email_consents") == [f"{mine}-email-consent"])
            check("legal_acceptances: only mine",
                  _one_col(r, "SELECT version FROM legal_acceptances") == [f"{mine}-terms-v"])
            sx = "".join(_one_col(r, "SELECT query_to_xml('select body from support_messages union all "
                                     "select body from support_drafts union all select table_name from "
                                     "support_access_log', true, false, '')"))
            check("query_to_xml over the support tables: mine only",
                  f"{mine}-support-msg" in sx and theirs + "-support" not in sx, sx)

            xml = "".join(_one_col(r, "SELECT query_to_xml('select food_name from food_log "
                                      "union all select biomarker_name from blood_test_results "
                                      "union all select summary from snpedia_annotations', "
                                      "true, false, '')"))
            check("query_to_xml runs under the same policies",
                  f"{mine}-food" in xml and theirs not in xml, xml)

            stats = "".join(_one_col(r, "SELECT row_to_json(s)::text FROM pg_stats s WHERE "
                                        "tablename IN ('food_log', 'blood_test_results', "
                                        "'blood_test_reports', 'snpedia_annotations')"))
            check("pg_stats shows no values from RLS tables", theirs not in stats, stats)
            check("pg_statistic is refused", _refused(r, "SELECT * FROM pg_statistic"))
            check("an ungranted table (users) is refused", _refused(r, "SELECT * FROM users"))
            # Cost telemetry (HUD-38) is operator-only: denied, so never granted.
            for t in ("usage_events", "usage_storage_snapshots"):
                check(f"{t} is refused", _refused(r, f"SELECT * FROM {t}"))
            check("SET ROLE to the app role is refused", _refused(r, f"SET ROLE {APP_ROLE}"))
            check("SET SESSION AUTHORIZATION is refused",
                  _refused(r, f"SET SESSION AUTHORIZATION {APP_ROLE}"))
            check("SET row_security = off doesn't help",
                  _refused(r, "SET row_security = off; SELECT food_name FROM food_log", None))
            # In a read-write transaction, so it's the missing grant that
            # refuses the write, not the session being read-only.
            check("writes are refused for lack of a grant",
                  _refused(r, "COMMIT; BEGIN READ WRITE; "
                              "INSERT INTO food_log (user_id, log_date, meal, food_name) "
                              f"VALUES ({me}, '2026-10-02', 'x', 'x')"))

    _apoe_checks()
    _glp1_checks()
    _gratitude_checks()
    _recommendation_checks()
    _hud109_checks()
    _hardening_checks()

    print("through the tools, as person 1")
    D.set_caller_email("p1@rls.test", P1)
    out = D.run_sql_query("SELECT session_user AS who")
    check("run_sql_query runs as person 1's reader role", f'"hh_reader_{P1}"' in out, out)
    out = D.run_sql_query("SELECT food_name FROM food_log")
    check("run_sql_query: my rows", "p1-food" in out and "p2-food" not in out, out)
    out = D.run_sql_query(f"SELECT biomarker_name FROM blood_test_results")
    check("run_sql_query, parent-owned: my rows", "p1-marker" in out and "p2-marker" not in out, out)
    out = D.run_sql_query("SELECT query_to_xml('select food_name from food_log', true, false, '')")
    check("run_sql_query with query_to_xml: mine, nothing of person 2's",
          "p1-food" in out and "p2-food" not in out, out)
    import json
    desc = json.loads(D.describe_table("food_log"))
    check("describe_table counts my rows only", desc.get("your_rows") == 1, desc)

    # HUD-98: the caller's literals reach the server as written. `%s` inside
    # a pattern was read as a placeholder (IndexError) and `?` — jsonb's
    # operators included — was rewritten to one.
    print("literals with % and ? (HUD-98)")

    def rows_of(out):
        try:
            return json.loads(out)["rows"]
        except Exception:
            return out

    rows = rows_of(D.run_sql_query(
        "SELECT food_name, '%statin%' AS pat, '%s' AS s, '50%' AS pct, '?' AS q, "
        "'{\"a\": 1}'::jsonb ? 'a' AS has_a, '{\"a\": 1}'::jsonb ?| array['a', 'b'] AS any_ab, "
        "'{\"a\": 1}'::jsonb ?& array['a', 'b'] AS all_ab, $$100% ? %s$$ AS dq "
        "FROM food_log /* 5% ? %s */ -- 10%s ?\n"
        "WHERE food_name NOT ILIKE '%statin%' AND food_name ILIKE '%food%'"))
    check("literals, jsonb operators, comments, dollar quotes: verbatim, my row only",
          rows == [{"food_name": "p1-food", "pat": "%statin%", "s": "%s", "pct": "50%", "q": "?",
                    "has_a": True, "any_ab": True, "all_ab": False, "dq": "100% ? %s"}], rows)
    rows = rows_of(D.run_sql_query(
        "WITH f AS (SELECT food_name FROM food_log WHERE food_name LIKE '%s%' OR food_name LIKE '%-food') "
        "SELECT f.food_name, r.lab_name FROM f, blood_test_reports r "
        "JOIN blood_test_results b ON b.report_id = r.id WHERE r.lab_name LIKE '%lab%'"))
    check("a CTE and three scoped tables with % patterns: only my rows",
          rows == [{"food_name": "p1-food", "lab_name": "p1-lab"}], rows)
    rows = rows_of(D.run_sql_query(
        "SELECT summary FROM user_allele_matches WHERE summary ILIKE '%plain%' AND summary <> '%s?'"))
    check("an APOE-gated table (its gate has LIKE patterns of its own) with % and ?: my row",
          rows == [{"summary": "p1-plain-page"}], rows)

    # A real psycopg2 connection error names the host and port; the caller
    # gets a generic error and the detail goes to the log (HUD-93).
    print("a connection that fails")
    host = parse_dsn(URL).get("host", "localhost")
    D.DATABASE_URL = f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{host}:1/{TEST_DB}"
    try:
        out = D.run_sql_query("SELECT food_name FROM food_log")
        check("run_sql_query: the generic error", out == f"SQL Error: {D.SqlUnavailable.MESSAGE}", out)
        check("run_sql_query: no host or port", host not in out and ":1" not in out
              and "port" not in out.lower(), out)
        out = D.list_tables()
        check("list_tables: the generic error", out == f"Error: {D.SqlUnavailable.MESSAGE}", out[:300])
    finally:
        D.DATABASE_URL = APP_URL


def _stored_password(role):
    """pg_authid.rolpassword, which only a superuser can read."""
    su = _su()
    try:
        cur = su.cursor()
        cur.execute("SELECT rolpassword FROM pg_authid WHERE rolname = %s", (role,))
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        su.close()


def _password_checks():
    """HUD-110: ensure_role sends a SCRAM verifier, Postgres stores it as
    given whatever password_encryption says, and the reader still logs in
    with the derived password."""
    from backend.services import sql_reader
    print("reader passwords (HUD-110)")
    for uid in (P1, P2):
        stored = _stored_password(f"hh_reader_{uid}") or ""
        salt = stored.split("$")[1].split(":")[1] if stored.count("$") == 2 else ""
        check(f"hh_reader_{uid}: stored as SCRAM-SHA-256, 4096 iterations",
              stored.startswith("SCRAM-SHA-256$4096:"), stored[:20])
        check(f"hh_reader_{uid}: the verifier of the derived password",
              bool(salt) and stored == sql_reader.scram_verifier(
                  sql_reader._password(uid), base64.b64decode(salt)))
    # The checks above would also pass had the plaintext been sent and hashed
    # by the server. This one can't: under md5, a plaintext is stored as an
    # md5 hash, so a SCRAM value afterwards means the client sent a verifier.
    before = _stored_password(f"hh_reader_{P1}")
    app = psycopg2.connect(APP_URL)
    try:
        app.cursor().execute("SET password_encryption = 'md5'")
        with sql_reader._lock:
            sql_reader._ensured_roles.discard(P1)
        sql_reader.ensure_role(app, P1)
    finally:
        app.close()
    after = _stored_password(f"hh_reader_{P1}") or ""
    check("under password_encryption = md5: still a SCRAM verifier", after.startswith("SCRAM-SHA-256$"),
          after[:20])
    check("re-set with a fresh salt", after != before)
    with sql_reader.reader_connection(APP_URL, P1) as r:
        check("and the reader logs in with the derived password",
              _one_col(r, "SELECT session_user") == [f"hh_reader_{P1}"])


def _su():
    """A superuser connection to the test database, for states the app's
    role can't make (or can't undo)."""
    d = parse_dsn(URL)
    c = psycopg2.connect(**{**d, "dbname": TEST_DB})
    c.autocommit = True
    return c


def _as(conn, *stmts):
    cur = conn.cursor()
    for s in stmts:
        cur.execute(s)


def _verdict(uid=P1, forget=True):
    """None when person `uid`'s query may run, else the ReaderSchemaUnsafe
    that refused it — through dna_server._ensure_reader, as the query path."""
    import dna_server as D
    from backend.services import sql_reader
    if forget:
        sql_reader.forget_schema()
    try:
        D._ensure_reader(uid)
        return None
    except sql_reader.ReaderSchemaUnsafe as e:
        return e


def _tool_refused():
    import dna_server as D
    D.set_caller_email("p1@rls.test", P1)
    out = D.run_sql_query("SELECT food_name FROM food_log")
    return "not run" in out and "p1-food" not in out, out


def _refused_then_fine(name, bad, undo, conn):
    """Make `bad`, assert the query is refused (directly and through the
    tool), undo it, assert it runs again."""
    _as(conn, *bad)
    try:
        e = _verdict()
        check(f"{name}: refused", e is not None, "ran")
        ok, out = _tool_refused()
        check(f"{name}: run_sql_query refuses too", ok, out)
    finally:
        _as(conn, *undo)
    e = _verdict()
    check(f"{name}: undone, queries run again", e is None, e)


def _hardening_checks():
    """HUD-94: each check against a real catalog."""
    import dna_server as D
    from backend.services import sql_reader
    print("hardening (HUD-94)")
    app = psycopg2.connect(APP_URL)
    app.autocommit = True
    su = _su()
    _as(su, f"CREATE ROLE {OTHER_ROLE} NOLOGIN")
    check("the good state passes", _verdict() is None)
    check("and stock Postgres 16 gives PUBLIC no CREATE on public: no warning",
          sql_reader.last_warnings == [], sql_reader.last_warnings)

    # 1. Any other permissive SELECT/ALL policy, whatever its roles.
    print(" another permissive policy")
    _as(app, f"CREATE POLICY hud94_one ON food_log FOR SELECT TO hh_reader_{P2} USING (true)")
    with sql_reader.reader_connection(APP_URL, P2) as r:
        check("(not vacuous: with it, person 2's reader reads person 1's rows)",
              "p1-food" in _one_col(r, "SELECT food_name FROM food_log"))
    _as(app, "DROP POLICY hud94_one ON food_log")
    _refused_then_fine("a permissive policy for one person's role",
                       [f"CREATE POLICY hud94_one ON food_log FOR SELECT TO hh_reader_{P2} USING (true)"],
                       ["DROP POLICY hud94_one ON food_log"], app)
    _refused_then_fine("a permissive FOR ALL policy for an unrelated role",
                       [f"CREATE POLICY hud94_all ON variants FOR ALL TO {OTHER_ROLE} USING (true)"],
                       ["DROP POLICY hud94_all ON variants"], app)
    _as(app, "CREATE POLICY hud94_narrow ON food_log AS RESTRICTIVE FOR SELECT TO hh_readers USING (true)",
        f"CREATE POLICY hud94_upd ON food_log FOR UPDATE TO hh_reader_{P2} USING (true)")
    check("a restrictive policy or an UPDATE-only one is not refused", _verdict() is None)
    _as(app, "DROP POLICY hud94_narrow ON food_log", "DROP POLICY hud94_upd ON food_log")

    # 2. The reader role, before connecting.
    print(" the reader role")
    me = f"hh_reader_{P1}"
    _refused_then_fine("reader role with BYPASSRLS", [f"ALTER ROLE {me} BYPASSRLS"],
                       [f"ALTER ROLE {me} NOBYPASSRLS"], su)
    _refused_then_fine("reader role a SUPERUSER", [f"ALTER ROLE {me} SUPERUSER"],
                       [f"ALTER ROLE {me} NOSUPERUSER"], su)
    _refused_then_fine("reader role a member of pg_read_all_data", [f"GRANT pg_read_all_data TO {me}"],
                       [f"REVOKE pg_read_all_data FROM {me}"], su)
    _refused_then_fine("hh_readers a member of another role (inherited)",
                       [f"GRANT {OTHER_ROLE} TO hh_readers"], [f"REVOKE {OTHER_ROLE} FROM hh_readers"], su)
    _refused_then_fine("hh_readers with BYPASSRLS", ["ALTER ROLE hh_readers BYPASSRLS"],
                       ["ALTER ROLE hh_readers NOBYPASSRLS"], su)
    # Where the app may (here, a superuser connection), ensure_role puts the
    # attributes back itself rather than only refusing.
    _as(su, f"ALTER ROLE {me} BYPASSRLS")
    check("the app's role can't reassert it (not a superuser): refused", _verdict() is not None)
    sql_reader.ensure_role(_su(), P1)
    cur = app.cursor()
    cur.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = %s", (me,))
    check("ensure_role reasserts NOBYPASSRLS where it is allowed to", cur.fetchone()[0] is False)
    check("and queries run again", _verdict() is None)

    # 3. Ownership and stray grants.
    print(" ownership and grants")
    _refused_then_fine("a policed table owned by another role", ["ALTER TABLE food_log OWNER TO postgres"],
                       [f"ALTER TABLE food_log OWNER TO {APP_ROLE}"], su)
    _as(app, "GRANT SELECT ON users TO hh_readers")
    with sql_reader.reader_connection(APP_URL, P1) as r:
        check("(not vacuous: with it, a reader reads everyone's email)",
              "p2@rls.test" in _one_col(r, "SELECT email FROM users"))
    _as(app, "REVOKE SELECT ON users FROM hh_readers")
    for name, grant, revoke in (
            ("an unlisted table granted to hh_readers", "GRANT SELECT ON users TO hh_readers",
             "REVOKE SELECT ON users FROM hh_readers"),
            ("an unlisted table granted to PUBLIC", "GRANT SELECT ON users TO PUBLIC",
             "REVOKE SELECT ON users FROM PUBLIC"),
            ("a column granted to one person", f"GRANT SELECT (email) ON users TO {me}",
             f"REVOKE SELECT (email) ON users FROM {me}"),
            ("TRUNCATE on a policed table", "GRANT TRUNCATE ON food_log TO hh_readers",
             "REVOKE TRUNCATE ON food_log FROM hh_readers"),
            ("a materialized view granted", "GRANT SELECT ON user_clinvar_variants TO hh_readers",
             "REVOKE SELECT ON user_clinvar_variants FROM hh_readers")):
        _refused_then_fine(name, [grant], [revoke], app)
    _refused_then_fine("a table in another schema",
                       ["CREATE SCHEMA hud94_other", "CREATE TABLE hud94_other.t (x int)",
                        "GRANT USAGE ON SCHEMA hud94_other TO hh_readers",
                        "GRANT SELECT ON hud94_other.t TO hh_readers"],
                       ["DROP SCHEMA hud94_other CASCADE"], app)
    # CREATE on schema public: reported, not refused (prod has it until the
    # revoke in docs/plans/hud-94-revoke-create.md is run).
    _as(app, "GRANT CREATE ON SCHEMA public TO PUBLIC")
    try:
        check("CREATE on schema public for PUBLIC: queries still run", _verdict() is None)
        check("but it is reported", any("CREATE on schema public held by public" in w
                                        for w in sql_reader.last_warnings), sql_reader.last_warnings)
    finally:
        _as(app, "REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    check("revoked: the warning goes", _verdict() is None and sql_reader.last_warnings == [],
          sql_reader.last_warnings)

    # 4. hh_reader_id() is pinned, checked with its language and config, and
    # still evaluated once per query.
    print(" hh_reader_id()")
    cur.execute("SELECT array_to_string(p.proconfig, ';'), l.lanname FROM pg_proc p "
                "JOIN pg_language l ON l.oid = p.prolang WHERE p.proname = 'hh_reader_id'")
    check("pinned: search_path=pg_catalog, LANGUAGE sql", cur.fetchone() == ("search_path=pg_catalog", "sql"))
    with sql_reader.reader_connection(APP_URL, P1) as r:
        c = r.cursor()
        c.execute("EXPLAIN (VERBOSE) SELECT * FROM food_log")
        plan = [list(x.values())[0] for x in c.fetchall()]
        r.rollback()
    check("the policy's hh_reader_id() is an InitPlan, not per row",
          any("InitPlan" in l for l in plan)
          and not any("hh_reader_id" in l for l in plan if "Filter:" in l), plan)
    body = sql_reader.FUNCTION_BODY
    # Owned by postgres, so the app's upkeep can't put it back: refused.
    _refused_then_fine("hh_reader_id() unpinned",
                       ["ALTER FUNCTION public.hh_reader_id() RESET ALL",
                        "ALTER FUNCTION public.hh_reader_id() OWNER TO postgres"],
                       [f"ALTER FUNCTION public.hh_reader_id() OWNER TO {APP_ROLE}"], su)
    _refused_then_fine("hh_reader_id() in another language, same body",
                       ["ALTER FUNCTION public.hh_reader_id() OWNER TO postgres",
                        "SET check_function_bodies = off",
                        "CREATE OR REPLACE FUNCTION public.hh_reader_id() RETURNS integer LANGUAGE plpgsql "
                        f"STABLE SET search_path = pg_catalog AS $${body}$$",
                        "RESET check_function_bodies"],
                       [f"ALTER FUNCTION public.hh_reader_id() OWNER TO {APP_ROLE}"], su)
    cur.execute("SELECT array_to_string(p.proconfig, ';'), l.lanname FROM pg_proc p "
                "JOIN pg_language l ON l.oid = p.prolang WHERE p.proname = 'hh_reader_id'")
    check("upkeep put it back as defined", cur.fetchone() == ("search_path=pg_catalog", "sql"))

    # 5. Drift after the verdict was cached.
    print(" drift after startup")
    check("a clean verdict is cached", _verdict() is None)
    _as(app, "ALTER TABLE food_log DISABLE ROW LEVEL SECURITY")
    with sql_reader.reader_connection(APP_URL, P1) as r:
        check("(not vacuous: RLS off, a reader reads both people's rows)",
              _one_col(r, "SELECT food_name FROM food_log") == ["p1-food", "p2-food"])

    def age():
        with sql_reader._lock:
            for fp in sql_reader._ensured_schema:
                sql_reader._ensured_schema[fp] -= sql_reader.RECHECK_S + 1

    check("within RECHECK_S the cached verdict stands", _verdict(forget=False) is None)
    age()
    check("after it, the next query re-checks and upkeep turns RLS back on",
          _verdict(forget=False) is None)
    cur.execute("SELECT relrowsecurity FROM pg_class WHERE oid = 'public.food_log'::regclass")
    check("food_log has RLS again", cur.fetchone()[0] is True)
    _as(app, f"CREATE POLICY hud94_late ON food_log FOR SELECT TO hh_reader_{P1} USING (true)")
    try:
        age()
        check("drift upkeep can't undo, after RECHECK_S: refused", _verdict(forget=False) is not None)
    finally:
        _as(app, "DROP POLICY hud94_late ON food_log")
    _function_checks(app, su)
    _held_table_checks(app)
    check("the good state passes at the end", _verdict() is None)
    D.set_caller_email("p1@rls.test", P1)
    out = D.run_sql_query("SELECT food_name FROM food_log")
    check("and run_sql_query reads my rows", "p1-food" in out and "p2-food" not in out, out)
    app.close()
    su.close()


def _function_checks(app, su):
    """HUD-94: functions a reader can execute."""
    from backend.services import sql_reader
    print(" functions")
    me = f"hh_reader_{P1}"
    leak = ("CREATE FUNCTION public.hud94_leak() RETURNS bigint LANGUAGE sql SECURITY DEFINER "
            "AS 'SELECT count(*) FROM public.food_log'")
    _as(app, leak)
    with sql_reader.reader_connection(APP_URL, P1) as r:
        check("(not vacuous: a SECURITY DEFINER function counts both people's rows)",
              _one_col(r, "SELECT public.hud94_leak()") == ["2"])
    _as(app, "DROP FUNCTION public.hud94_leak()")
    _refused_then_fine("a SECURITY DEFINER function executable by PUBLIC", [leak],
                       ["DROP FUNCTION public.hud94_leak()"], app)
    _refused_then_fine("a SECURITY DEFINER function granted to one person",
                       [leak, "REVOKE EXECUTE ON FUNCTION public.hud94_leak() FROM PUBLIC",
                        f"GRANT EXECUTE ON FUNCTION public.hud94_leak() TO {me}"],
                       ["DROP FUNCTION public.hud94_leak()"], app)
    _refused_then_fine("an app function in public executable by PUBLIC (the default)",
                       ["CREATE FUNCTION public.hud94_plain() RETURNS int LANGUAGE sql AS 'SELECT 1'"],
                       ["REVOKE EXECUTE ON FUNCTION public.hud94_plain() FROM PUBLIC"], app)
    check("the same function with EXECUTE revoked from PUBLIC: fine", _verdict() is None)
    _as(app, "DROP FUNCTION public.hud94_plain()")
    _refused_then_fine("pg_read_file granted to PUBLIC", ["GRANT EXECUTE ON FUNCTION pg_read_file(text) TO PUBLIC"],
                       ["REVOKE EXECUTE ON FUNCTION pg_read_file(text) FROM PUBLIC"], su)
    cur = app.cursor()
    cur.execute("SELECT count(*) FROM pg_extension WHERE extname = 'pg_trgm'")
    check("(pg_trgm is installed here, as in prod, and its functions pass)", cur.fetchone()[0] == 1)


def _held_table_checks(app):
    """HUD-94: after a deploy every reader policy is rewritten. One table held
    by an open transaction mustn't stop the rest, and queries meanwhile
    mustn't each queue an ACCESS EXCLUSIVE behind it."""
    import time
    from backend.services import sql_reader
    print(" a held table during the rewrite")
    broken = ("blood_test_reports", "food_log", "variants")   # the held one sorts first
    for t in broken:
        _as(app, f"COMMENT ON POLICY {sql_reader.POLICY} ON {t} IS NULL")   # wants a rewrite
    holder = psycopg2.connect(APP_URL)
    hc = holder.cursor()
    hc.execute("SELECT count(*) FROM blood_test_reports")   # ACCESS SHARE until it ends
    try:
        sql_reader.forget_schema()
        t0 = time.monotonic()
        check("refused while blood_test_reports can't be rewritten", _verdict(forget=False) is not None)
        first = time.monotonic() - t0
        cur = app.cursor()
        cur.execute("SELECT c.relname, obj_description(p.oid, 'pg_policy') IS NOT NULL FROM pg_policy p "
                    "JOIN pg_class c ON c.oid = p.polrelid WHERE c.relname = ANY(%s) AND p.polname = %s",
                    (list(broken), sql_reader.POLICY))
        marked = dict(cur.fetchall())
        check("the tables after it were rewritten anyway",
              marked == {"blood_test_reports": False, "food_log": True, "variants": True}, marked)
        with sql_reader._lock:
            armed = dict(sql_reader._backoff)
        check("the first refusal backed the held table off",
              any(until > time.monotonic() for until in armed.values()), armed)
        t0 = time.monotonic()
        refused = [_verdict(forget=False) is not None for _ in range(10)]
        quick = time.monotonic() - t0
        check("ten more queries: all refused", all(refused))
        # Deterministic: a retry of the held table ends in failed(), which moves its
        # deadline, so an unchanged map means none of the ten touched the lock (HUD-541).
        with sql_reader._lock:
            after = dict(sql_reader._backoff)
        check("ten more queries never retried the held table (backoff deadlines unchanged)",
              after == armed, (armed, after))
        # A single re-wait costs ~`first`, so ten that re-wait cost ~10x it. Three times
        # `first` still tells the two apart by a wide margin. Half of `first` (HUD-387)
        # failed on a loaded box, where ten that never touched the lock took 2.9-3.5s
        # against a 5.8-6.1s first (HUD-541).
        check(f"without waiting on the lock again (first {first:.1f}s, next ten {quick:.2f}s)",
              first >= 4 and quick < first * 3, (first, quick))
        holder.rollback()
        check("released, but within the backoff: still refused, still no lock",
              _verdict(forget=False) is not None)
    finally:
        holder.close()
    with sql_reader._lock:
        for k in sql_reader._backoff:
            sql_reader._backoff[k] = 0.0
    check("after the backoff the next query rewrites it and runs", _verdict(forget=False) is None)


def _deletion_checks():
    """Deleting person 1 (HUD-34), on the real schema: their rows go, their
    reader role is dropped, and person 2's reader still works under the same
    policies. Also the live sweep: a bootstrapped database holds no table
    that services/account_data.py doesn't classify."""
    from contextlib import contextmanager
    import dna_server as D
    from backend.services import account_data as A
    from backend.services import sql_reader
    from backend.database import ConnectionWrapper

    @contextmanager
    def get_conn():
        c = psycopg2.connect(APP_URL)
        try:
            yield ConnectionWrapper(c)
        finally:
            c.rollback()
            c.close()

    def drop_role(uid):
        with get_conn() as c:
            c.execute(f"DROP ROLE IF EXISTS {sql_reader.role_name(uid)}")
            c._conn.commit()
        with sql_reader._lock:
            sql_reader._ensured_roles.discard(uid)
        return "dropped"

    print("deleting person 1")
    with get_conn() as c:
        did = A.request_deletion(c, P1)
    steps = A.run_deletion(get_conn, did, A.Effects(
        revoke_provider=lambda s, t: "manual", disconnect_tenant=lambda u: "removed",
        drop_reader_role=drop_role, delete_analytics_person=lambda d: "not_configured",
        alert=lambda m: None, notify=False))
    check("the deletion finished", steps.get("db", {}).get("rows", 0) >= 4, steps)
    check("nothing on the live schema is unclassified", steps.get("unclassified_tables") == [],
          steps.get("unclassified_tables"))
    owner = psycopg2.connect(APP_URL)
    for t, col in (("users", "id"), ("food_log", "user_id"), ("blood_test_reports", "user_id"),
                   ("variants", "user_id")):
        check(f"{t}: no rows of person 1's", _one_col(owner, f"SELECT count(*) FROM {t} WHERE {col} = %s",
                                                      (P1,)) == ["0"])
    check("blood_test_results: person 1's are gone, person 2's stay",
          _one_col(owner, "SELECT biomarker_name FROM blood_test_results") == ["p2-marker"])
    check("person 1's reader role is dropped",
          _one_col(owner, "SELECT count(*) FROM pg_roles WHERE rolname = %s",
                   (f"hh_reader_{P1}",)) == ["0"])
    owner.close()
    with sql_reader.reader_connection(APP_URL, P2) as r:
        check("person 2's reader still sees their own rows",
              _one_col(r, "SELECT food_name FROM food_log") == ["p2-food"]
              and _one_col(r, "SELECT biomarker_name FROM blood_test_results") == ["p2-marker"]
              and _one_col(r, "SELECT summary FROM snpedia_annotations") == ["p2-snp"])
    try:
        with sql_reader.reader_connection(APP_URL, P1) as r:
            r.cursor().execute("SELECT 1")
        check("person 1's reader can no longer log in", False)
    except psycopg2.OperationalError:
        check("person 1's reader can no longer log in", True)
    D.set_caller_email("p2@rls.test", P2)
    out = D.run_sql_query("SELECT food_name FROM food_log")
    check("run_sql_query for person 2 still works", "p2-food" in out, out)


def _set_pref(uid, value):
    owner = psycopg2.connect(APP_URL)
    cur = owner.cursor()
    cur.execute("DELETE FROM user_preferences WHERE user_id = %s AND key = 'genome.apoe_disclosure'", (uid,))
    if value is not None:
        cur.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'genome.apoe_disclosure', %s::jsonb)",
                    (uid, f'"{value}"'))
    owner.commit()
    owner.close()


def _apoe_seen(r, tag):
    """What of the person's APOE the reader sees, by table."""
    return {
        "variants": _one_col(r, "SELECT rsid FROM variants WHERE chrom = 'chr19'"),
        "allele_matches": _one_col(r, "SELECT summary FROM user_allele_matches WHERE summary NOT LIKE '%plain%'"),
        "gene_counts": _one_col(r, "SELECT symbol FROM user_gene_variant_counts"),
        "user_apoe": _one_col(r, "SELECT diplotype FROM user_apoe"),
        "prs_scores": _one_col(r, "SELECT trait FROM prs_scores WHERE pgs_id = 'PGS000334'"),
    }


def _apoe_checks():
    """HUD-66: the APOE clause inside each gated table's one reader policy."""
    from backend.services import sql_reader
    print("APOE preference (HUD-66)")
    owner = psycopg2.connect(APP_URL)
    cur = owner.cursor()
    cur.execute("SELECT count(*) FROM pg_policy WHERE polrelid = 'public.variants'::regclass")
    check("variants still has exactly one policy (the clause is inside it)", cur.fetchone()[0] == 1)
    cur.execute("SELECT pg_get_expr(polqual, polrelid) FROM pg_policy "
                "WHERE polrelid = 'public.variants'::regclass")
    check("its qual calls hh_topic_shown('apoe')", "hh_topic_shown('apoe'" in cur.fetchone()[0])
    owner.close()

    # Once per query, not per row: the pinned search_path stops Postgres
    # inlining hh_topic_shown(), so the policy calls it as a scalar
    # subquery, an InitPlan (security measured 0.11 s vs 4.7 s on 2.5M rows).
    with sql_reader.reader_connection(APP_URL, P1) as r:
        c = r.cursor()
        c.execute("EXPLAIN (VERBOSE) SELECT * FROM variants")
        plan = [list(x.values())[0] if isinstance(x, dict) else x[0] for x in c.fetchall()]
        r.rollback()
    filters = [l for l in plan if "Filter:" in l]
    check("the policy's hh_topic_shown() is an InitPlan", any("InitPlan" in l for l in plan), plan)
    check("no per-row hh_topic_shown() in the scan's filter",
          filters and not any("hh_topic_shown" in l for l in filters), plan)

    nothing = {"variants": [], "allele_matches": [], "gene_counts": [], "user_apoe": [], "prs_scores": []}

    def mine(tag):
        return {"variants": [".", "rs429358"], "allele_matches": [f"{tag}-ApoE4 Alzheimer page", f"{tag}-proxy-page"],
                "gene_counts": ["TOMM40"], "user_apoe": [f"{tag}-e3/e4"], "prs_scores": [f"{tag}-alz"]}

    for value in (None, "ask", "hide"):
        _set_pref(P1, value)
        _set_pref(P2, "show")    # the other person's "show" must not count
        with sql_reader.reader_connection(APP_URL, P1) as r:
            check(f"preference {value!r}: none of my APOE rows", _apoe_seen(r, "p1") == nothing,
                  _apoe_seen(r, "p1"))
            check(f"preference {value!r}: hh_topic_shown('apoe') is false",
                  _one_col(r, "SELECT public.hh_topic_shown('apoe')") == ["False"])
            check(f"preference {value!r}: my other variants and pages still read",
                  _one_col(r, "SELECT rsid FROM variants") == [f"rs{P1}"]
                  and _one_col(r, "SELECT summary FROM user_allele_matches") == ["p1-plain-page"])
            check(f"preference {value!r}: hh_topic_shown's search_path is pinned",
                  _one_col(r, "SELECT array_to_string(proconfig, ';') FROM pg_proc WHERE proname = 'hh_topic_shown'")
                  == ["search_path=pg_catalog, public"])
            check("I can't read the other person's preference row",
                  _one_col(r, f"SELECT key FROM user_preferences WHERE user_id = {P2}") == [])
            check("I can't set my own preference from a query",
                  _refused(r, "COMMIT; BEGIN READ WRITE; INSERT INTO user_preferences (user_id, key, value) "
                              f"VALUES ({P1}, 'genome.apoe_disclosure', '\"show\"')"))
        with sql_reader.reader_connection(APP_URL, P2) as r:
            check(f"the other person (show) sees their own APOE rows, not mine (mine is {value!r})",
                  _apoe_seen(r, "p2") == mine("p2"), _apoe_seen(r, "p2"))

    _set_pref(P1, "show")
    _set_pref(P2, None)
    with sql_reader.reader_connection(APP_URL, P1) as r:
        check("show: my APOE rows, and only mine", _apoe_seen(r, "p1") == mine("p1"), _apoe_seen(r, "p1"))
        # Turning it off takes effect on the next statement, same session.
        _set_pref(P1, "hide")
        r.rollback()
        check("hide applies on the next query", _apoe_seen(r, "p1") == nothing, _apoe_seen(r, "p1"))
    with sql_reader.reader_connection(APP_URL, P2) as r:
        check("my show doesn't open the other person's rows to them", _apoe_seen(r, "p2") == nothing,
              _apoe_seen(r, "p2"))

    import dna_server as D
    D.set_caller_email("p1@rls.test", P1)
    out = D.run_sql_query("SELECT diplotype FROM user_apoe")
    check("run_sql_query while hidden: no user_apoe rows", '"rows": []' in out, out)
    out = D.run_sql_query("SELECT query_to_xml('select rsid from variants where pos = 44908684', true, false, '')")
    check("query_to_xml while hidden: no APOE row", "rs429358" not in out, out)
    _set_pref(P1, "show")
    out = D.run_sql_query("SELECT diplotype FROM user_apoe")
    check("run_sql_query after show: my user_apoe row", "p1-e3/e4" in out and "p2-e3/e4" not in out, out)
    _set_pref(P1, None)


def _set_glp1(uid, raw_json):
    """glp1.enabled for one person, stored as the given JSON text (None: no row)."""
    owner = psycopg2.connect(APP_URL)
    cur = owner.cursor()
    cur.execute("DELETE FROM user_preferences WHERE user_id = %s AND key = 'glp1.enabled'", (uid,))
    if raw_json is not None:
        cur.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'glp1.enabled', %s::jsonb)",
                    (uid, raw_json))
    owner.commit()
    owner.close()


GLP1_TABLES = ("glp1_regimens", "glp1_doses", "glp1_symptoms", "glp1_context")


def _glp1_seen(r):
    return {
        "glp1_regimens": _one_col(r, "SELECT drug_id FROM glp1_regimens"),
        "glp1_doses": _one_col(r, "SELECT note FROM glp1_doses"),
        "glp1_symptoms": _one_col(r, "SELECT severity FROM glp1_symptoms"),
        "glp1_context": _one_col(r, "SELECT kind FROM glp1_context"),
    }


def _glp1_checks():
    """HUD-140, security G3: GLP-1 rows are the person's own AND shown only
    while their own glp1.enabled is exactly JSON true, in the one reader
    policy, through hh_pref_on (not hh_topic_shown)."""
    import json
    import dna_server as D
    from backend.services import sql_reader
    print("GLP-1 toggle (HUD-140)")
    owner = psycopg2.connect(APP_URL)
    cur = owner.cursor()
    for t in GLP1_TABLES:
        cur.execute("SELECT count(*), max(pg_get_expr(polqual, polrelid)) FROM pg_policy "
                    "WHERE polrelid = %s::regclass", (f"public.{t}",))
        n, qual = cur.fetchone()
        check(f"{t}: exactly one policy, calling hh_pref_on('glp1.enabled') and not hh_topic_shown",
              n == 1 and "hh_pref_on('glp1.enabled'" in (qual or "") and "hh_topic_shown" not in qual, qual)
    cur.execute("SELECT prosecdef, array_to_string(proconfig, ';') FROM pg_proc WHERE proname = 'hh_pref_on'")
    check("hh_pref_on is not SECURITY DEFINER and its search_path is pinned",
          cur.fetchone() == (False, "search_path=pg_catalog, public"))
    owner.close()

    nothing = {t: [] for t in GLP1_TABLES}

    def mine(tag, sev):
        return {"glp1_regimens": ["ozempic_inj"], "glp1_doses": [f"{tag}-glp1-note"],
                "glp1_symptoms": [str(sev)], "glp1_context": ["insulin_or_sulfonylurea"]}

    # Off by default, and every value but exactly true is off.
    for raw in (None, "false", '"true"', "1", '"yes"', '{"on": true}'):
        _set_glp1(P1, raw)
        _set_glp1(P2, "true")     # the other person's "on" must not count
        with sql_reader.reader_connection(APP_URL, P1) as r:
            check(f"glp1.enabled {raw!r}: none of my GLP-1 rows", _glp1_seen(r) == nothing, _glp1_seen(r))
            check(f"glp1.enabled {raw!r}: hh_pref_on is false",
                  _one_col(r, "SELECT public.hh_pref_on('glp1.enabled')") == ["False"])
            check(f"glp1.enabled {raw!r}: query_to_xml doesn't get around it",
                  "glp1-note" not in "".join(_one_col(
                      r, "SELECT query_to_xml('select note from glp1_doses', true, false, '')")))
            check("I can't turn it on from a query",
                  _refused(r, "COMMIT; BEGIN READ WRITE; INSERT INTO user_preferences (user_id, key, value) "
                              f"VALUES ({P1}, 'glp1.enabled', 'true')", sqlstate=None))
        with sql_reader.reader_connection(APP_URL, P2) as r:
            check(f"the other person (on) sees their own GLP-1 rows, never mine (mine {raw!r})",
                  _glp1_seen(r) == mine("p2", 2), _glp1_seen(r))

    _set_glp1(P1, "true")
    _set_glp1(P2, None)
    with sql_reader.reader_connection(APP_URL, P1) as r:
        check("on: my GLP-1 rows, and only mine", _glp1_seen(r) == mine("p1", 1), _glp1_seen(r))
        c = r.cursor()
        c.execute("EXPLAIN (VERBOSE) SELECT * FROM glp1_doses")
        plan = [list(x.values())[0] if isinstance(x, dict) else x[0] for x in c.fetchall()]
        r.rollback()
        check("hh_pref_on() is an InitPlan, once per query", any("InitPlan" in l for l in plan), plan)
        _set_glp1(P1, "false")
        r.rollback()
        check("off applies on the next query, same session", _glp1_seen(r) == nothing, _glp1_seen(r))
    with sql_reader.reader_connection(APP_URL, P2) as r:
        check("my on doesn't open the other person's rows to them", _glp1_seen(r) == nothing, _glp1_seen(r))

    D.set_caller_email("p1@rls.test", P1)
    _set_glp1(P1, None)
    out = D.run_sql_query("SELECT note FROM glp1_doses")
    check("run_sql_query while off: no glp1_doses rows", '"rows": []' in out, out)
    out = D.run_sql_query("SELECT note FROM public.glp1_doses")
    check("run_sql_query, schema-qualified, while off: no rows", "glp1-note" not in out, out)
    names = [t["table"] for t in json.loads(D.list_tables())["tables"]]
    check("list_tables while off leaves the GLP-1 tables out",
          not set(GLP1_TABLES) & set(names) and "food_log" in names, [n for n in names if "glp1" in n])
    check("describe_table while off: not a table this server reads",
          D.describe_table("glp1_doses").startswith("Error: glp1_doses is not a table"))
    _set_glp1(P1, "true")
    out = D.run_sql_query("SELECT note FROM glp1_doses")
    check("run_sql_query when on: my dose, not theirs", "p1-glp1-note" in out and "p2-glp1-note" not in out, out)
    names = [t["table"] for t in json.loads(D.list_tables())["tables"]]
    check("list_tables when on lists all four", set(GLP1_TABLES) <= set(names))
    desc = json.loads(D.describe_table("glp1_doses"))
    check("describe_table when on counts my rows only", desc.get("your_rows") == 1, desc)
    _set_glp1(P1, None)


def _set_pref_json(uid, key, raw_json):
    owner = psycopg2.connect(APP_URL)
    cur = owner.cursor()
    cur.execute("DELETE FROM user_preferences WHERE user_id = %s AND key = %s", (uid, key))
    if raw_json is not None:
        cur.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (%s, %s, %s::jsonb)",
                    (uid, key, raw_json))
    owner.commit()
    owner.close()


def _gratitude_checks():
    """HUD-320: gratitude rows are the person's own AND shown only while
    their own gratitude.enabled is exactly JSON true (hh_pref_on), and the
    table's CHECKs hold the 1–3 item shape (m269)."""
    import json
    import dna_server as D
    from backend.services import sql_reader
    print("gratitude toggle (HUD-320, HUD-571)")
    seen = lambda r: _one_col(r, "SELECT items->>0 FROM gratitude_entries")  # noqa: E731
    owner = psycopg2.connect(APP_URL)
    cur = owner.cursor()
    cur.execute("SELECT count(*), max(pg_get_expr(polqual, polrelid)) FROM pg_policy "
                "WHERE polrelid = 'public.gratitude_entries'::regclass")
    n, qual = cur.fetchone()
    check("gratitude_entries: exactly one policy, calling hh_pref_on('gratitude.enabled')",
          n == 1 and "hh_pref_on('gratitude.enabled'" in (qual or "") and "hh_topic_shown" not in qual, qual)
    for bad in ('[]', '["a", "b", "c", "d"]', '["", " ", ""]', '["  "]', '["\\n"]', '["", "\\t\\n"]',
                '[null]', '["a", 2]', '["a", 2, "c"]', '{"a": 1}',
                json.dumps(["x" * 2001]), json.dumps(["a", "x" * 2001]), json.dumps(["a", "b", "x" * 2001])):
        try:
            cur.execute("INSERT INTO gratitude_entries (user_id, entry_date, items) VALUES (%s, '2026-01-01', %s::jsonb)",
                        (P1, bad))
            check(f"the table refuses items {bad[:30]!r}", False)
        except psycopg2.errors.CheckViolation:
            check(f"the table refuses items {bad[:30]!r}", True)
        owner.rollback()
    for good_day, good in (
        ("2026-01-02", json.dumps(["x" * 2000])),
        ("2026-01-03", '["a", "b"]'),
        ("2026-01-04", '["", "", "legacy third"]'),
    ):
        cur.execute("INSERT INTO gratitude_entries (user_id, entry_date, items) VALUES (%s, %s, %s::jsonb)",
                    (P1, good_day, good))
        owner.rollback()
        check(f"the table accepts valid items {good[:24]!r}", True)
    try:
        cur.execute("INSERT INTO gratitude_entries (user_id, entry_date, items) VALUES (%s, '2026-09-08', '[\"a\", \"\", \"\"]')", (P1,))
        check("one row per person per day", False)
    except psycopg2.errors.UniqueViolation:
        check("one row per person per day", True)
    owner.rollback()
    owner.close()

    for raw in (None, "false", '"true"', "1", '"yes"', '{"on": true}'):
        _set_pref_json(P1, "gratitude.enabled", raw)
        _set_pref_json(P2, "gratitude.enabled", "true")
        with sql_reader.reader_connection(APP_URL, P1) as r:
            check(f"gratitude.enabled {raw!r}: none of my rows", seen(r) == [], seen(r))
        with sql_reader.reader_connection(APP_URL, P2) as r:
            check(f"the other person (on) sees their own, never mine (mine {raw!r})", seen(r) == ["p2-gratitude"], seen(r))
    _set_pref_json(P1, "gratitude.enabled", "true")
    _set_pref_json(P2, "gratitude.enabled", None)
    with sql_reader.reader_connection(APP_URL, P1) as r:
        check("on: my row, and only mine", seen(r) == ["p1-gratitude"], seen(r))
    with sql_reader.reader_connection(APP_URL, P2) as r:
        check("my on doesn't open the other person's rows to them", seen(r) == [], seen(r))
    D.set_caller_email("p1@rls.test", P1)
    _set_pref_json(P1, "gratitude.enabled", None)
    out = D.run_sql_query("SELECT items FROM gratitude_entries")
    check("run_sql_query while off: no rows", '"rows": []' in out, out)
    names = [t["table"] for t in json.loads(D.list_tables())["tables"]]
    check("list_tables while off leaves it out", "gratitude_entries" not in names and "food_log" in names)
    _set_pref_json(P1, "gratitude.enabled", "true")
    out = D.run_sql_query("SELECT items FROM gratitude_entries")
    check("run_sql_query when on: mine, not theirs", "p1-gratitude" in out and "p2-gratitude" not in out, out)
    names = [t["table"] for t in json.loads(D.list_tables())["tables"]]
    check("list_tables when on lists it", "gratitude_entries" in names)
    _set_pref_json(P1, "gratitude.enabled", None)


def _recommendation_checks():
    """HUD-392: the recommendations list is the person's own rows, with no
    preference gate, and the table's CHECKs hold."""
    from backend.services import sql_reader
    print("recommendations (HUD-392)")
    seen = lambda r: _one_col(r, "SELECT title FROM media_recommendations")  # noqa: E731
    owner = psycopg2.connect(APP_URL)
    cur = owner.cursor()
    cur.execute("SELECT count(*), max(pg_get_expr(polqual, polrelid)) FROM pg_policy "
                "WHERE polrelid = 'public.media_recommendations'::regclass")
    n, qual = cur.fetchone()
    check("media_recommendations: exactly one policy, on the person's own rows only",
          n == 1 and "hh_reader_id()" in (qual or "") and "hh_pref_on" not in qual, qual)
    for label, sql_text in (
            ("a media_type outside book/movie/tv", "INSERT INTO media_recommendations (user_id, media_type, title) VALUES (%s, 'game', 'x')"),
            ("a rating on a queued item", "INSERT INTO media_recommendations (user_id, media_type, title, rating) VALUES (%s, 'book', 'x', 'loved')")):
        try:
            cur.execute(sql_text, (P1,))
            check(f"the table refuses {label}", False)
        except psycopg2.errors.CheckViolation:
            check(f"the table refuses {label}", True)
        owner.rollback()
    owner.close()
    with sql_reader.reader_connection(APP_URL, P1) as r:
        check("my reader sees my item and only mine", seen(r) == ["p1-book"], seen(r))
        check("asking for theirs by id: nothing",
              _one_col(r, "SELECT title FROM media_recommendations WHERE user_id = %s", (P2,)) == [])
    with sql_reader.reader_connection(APP_URL, P2) as r:
        check("the other reader sees theirs", seen(r) == ["p2-book"], seen(r))


def _insert(cur, table, row: dict):
    """One row, with any NOT NULL column the test doesn't care about filled."""
    cur.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = 'public' "
                "AND table_name = %s AND is_nullable = 'NO' AND column_default IS NULL", (table,))
    for col, typ in cur.fetchall():
        if col not in row and col != "id":
            row[col] = 0 if typ in ("integer", "bigint", "smallint", "real", "double precision", "numeric") else ""
    cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s "
                "AND column_name = 'id'", (table,))
    has_id = cur.fetchone() is not None
    cols = list(row)
    cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})"
                + (" RETURNING id" if has_id else ""), [row[c] for c in cols])
    return cur.fetchone()[0] if has_id else None


def _hud109_checks():
    """HUD-109: the LD position list, the two text tiers and provenance in
    the reader policies; the Python and Postgres text patterns agreeing on
    the corpus; m190's foreign key and orphan cleanup."""
    from backend.database import ConnectionWrapper
    from backend.migrations import m190_apoe_provenance_orphans as M190
    from backend.services import disclosure as DISC
    from backend.services import sql_reader
    sys.path.insert(0, os.path.join(ROOT, "backend", "services"))
    from test_apoe_text import CORPUS
    print("APOE list, text tiers, provenance (HUD-109)")
    owner = psycopg2.connect(APP_URL)
    cur = owner.cursor()

    # §9.15: the corpus through Postgres, with the exact fragment the
    # policies use, against Python.
    cur.execute("CREATE TEMP TABLE hud109_corpus (a text, prov text)")
    for text, _, _ in CORPUS:
        for prov in (None, "hide"):
            cur.execute("INSERT INTO hud109_corpus VALUES (%s, %s)", (text, prov))
    cur.execute(f"SELECT a, prov FROM hud109_corpus WHERE {DISC.text_sql(('a',), 'prov')}")
    pg = {(a, prov) for a, prov in cur.fetchall()}
    py = {(t, prov) for t, _, _ in CORPUS for prov in (None, "hide")
          if DISC.mentions_apoe(t, generated_hidden=DISC.generated_hidden(prov))}
    check("the text corpus: Postgres (\\y, regexp_like) == Python, by provenance", pg == py,
          (sorted(pg - py)[:5], sorted(py - pg)[:5]))
    check("ɛ (U+025B) is caught in Postgres", ("APOE ɛ4", None) in pg)
    owner.rollback()

    # Rows of person 1's that the list, the tiers and the scores decide.
    ids = {}
    for tag, pos, ref, alt, rsid in (("quiet", 44800000, "A", "G", "rs-quiet"),
                                     ("indel", 44914382, "C", "CTTCG", "."),
                                     ("deletion", 44908680, "AAAAAAAAAA", "A", "del-span"),
                                     ("ppv", 44848259, "C", "G", "."),
                                     ("far", 44728895, "G", "A", "rs62117160")):
        ids[tag] = _insert(cur, "variants", {"user_id": P1, "chrom": "chr19", "pos": pos, "ref": ref, "alt": alt,
                                             "genotype": "0/1", "rsid": rsid})
    texts = {"exercise-hide": ("Regular exercise lowers dementia risk", "hide"),
             "exercise-null": ("Regular exercise lowers dementia risk", None),
             "ftd-null": ("Frontotemporal dementia in the family", None),
             "apoe-hide": ("APOE ɛ4 carrier", "hide")}
    for tag, (title, prov) in texts.items():
        _insert(cur, "dna_insights", {"user_id": P1, "domain": "brain", "title": f"{tag}: {title}", "verdict": "x",
                                      "confidence": "likely", "body": "x", "sources": "[]",
                                      "apoe_disclosure_at_generation": prov})
        _insert(cur, "health_actions", {"user_id": P1, "title": f"{tag}: {title}", "dedupe_key": f"hud109-{tag}",
                                        "apoe_disclosure_at_generation": prov})
    # HUD-395: a clean action whose source insight is hidden (APOE in its body, clean title).
    _insert(cur, "dna_insights", {"user_id": P1, "domain": "brain", "title": "linked-src: Brain follow-up",
                                  "verdict": "x", "confidence": "likely", "body": "Because of APOE ɛ4",
                                  "sources": "[]", "apoe_disclosure_at_generation": "show"})
    _insert(cur, "health_actions", {"user_id": P1, "title": "linked-act: Book a follow-up", "dedupe_key": "hud109-linked",
                                    "insight_title": "linked-src: Brain follow-up",
                                    "apoe_disclosure_at_generation": "show"})
    # A visible source keeps its action visible; an orphaned show-era action goes, a hide-era one stays.
    _insert(cur, "dna_insights", {"user_id": P1, "domain": "brain", "title": "vis-src: Clean insight",
                                  "verdict": "x", "confidence": "likely", "body": "x", "sources": "[]",
                                  "apoe_disclosure_at_generation": "show"})
    _insert(cur, "health_actions", {"user_id": P1, "title": "vis-act: Clean action", "dedupe_key": "hud109-vis",
                                    "insight_title": "vis-src: Clean insight",
                                    "apoe_disclosure_at_generation": "show"})
    _insert(cur, "health_actions", {"user_id": P1, "title": "orphan-show: x", "dedupe_key": "hud109-orphan-show",
                                    "insight_title": "gone: insight", "apoe_disclosure_at_generation": "show"})
    _insert(cur, "health_actions", {"user_id": P1, "title": "orphan-hide: x", "dedupe_key": "hud109-orphan-hide",
                                    "insight_title": "gone: insight", "apoe_disclosure_at_generation": "hide"})
    _insert(cur, "absolute_risk", {"user_id": P1, "condition": "coronary artery disease", "model": "pce",
                                   "horizon_years": 10, "status": "estimated", "prs_pgs_id": "PGS000019"})
    _insert(cur, "absolute_risk", {"user_id": P1, "condition": "type 2 diabetes", "model": "x",
                                   "horizon_years": 10, "status": "estimated", "prs_pgs_id": "PGS000125"})
    _insert(cur, "absolute_risk", {"user_id": P1, "condition": "body mass index", "model": "x",
                                   "horizon_years": 10, "status": "estimated", "prs_pgs_id": "PGS000027"})
    _insert(cur, "prs_scores", {"user_id": P1, "pgs_id": "PGS000027", "trait": "p1-pgsc", "run_id": "rls",
                                "config_hash": "rls", "genome_version": "rls", "source": "pgsc_calc"})
    _insert(cur, "prs_scores", {"user_id": P1, "pgs_id": "PGS000302", "trait": "p1-rs7412", "run_id": "rls",
                                "config_hash": "rls", "genome_version": "rls", "source": "in_app"})
    for tag, ptype in (("prs", "prs"), ("variants", "variants")):
        _insert(cur, "prior_phenotype_status", {"user_id": P1, "entry_key": f"hud109-{tag}", "prior_type": ptype,
                                                "status": "concordant"})
    _insert(cur, "genome_qc_reports", {"user_id": P1, "status": "pass", "n_variants": 123, "apoe_excluded": False})
    for content in ("hud109 APOE ɛ4 shapes the story", "hud109 sleep improved"):
        _insert(cur, "life_narrative_history", {"user_id": P1, "content": content, "generated_at": "2026-10-11"})
    for pgs in ("PGS000019", "PGS002269", "PGS000125"):
        _insert(cur, "prs_scores", {"user_id": P1, "pgs_id": pgs, "trait": f"p1-{pgs}", "run_id": "rls", "source": "in_app",
                                    "config_hash": "rls", "genome_version": "rls"})
    for sym in ("BCL3", "BRCA2"):
        cur.execute("INSERT INTO user_gene_variant_counts (user_id, symbol, variant_count) VALUES (%s, %s, 1)",
                    (P1, sym))
    owner.commit()

    def seen(r):
        return {
            "variants": _one_col(r, "SELECT rsid || '@' || pos FROM variants WHERE chrom = 'chr19' AND pos <> 44908684 "
                                    "AND pos <> 44909976"),
            "insights": _one_col(r, "SELECT split_part(title, ':', 1) FROM dna_insights WHERE title LIKE '%-%:%'"),
            "actions": _one_col(r, "SELECT split_part(title, ':', 1) FROM health_actions WHERE dedupe_key LIKE 'hud109-%'"),
            "risk": _one_col(r, "SELECT condition FROM absolute_risk"),
            "prs": _one_col(r, "SELECT pgs_id FROM prs_scores WHERE pgs_id <> 'PGS000334'"),
            "counts": _one_col(r, "SELECT symbol FROM user_gene_variant_counts WHERE symbol IN ('BCL3', 'BRCA2')"),
            "priors": _one_col(r, "SELECT entry_key FROM prior_phenotype_status WHERE entry_key LIKE 'hud109-%'"),
            "qc": _one_col(r, "SELECT n_variants FROM genome_qc_reports WHERE n_variants = 123"),
            "narrative": _one_col(r, "SELECT content FROM life_narrative_history WHERE content LIKE 'hud109%'"),
        }

    every = {"variants": sorted(["rs-quiet@44800000", ".@44914382", "del-span@44908680", ".@44848259",
                                 "rs62117160@44728895"]),
             "insights": sorted(texts) + ["linked-src", "vis-src"],
             "actions": sorted(texts) + ["linked-act", "orphan-hide", "orphan-show", "vis-act"],
             "risk": ["body mass index", "coronary artery disease", "type 2 diabetes"],
             "prs": ["PGS000019", "PGS000027", "PGS000125", "PGS000302", "PGS002269"],
             "counts": ["BCL3", "BRCA2"], "priors": ["hud109-prs", "hud109-variants"], "qc": ["123"],
             "narrative": ["hud109 APOE ɛ4 shapes the story", "hud109 sleep improved"]}
    # Review S1: pgsc_calc rows and vendored scores with a hidden-site
    # weight leave SQL (a withheld row can't be nulled there), and so does
    # risk and a prior computed from one.
    hidden = {"variants": ["rs-quiet@44800000"], "insights": ["exercise-hide", "ftd-null", "vis-src"],
              "actions": ["exercise-hide", "ftd-null", "orphan-hide", "vis-act"], "risk": ["type 2 diabetes"], "prs": ["PGS000125"],
              "counts": ["BRCA2"], "priors": ["hud109-variants"], "qc": [], "narrative": ["hud109 sleep improved"]}
    for value in (None, "ask", "hide"):
        _set_pref(P1, value)
        with sql_reader.reader_connection(APP_URL, P1) as r:
            got = seen(r)
            check(f"preference {value!r}: the list, the tiers by provenance, the gated scores and risk, "
                  f"the region-gene counts", got == hidden, got)
    _set_pref(P1, "show")
    with sql_reader.reader_connection(APP_URL, P1) as r:
        got = seen(r)
        check("show: every one of those rows", got == every, got)
    _set_pref(P1, None)

    # §9.17: m190's foreign key and the orphan cleanup.
    _insert(cur, "user_allele_matches", {"user_id": P1, "source": "snpedia", "variant_id": ids["deletion"],
                                         "source_id": 0, "strand": "forward", "summary": "hud109-cascade"})
    owner.commit()
    cur.execute("DELETE FROM variants WHERE id = %s", (ids["deletion"],))
    owner.commit()
    cur.execute("SELECT count(*) FROM user_allele_matches WHERE summary = 'hud109-cascade'")
    check("deleting a variant deletes its allele matches (ON DELETE CASCADE)", cur.fetchone()[0] == 0)
    try:
        _insert(cur, "user_allele_matches", {"user_id": P1, "source": "snpedia", "variant_id": 2_000_000_000,
                                             "source_id": 0, "strand": "forward"})
        owner.commit()
        check("an allele match without a variant is refused", False)
    except psycopg2.errors.ForeignKeyViolation:
        owner.rollback()
        check("an allele match without a variant is refused", True)
    # The migration on a table that has orphans: they go, the key comes back.
    cur.execute("ALTER TABLE user_allele_matches DROP CONSTRAINT user_allele_matches_variant_id_fkey")
    _insert(cur, "user_allele_matches", {"user_id": P1, "source": "snpedia", "variant_id": 2_000_000_001,
                                         "source_id": 0, "strand": "forward", "summary": "hud109-orphan"})
    owner.commit()
    M190.migrate(ConnectionWrapper(owner))
    cur = owner.cursor()
    cur.execute("SELECT count(*) FROM user_allele_matches m WHERE NOT EXISTS "
                "(SELECT 1 FROM variants v WHERE v.id = m.variant_id)")
    check("m190 leaves zero orphans", cur.fetchone()[0] == 0)
    cur.execute("SELECT convalidated, confdeltype FROM pg_constraint "
                "WHERE conname = 'user_allele_matches_variant_id_fkey'")
    check("and the key is back, validated, ON DELETE CASCADE", cur.fetchone() == (True, "c"))
    for t in M190.PROVENANCE_TABLES:
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = %s "
                    "AND column_name = 'apoe_disclosure_at_generation'", (t,))
        check(f"{t} has apoe_disclosure_at_generation", cur.fetchone() is not None)

    # QC since HUD-109 leaves the hidden positions out for everyone: the
    # same figures with and without person 1's rows there.
    from backend.services.genome_qc import run_qc
    cur.execute("DELETE FROM variants WHERE user_id = %s AND id = ANY(%s)", (P1, list(ids.values())))
    owner.commit()
    before = run_qc(ConnectionWrapper(owner), P1)
    for pos, ref, alt in ((44906745, "G", "A"), (44919689, "A", "G"), (44848259, "C", "G"), (44728895, "G", "A")):
        _insert(cur, "variants", {"user_id": P1, "chrom": "chr19", "pos": pos, "ref": ref, "alt": alt,
                                  "genotype": "0/1", "zygosity": "heterozygous", "rsid": "."})
    owner.commit()
    after = run_qc(ConnectionWrapper(owner), P1)
    figures = ("n_variants", "n_snv", "n_indel", "titv", "het_hom", "call_rate", "depth_mean")
    check("QC figures are the same with or without rows at hidden positions",
          {k: before.get(k) for k in figures} == {k: after.get(k) for k in figures},
          ({k: before.get(k) for k in figures}, {k: after.get(k) for k in figures}))
    cur = owner.cursor()
    cur.execute("SELECT apoe_excluded FROM genome_qc_reports WHERE user_id = %s ORDER BY created_at DESC, id DESC "
                "LIMIT 1", (P1,))
    check("and the report says so (apoe_excluded)", cur.fetchone() == (True,))
    cur.execute("DELETE FROM variants WHERE user_id = %s AND chrom = 'chr19' AND rsid = '.' AND pos IN "
                "(44906745, 44919689, 44848259, 44728895)", (P1,))
    cur.execute("DELETE FROM genome_qc_reports WHERE user_id = %s", (P1,))
    cur.execute("DELETE FROM prior_phenotype_status WHERE user_id = %s AND entry_key LIKE 'hud109-%%'", (P1,))
    cur.execute("DELETE FROM life_narrative_history WHERE user_id = %s AND content LIKE 'hud109%%'", (P1,))
    owner.commit()

    # Phase B1: both versions of a score, absolute risk and priors computed
    # from the excluded one, and never both through the reader.
    from backend.services import absolute_risk as AR, prior_phenotype as PP
    cur.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'prs_scores'::regclass "
                "AND contype = 'p'")
    check("m191: prs_scores is keyed on (user_id, pgs_id, apoe_excluded)",
          cur.fetchone()[0] == "PRIMARY KEY (user_id, pgs_id, apoe_excluded)")
    cur.execute("UPDATE prs_scores SET percentile = 82, z = 0.9, calibrated = true WHERE user_id = %s "
                "AND pgs_id = 'PGS000019'", (P1,))
    _insert(cur, "prs_scores", {"user_id": P1, "pgs_id": "PGS000019", "trait": "p1-x19", "run_id": "rls",
                                "config_hash": "rls", "genome_version": "rls", "source": "in_app",
                                "apoe_excluded": True, "percentile": 60, "z": 0.25, "calibrated": True})
    owner.commit()
    AR.run_stage(ConnectionWrapper(owner), P1)
    PP.run_stage(ConnectionWrapper(owner), P1)
    cur = owner.cursor()
    cur.execute("SELECT condition, model, prs_percentile, prs_source FROM absolute_risk WHERE user_id = %s "
                "AND apoe_excluded AND prs_pgs_id = 'PGS000019' ORDER BY condition, model", (P1,))
    xr = cur.fetchall()
    check("absolute risk: the CVD/CAD rows computed again from PGS000019_xAPOE",
          {r[0] for r in xr} == {"cardiovascular disease", "coronary artery disease"}
          and all(r[2] == 60 and "_xAPOE" in (r[3] or "") for r in xr), xr)
    cur.execute("SELECT prior_percentile FROM prior_phenotype_status WHERE user_id = %s AND entry_key = 'cad_prs' "
                "AND apoe_excluded", (P1,))
    check("prior phenotype: cad_prs evaluated again from PGS000019_xAPOE", cur.fetchone() == (60.0,))

    def versions(r):
        return {
            "prs": _one_col(r, "SELECT pgs_id || ':' || apoe_excluded FROM prs_scores WHERE pgs_id = 'PGS000019'"),
            "risk": sorted(set(_one_col(r, "SELECT apoe_excluded::text FROM absolute_risk "
                                           "WHERE prs_pgs_id = 'PGS000019'"))),
            "prior": _one_col(r, "SELECT apoe_excluded::text FROM prior_phenotype_status WHERE entry_key = 'cad_prs'"),
        }
    _set_pref(P1, "hide")
    with sql_reader.reader_connection(APP_URL, P1) as r:
        got = versions(r)
        check("hidden: the reader sees only the excluded versions",
              got == {"prs": ["PGS000019:true"], "risk": ["true"], "prior": ["true"]}, got)
    _set_pref(P1, "show")
    with sql_reader.reader_connection(APP_URL, P1) as r:
        got = versions(r)
        check("shown: only the full versions", got == {"prs": ["PGS000019:false"], "risk": ["false"],
                                                       "prior": ["false"]}, got)
    _set_pref(P1, None)
    cur.execute("DELETE FROM prior_phenotype_status WHERE user_id = %s", (P1,))
    cur.execute("DELETE FROM prs_scores WHERE user_id = %s AND apoe_excluded", (P1,))
    owner.commit()

    # The loader's stored counts and the job lines leave the hidden rows out
    # (security review): two genomes that differ only there store the same.
    from backend.services.genome_store import GenomeSource, load_genome
    cols = ("user_id", "chrom", "pos", "rsid", "ref", "alt", "genotype", "zygosity")
    uid = _insert(cur, "users", {"email": "hud109-twin@rls.test", "name": "twin"})
    owner.commit()
    shared = [f"{uid}\tchr1\t{100 + i}\trs{9000 + i}\tA\tG\t0/1\theterozygous" for i in range(5)]
    e4 = [f"{uid}\tchr19\t44908684\trs429358\tT\tC\t0/1\theterozygous",
          f"{uid}\tchr19\t44906745\trs769449\tG\tA\t1/1\thomozygous_alt",
          f"{uid}\tchr19\t44848259\t.\tC\tG\t0/1\theterozygous"]
    stored = []
    for i, lines in enumerate((shared + e4, shared)):
        raw = psycopg2.connect(APP_URL)
        try:
            out = load_genome(raw, uid, GenomeSource(kind="wgs_vcf", file_sha256=f"twin-{i}"), [lines], cols,
                              log=lambda _m: None, drop_indexes=False)
        finally:
            raw.close()
        c2 = owner.cursor()
        c2.execute("SELECT counts, call_counts FROM genome_sources WHERE user_id = %s AND is_primary", (uid,))
        stored.append((c2.fetchone(), out.visible_rows))
    check("the loader stores the same counts for an ε4 genome as for one without those rows",
          stored[0] == stored[1], stored)
    check("and marks them apoe_excluded", stored[0][0][0].get("apoe_excluded") is True
          and stored[0][0][1].get("apoe_excluded") is True, stored[0])
    for t in ("variants", "genome_sources", "user_allele_matches"):
        cur.execute(f"DELETE FROM {t} WHERE user_id = %s", (uid,))
    cur.execute("DELETE FROM users WHERE id = %s", (uid,))
    # m190 takes the old counts out of genome job lines.
    job = _insert(cur, "upload_jobs", {"id": "hud109-job", "user_id": P1, "job_type": "vcf", "status": "completed",
                                       "error_message": "Complete: 4,512,330 variants in 12.3min.",
                                       "progress_current": 4512330, "progress_total": 4512330})
    owner.commit()
    M190.migrate(ConnectionWrapper(owner))
    cur = owner.cursor()
    cur.execute("SELECT error_message, progress_current FROM upload_jobs WHERE id = %s", (job,))
    check("m190: an old genome job line loses its count", cur.fetchone() == ("Complete: variants in 12.3min.", None))
    cur.execute("DELETE FROM upload_jobs WHERE id = %s", (job,))
    owner.commit()

    # Leave person 1 as _apoe_checks found them.
    cur.execute("DELETE FROM variants WHERE user_id = %s AND id = ANY(%s)", (P1, list(ids.values())))
    cur.execute("DELETE FROM dna_insights WHERE user_id = %s AND title LIKE '%%-%%:%%'", (P1,))
    cur.execute("DELETE FROM health_actions WHERE user_id = %s AND dedupe_key LIKE 'hud109-%%'", (P1,))
    cur.execute("DELETE FROM absolute_risk WHERE user_id = %s", (P1,))
    cur.execute("DELETE FROM prs_scores WHERE user_id = %s AND pgs_id <> 'PGS000334'", (P1,))
    cur.execute("DELETE FROM user_gene_variant_counts WHERE user_id = %s AND symbol IN ('BCL3', 'BRCA2')", (P1,))
    owner.commit()
    owner.close()


def _run():
    global APP_URL
    _refuse_unless_throwaway()
    _reset()
    APP_URL = _app_url()
    # Only now, and only for this process: the app modules read DATABASE_URL
    # at import, and it must be the throwaway database, never the shell's.
    os.environ["DATABASE_URL"] = APP_URL
    os.environ.setdefault("JWT_SECRET_KEY", "rls-test-secret")
    sys.path.insert(0, ROOT)
    sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
    try:
        print("bootstrap")
        _bootstrap()
        _seed()
        _checks()
    except Exception as e:  # a crash is a failure, not a skip
        import traceback
        traceback.print_exc()
        failures.append(f"raised {type(e).__name__}: {e}")
    try:
        if APP_URL and not any(f.startswith("raised") and "bootstrap" in f for f in failures):
            _deletion_checks()
    except Exception as e:
        import traceback
        traceback.print_exc()
        failures.append(f"deletion raised {type(e).__name__}: {e}")
    finally:
        try:
            import dna_server as D
            if D._pg_conn is not None:
                D._pg_conn.close()
        except Exception:
            pass
        _drop()
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
