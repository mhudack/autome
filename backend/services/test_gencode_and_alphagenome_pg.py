#!/usr/bin/env python3
"""Postgres integration proof for HUD-510: m254, RLS isolation, grant-preserving
GENCODE reload, and wgs_analyses APOE gating against a real Postgres cluster.

Runs under `scripts/pg-suite.sh` (or manually with HUD510_TEST_DATABASE_URL).
Under `./scripts/test.sh` (FULLDNA_TEST_SUITE=1 without the URL), prints
"needs HUD510_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh" and exits 0.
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

URL = os.environ.get("HUD510_TEST_DATABASE_URL", "").strip()
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs HUD510_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: set HUD510_TEST_DATABASE_URL to a throwaway Postgres database")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402
from psycopg2.extras import RealDictCursor  # noqa: E402

TEST_DB = "hh_hud510_test"
APP_ROLE = "hh_hud510_app"
APP_PASSWORD = "hh-hud510-app"
HH_APP_PASSWORD = "hh-hud510-runtime-app"

FAILS: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  ({detail})"))
    if not cond:
        FAILS.append(name)


def _denied(fn) -> bool:
    try:
        fn()
        return False
    except psycopg2.Error:
        return True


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

    def executemany(self, sql, seq):
        c = self._conn.cursor()
        c.executemany(sql.replace("?", "%s"), seq)
        return c

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


def _setup_cluster() -> None:
    d = parse_dsn(URL)
    if d.get("host", "") not in ("localhost", "127.0.0.1", "::1"):
        sys.exit("FAIL: HUD510_TEST_DATABASE_URL must point to a local throwaway cluster")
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
    os.environ.setdefault("JWT_SECRET_KEY", "hud510-pg-test-secret")

    import dna_server as D
    from backend import database
    from backend.migrations import m254_gencode_and_alphagenome_avi as M254
    from backend.services import app_rls, rls_catalog, sql_reader
    from backend.services.test_gencode_and_alphagenome import _synthetic_gencode_rows
    from pipeline.gencode_client import import_gencode

    # 1. Bootstrap full schema + migrations as the non-superuser app owner role
    log_buf = io.StringIO()
    with contextlib.redirect_stdout(log_buf):
        database._get_pool()
    if database._pool is not None:
        database._pool.closeall()
        database._pool = None
    bad = [ln.strip() for ln in log_buf.getvalue().splitlines() if "failed" in ln.lower()]
    check("fresh Postgres bootstrap with m254 completes with 0 failures", not bad, bad)

    # 2. Verify m254 idempotency + production reader/app RLS upkeep + catalog cleanliness
    raw = psycopg2.connect(app_url)
    try:
        cur = raw.cursor()
        M254.migrate(_PGAdapter(raw))
        raw.commit()
        check("m254 migrate() is idempotent on Postgres", True)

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
        check("rls_catalog reports 0 problems on fresh Postgres with m254", problems == [], problems)

        # Seed two users + one carried variant for user 1 only + wgs_analyses
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('u1@example.test', 'U1', 'person') RETURNING id")
        u1 = cur.fetchone()[0]
        cur.execute("INSERT INTO users (email, name, kind) VALUES ('u2@example.test', 'U2', 'person') RETURNING id")
        u2 = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO variants (user_id, chrom, pos, ref, alt, rsid, genotype, zygosity, depth, genotype_quality) "
            "VALUES (%s, 'chr17', 10501, 'G', 'A', 'rs5551', '0/1', 'heterozygous', 40, 99)",
            (u1,),
        )
        cur.execute(
            "INSERT INTO alphagenome_avi_scores (chrom, pos, ref, alt, found, avi_phred, fetched_at) "
            "VALUES ('chr17', 10501, 'G', 'A', TRUE, 21.5, '2026-12-05T00:00:00Z')"
        )
        cur.execute(
            "INSERT INTO wgs_analyses (user_id, analysis, status, reason, platform, detail) "
            "VALUES (%s, 'rare_variant_annotation', 'assessed', 'test', 'wgs', '{}'), "
            "       (%s, 'carrier_panel', 'assessed', 'test', 'wgs', '{}')",
            (u1, u1),
        )
        raw.commit()

        # 3. Run import_gencode TWICE and prove OID & role grants survive!
        cur.execute("SELECT oid FROM pg_class WHERE relname = 'gencode_features'")
        oid_before = cur.fetchone()[0]

        n1 = import_gencode(source=_synthetic_gencode_rows(), conn=_PGAdapter(raw), log=lambda _m: None)
        n2 = import_gencode(source=_synthetic_gencode_rows(), conn=_PGAdapter(raw), log=lambda _m: None)
        cur.execute("SELECT oid FROM pg_class WHERE relname = 'gencode_features'")
        oid_after = cur.fetchone()[0]
        check("import_gencode twice preserves table OID and exact row count",
              oid_before == oid_after and n1 == n2 and n1 > 15, (oid_before, oid_after, n1, n2))

        # 4. Prove hh_app privileges on gencode_features & alphagenome_avi_scores
        admin = psycopg2.connect(URL)
        admin.autocommit = True
        try:
            admin.cursor().execute("ALTER ROLE hh_app LOGIN PASSWORD %s", (HH_APP_PASSWORD,))
        finally:
            admin.close()

        app_conn = psycopg2.connect(_runtime_app_url())
        try:
            ac = app_conn.cursor()
            ac.execute("SELECT COUNT(*) FROM gencode_features")
            check("hh_app can SELECT gencode_features after reload (grants preserved)", ac.fetchone()[0] == n2)
            check("hh_app cannot DELETE from gencode_features", _denied(lambda: ac.execute("DELETE FROM gencode_features")))
            app_conn.rollback()

            ac.execute("SELECT COUNT(*) FROM alphagenome_avi_scores")
            check("hh_app can SELECT alphagenome_avi_scores", ac.fetchone()[0] == 1)
            ac.execute(
                "INSERT INTO alphagenome_avi_scores (chrom, pos, ref, alt, found, avi_phred, fetched_at) "
                "VALUES ('chr17', 10502, 'C', 'T', TRUE, 18.0, '2026-12-05T00:00:00Z') "
                "ON CONFLICT (chrom, pos, ref, alt) DO NOTHING"
            )
            app_conn.commit()
            check("hh_app can INSERT into alphagenome_avi_scores", True)
            check("hh_app cannot UPDATE alphagenome_avi_scores",
                  _denied(lambda: ac.execute("UPDATE alphagenome_avi_scores SET avi_phred = 0")))
            app_conn.rollback()
            check("hh_app cannot DELETE from alphagenome_avi_scores",
                  _denied(lambda: ac.execute("DELETE FROM alphagenome_avi_scores")))
            app_conn.rollback()
        finally:
            app_conn.close()

        # 5. Prove per-person SQL reader RLS isolation for alphagenome_avi_scores + wgs_analyses
        sql_reader.ensure_role(raw, u1)
        sql_reader.ensure_role(raw, u2)
        for uid, exp_avi in ((u1, 1), (u2, 0)):
            with sql_reader.reader_connection(app_url, uid) as rc:
                cur_r = rc.cursor()
                cur_r.execute("SELECT COUNT(*) AS n FROM gencode_features")
                check(f"reader u{uid} can read gencode_features", cur_r.fetchone()["n"] == n2)
                cur_r.execute("SELECT COUNT(*) AS n FROM alphagenome_avi_scores")
                got_avi = cur_r.fetchone()["n"]
                check(f"reader u{uid} sees only carried alphagenome_avi_scores ({exp_avi})",
                      got_avi == exp_avi, got_avi)
                if uid == u1:
                    cur_r.execute("SELECT analysis FROM wgs_analyses")
                    seen = {row["analysis"] for row in cur_r.fetchall()}
                    check("reader u1 does NOT see rare_variant_annotation in wgs_analyses while APOE is hidden",
                          seen == {"carrier_panel"}, seen)
    finally:
        raw.close()

    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(_run())
