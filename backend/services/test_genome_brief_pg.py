#!/usr/bin/env python3
"""Postgres integration proof for m255 (`genome_labs_briefs`):
  1. Fresh Postgres bootstrap with m255 completes with 0 failures.
  2. `m255.migrate()` is idempotent on Postgres.
  3. `rls_catalog` reports 0 problems across all roles and policies.
  4. `hh_app` tenant isolation on `genome_labs_briefs` (user 1 vs user 2).
  5. `hh_readers` (`sql_reader`) APOE `SQL_GATED` filtering on
     `genome_labs_briefs`: hides `apoe_included = TRUE` when APOE is hidden,
     reveals it when `genome.apoe_disclosure = 'show'`, and never leaks rows
     across users.

Runs under `scripts/pg-suite.sh` (or manually with `GENOME_BRIEF_TEST_DATABASE_URL`).
Under `./scripts/test.sh` (`FULLDNA_TEST_SUITE=1` without a PG URL), prints a
skip note and exits 0.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mcp_server"))

URL = os.environ.get("GENOME_BRIEF_TEST_DATABASE_URL", "").strip()
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs GENOME_BRIEF_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: set GENOME_BRIEF_TEST_DATABASE_URL to a throwaway Postgres database")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402
from psycopg2.extras import RealDictCursor  # noqa: E402

TEST_DB = "hh_genome_brief_test"
APP_ROLE = "hh_genome_brief_owner"
APP_PASSWORD = "hh-genome-brief-owner"
HH_APP_PASSWORD = "hh-genome-brief-runtime-app"

FAILS: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  ({detail})"))
    if not cond:
        FAILS.append(name)


def _app_url() -> str:
    d = parse_dsn(URL)
    return f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{d.get('host', '127.0.0.1')}:{d.get('port', '5432')}/{TEST_DB}"


def _runtime_app_url() -> str:
    d = parse_dsn(URL)
    return f"postgresql://hh_app:{HH_APP_PASSWORD}@{d.get('host', '127.0.0.1')}:{d.get('port', '5432')}/{TEST_DB}"


class _PGAdapter:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        c = self._conn.cursor(cursor_factory=RealDictCursor)
        c.execute(sql.replace("?", "%s"), params or ())
        return c

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


def _setup_cluster() -> None:
    d = parse_dsn(URL)
    if d.get("host", "") not in ("localhost", "127.0.0.1", "::1"):
        sys.exit("FAIL: test database URL must point to a local throwaway cluster")
    admin = psycopg2.connect(URL)
    admin.autocommit = True
    try:
        cur = admin.cursor()
        cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        for role in (APP_ROLE, "hh_app", "hh_auth", "hh_ops", "hh_readers"):
            cur.execute(f"DROP ROLE IF EXISTS {role}")
        cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN CREATEROLE PASSWORD %s", (APP_PASSWORD,))
        cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    finally:
        admin.close()


def _run() -> int:
    _setup_cluster()
    app_url = _app_url()
    os.environ["DATABASE_URL"] = app_url
    os.environ.setdefault("JWT_SECRET_KEY", "genome-brief-pg-test-secret")

    import dna_server as D
    from backend import database
    from backend.migrations import m255_genome_labs_brief as M255
    from backend.services import app_rls, rls_catalog, sql_reader

    # 1. Full schema bootstrap with m255
    log_buf = io.StringIO()
    with contextlib.redirect_stdout(log_buf):
        database._get_pool()
    if database._pool is not None:
        database._pool.closeall()
        database._pool = None
    bad = [ln.strip() for ln in log_buf.getvalue().splitlines() if "failed" in ln.lower()]
    check("fresh Postgres bootstrap with m255 completes with 0 failures", not bad, bad)

    raw = psycopg2.connect(app_url)
    try:
        cur = raw.cursor()
        # 2. Idempotency
        M255.migrate(_PGAdapter(raw))
        raw.commit()
        check("m255 migrate() is idempotent on Postgres", True)

        # 3. RLS upkeep & rls_catalog 0 problems
        sql_reader.forget_schema()
        D.DATABASE_URL = app_url
        D.prepare_sql_readers()

        lists = D.reader_lists()
        cat = rls_catalog.read_catalog(cur)
        names = set(lists["owned"]) | set(lists["parent_owned"]) | set(lists["carried"])
        gated = {t: v for t, v in lists["gated"].items() if t in lists["owned"]}
        pref = {t: k for t, k in lists["pref_gated"].items() if t in lists["owned"]}
        state = sql_reader.read_state(cur, names, sorted(gated), sorted(pref))
        expected, granted = sql_reader.desired(
            state, lists["owned"], lists["parent_owned"], lists["shared"], lists["carried"], gated, pref
        )
        rels = {n: {"kind": r["kind"], "has_user_id": r["has_user_id"]} for n, r in cat["relations"].items()}
        app_wanted = app_rls.desired_from_lists(rels, lists)
        superuser = parse_dsn(URL).get("user", "postgres")
        problems = rls_catalog.catalog_problems(
            cat,
            expected=expected,
            granted=granted,
            parent_owned=D._SQL_PARENT_OWNED,
            privileged_ok={superuser},
            app_role=APP_ROLE,
            app=app_wanted,
        )
        check("rls_catalog reports 0 problems on fresh Postgres with m255", problems == [], problems)

        # Seed two users + both APOE-hidden and APOE-aware brief rows + real genomic/lab data
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('u1@example.test', 'U1', 'person') RETURNING id")
        u1 = cur.fetchone()[0]
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('u2@example.test', 'U2', 'person') RETURNING id")
        u2 = cur.fetchone()[0]

        # Seed real Postgres rows in pharmcat_recommendations (genes), prs_scores (z),
        # genome_sources, pharmcat_diplotypes, and blood_test_* so collect_brief_context
        # proves live Postgres column compatibility (no silent savepoint degradation!).
        cur.execute(
            "INSERT INTO genome_sources (user_id, kind, vendor, build_in, counts, is_primary) "
            "VALUES (%s, 'genome_bundle', NULL, 'GRCh38', '{\"variant_calls\": 4100000, \"apoe_excluded\": true}'::jsonb, TRUE)",
            (u1,),
        )
        cur.execute(
            "INSERT INTO pharmcat_diplotypes (user_id, gene, diplotype, phenotype, status) "
            "VALUES (%s, 'CYP2C19', '*1/*2', 'Intermediate Metabolizer', 'called')",
            (u1,),
        )
        cur.execute(
            "INSERT INTO pharmcat_recommendations (user_id, drug, source, genes, classification) "
            "VALUES (%s, 'clopidogrel', 'CPIC', 'CYP2C19', 'Strong')",
            (u1,),
        )
        cur.execute(
            "INSERT INTO prs_scores (user_id, pgs_id, trait, category, panel, raw_score, z, percentile, source, run_id, config_hash) "
            "VALUES (%s, 'PGS000018', 'Coronary artery disease', 'clinical', 'clinical', 0.42, 1.35, 91.2, 'vendored', 'run1', 'cfg1')",
            (u1,),
        )
        cur.execute(
            "INSERT INTO blood_test_reports (user_id, test_date, lab_name) VALUES (%s, '2026-12-01', 'Quest') RETURNING id",
            (u1,),
        )
        rep1 = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO blood_test_results (report_id, biomarker_name, value, unit, reference_low, reference_high, flag) "
            "VALUES (%s, 'Apolipoprotein B', 110.0, 'mg/dL', 40.0, 90.0, 'H')",
            (rep1,),
        )

        cur.execute(
            """
            INSERT INTO genome_labs_briefs
                (user_id, apoe_included, engine, model, title, summary_md, status, generated_at)
            VALUES
                (%s, FALSE, 'agy', 'agy-genomics', 'U1 No APOE', 'Clean summary for U1', 'ready', '2026-12-05T00:00:00Z'),
                (%s, TRUE,  'agy', 'agy-genomics', 'U1 With APOE', 'APOE-aware summary for U1', 'ready', '2026-12-05T00:00:00Z'),
                (%s, FALSE, 'anthropic', 'claude', 'U2 No APOE', 'Clean summary for U2', 'ready', '2026-12-05T00:00:00Z')
            """,
            (u1, u1, u2),
        )
        raw.commit()

        # 3b. Prove collect_brief_context reads real Postgres schema (genes, z, counts, labs) cleanly
        from backend.services.genome_brief import collect_brief_context
        pg_ctx = collect_brief_context(_PGAdapter(raw), u1, include_apoe=False)
        check("collect_brief_context on real Postgres reads genome_source.variant_calls (apoe_excluded=True)",
              pg_ctx["genome_source"].get("variant_calls") == 4100000, pg_ctx["genome_source"])
        check("collect_brief_context on real Postgres reads pharmcat_recommendations.genes",
              any(r["drug"] == "clopidogrel" and r["genes"] == "CYP2C19" for r in pg_ctx["pgx"]["cpic_highlights"]),
              pg_ctx["pgx"])
        check("collect_brief_context on real Postgres reads prs_scores.z & percentile",
              any(s["pgs_id"] == "PGS000018" and s["percentile"] == 91.2 for s in pg_ctx["prs"]["elevated"]),
              pg_ctx["prs"])
        check("collect_brief_context on real Postgres reads latest labs",
              pg_ctx["labs"]["out_of_range_count"] == 1, pg_ctx["labs"])

        # 4. Prove hh_app tenant isolation
        admin = psycopg2.connect(URL)
        admin.autocommit = True
        try:
            admin.cursor().execute("ALTER ROLE hh_app LOGIN PASSWORD %s", (HH_APP_PASSWORD,))
        finally:
            admin.close()

        app_conn = psycopg2.connect(_runtime_app_url())
        try:
            ac = app_conn.cursor()
            ac.execute("SELECT set_config('hh.user_id', %s, true)", (str(u1),))
            ac.execute("SELECT user_id, title FROM genome_labs_briefs ORDER BY apoe_included")
            rows_u1 = ac.fetchall()
            check("hh_app bound to u1 sees ONLY u1 rows (2 rows)",
                  len(rows_u1) == 2 and all(r[0] == u1 for r in rows_u1), rows_u1)

            # Attempt to write a row for u2 while bound to u1 -> RLS WITH CHECK violation
            denied_insert = False
            try:
                ac.execute(
                    "INSERT INTO genome_labs_briefs (user_id, apoe_included, engine, title, summary_md, generated_at) "
                    "VALUES (%s, TRUE, 'agy', 'Spoof', 'Bad', '2026-12-05T00:00:00Z')",
                    (u2,),
                )
            except psycopg2.Error:
                denied_insert = True
                app_conn.rollback()
            check("hh_app bound to u1 cannot INSERT row owned by u2", denied_insert)

            ac.execute("SELECT set_config('hh.user_id', %s, true)", (str(u2),))
            ac.execute("SELECT user_id, title FROM genome_labs_briefs")
            rows_u2 = ac.fetchall()
            check("hh_app bound to u2 sees ONLY u2 rows (1 row)",
                  rows_u2 == [(u2, "U2 No APOE")], rows_u2)
            app_conn.rollback()
        finally:
            app_conn.close()

        # 5. Prove hh_readers APOE SQL_GATED filtering on genome_labs_briefs
        sql_reader.ensure_role(raw, u1)
        sql_reader.ensure_role(raw, u2)

        # Default (APOE hidden): u1 reader sees ONLY apoe_included=FALSE
        with sql_reader.reader_connection(app_url, u1) as rc:
            cur_r = rc.cursor()
            cur_r.execute("SELECT apoe_included, title FROM genome_labs_briefs ORDER BY apoe_included")
            seen_hidden = [(r["apoe_included"], r["title"]) for r in cur_r.fetchall()]
            check("reader u1 with APOE hidden sees ONLY apoe_included=FALSE row",
                  seen_hidden == [(False, "U1 No APOE")], seen_hidden)

        # Enable APOE disclosure ('show') for u1: reader now sees both u1 rows, still 0 of u2
        cur.execute(
            "INSERT INTO user_preferences (user_id, key, value) VALUES (%s, 'genome.apoe_disclosure', '\"show\"')",
            (u1,),
        )
        raw.commit()
        with sql_reader.reader_connection(app_url, u1) as rc:
            cur_r = rc.cursor()
            cur_r.execute("SELECT user_id, apoe_included, title FROM genome_labs_briefs ORDER BY apoe_included")
            seen_shown = [(r["user_id"], r["apoe_included"], r["title"]) for r in cur_r.fetchall()]
            check("reader u1 with APOE=show sees both u1 rows and zero u2 rows",
                  seen_shown == [(u1, False, "U1 No APOE"), (u1, True, "U1 With APOE")], seen_shown)

        # u2 reader never sees u1 rows
        with sql_reader.reader_connection(app_url, u2) as rc:
            cur_r = rc.cursor()
            cur_r.execute("SELECT user_id, title FROM genome_labs_briefs")
            seen_u2 = [(r["user_id"], r["title"]) for r in cur_r.fetchall()]
            check("reader u2 sees ONLY u2's brief", seen_u2 == [(u2, "U2 No APOE")], seen_u2)
    finally:
        raw.close()

    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
