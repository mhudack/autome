#!/usr/bin/env python3
"""activation.has_any on a real Postgres (HUD-319).

The existence check behind the line sent after an empty MCP read, against
a throwaway database bootstrapped from the code (backend/database.py and
every migration), so each table and column it names is the real one:

  * every category's query runs on the real schema (False, never None,
    for a person with nothing);
  * a person with rows reads True, a person without reads False;
  * another person's rows never count;
  * end to end: record_call sends "This person has a genome on record…"
    to someone with a genome and "No genome yet" to someone without.

`HAS_ANY_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster (scripts/pg-suite.sh gives it one). It creates and drops one
database, `hh_has_any_test`, and nothing cluster-wide. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset
anywhere else it fails.

  docker run -d --rm --name has-any-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55441:5432 postgres:16
  HAS_ANY_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55441/postgres \\
      .venv/bin/python backend/services/test_has_any_pg.py
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("HAS_ANY_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs HAS_ANY_TEST_DATABASE_URL; run scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: HAS_ANY_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_has_any_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: HAS_ANY_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="has_any_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "has-any-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("POSTHOG_ENABLED", None)

GENOME_AND_FOOD, LEGACY_GENOME_AND_OURA, NOTHING = 4001, 4002, 4003

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _reset():
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.cursor().execute(f"CREATE DATABASE {TEST_DB}")
    c.close()


def _drop():
    try:
        c = _admin()
        c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        c.close()
    except Exception as e:  # noqa: BLE001 — cleanup must not hide the result
        print(f"  (cleanup: {e})")


def sql(q, params=None):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    c.close()


def _bootstrap():
    from backend import database
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        database._get_pool()
    bad = [line for line in log.getvalue().splitlines() if "failed" in line.lower()]
    check("schema and every migration bootstrap", not bad, bad)


def _seed():
    for uid in (GENOME_AND_FOOD, LEGACY_GENOME_AND_OURA, NOTHING):
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"p{uid}@has-any.test"))
    sql("INSERT INTO genome_sources (user_id, kind, is_primary) VALUES (%s, 'wgs_vcf', TRUE)", (GENOME_AND_FOOD,))
    sql("INSERT INTO food_log (user_id, food_name, meal, log_date) VALUES (%s, 'x', 'lunch', '2026-10-01')",
        (GENOME_AND_FOOD,))
    # A genome loaded before genome_sources existed: variant rows only.
    sql("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype) VALUES (%s, 'chr1', 1000, 'A', 'G', '0/1')",
        (LEGACY_GENOME_AND_OURA,))
    sql("INSERT INTO oura_tags (user_id, id, day) VALUES (%s, 't1', '2026-10-01')", (LEGACY_GENOME_AND_OURA,))


def test_every_category_runs_on_the_real_schema():
    from backend.services import activation as A
    got = {cat: A.has_any(NOTHING, cat) for cat in A.HAS_ANY_TABLES}
    check("a person with nothing reads False in every category (None = the query failed)",
          all(v is False for v in got.values()), got)


def test_rows_count_only_for_their_owner():
    from backend.services import activation as A
    check("genome_sources row → has a genome", A.has_any(GENOME_AND_FOOD, "genome") is True)
    check("variant rows only → has a genome", A.has_any(LEGACY_GENOME_AND_OURA, "genome") is True)
    check("food_log row → has food", A.has_any(GENOME_AND_FOOD, "food") is True)
    check("oura_tags row → has Oura", A.has_any(LEGACY_GENOME_AND_OURA, "oura") is True)
    check("no Oura rows → no Oura", A.has_any(GENOME_AND_FOOD, "oura") is False)
    check("no food rows → no food", A.has_any(LEGACY_GENOME_AND_OURA, "food") is False)
    check("two other people's genomes don't count", A.has_any(NOTHING, "genome") is False)
    check("another person's food doesn't count", A.has_any(NOTHING, "food") is False)
    check("another person's Oura doesn't count", A.has_any(NOTHING, "oura") is False)


def test_record_call_end_to_end():
    from backend.services import activation as A, funnel as F
    saved = F.note_active
    F.note_active = lambda uid, kind: None
    try:
        msg = A.record_call(GENOME_AND_FOOD, "get_genetic_risk", {"kind": "prs", "condition": "zzz"}, [])
        check("genome on record → 'This person has a genome on record'",
              msg == A.MATCHED_NOTHING_BY_TOOL["get_genetic_risk:prs"], msg)
        msg = A.record_call(NOTHING, "get_genetic_risk", {"kind": "prs", "condition": "zzz"}, [])
        check("no genome → 'No genome yet'", msg == A.NO_DATA["genome"].format(base=A._public_base()), msg)
        msg = A.record_call(GENOME_AND_FOOD, "get_nutrition", {"view": "log", "date": "2026-09-01"}, [])
        check("food on record, an empty day → other records", msg == A.MATCHED_NOTHING, msg)
    finally:
        F.note_active = saved


def _run():
    _reset()
    try:
        print("bootstrap")
        _bootstrap()
        _seed()
        for name in ("test_every_category_runs_on_the_real_schema", "test_rows_count_only_for_their_owner",
                     "test_record_call_end_to_end"):
            print(f"\n{name}")
            try:
                globals()[name]()
            except Exception as e:  # noqa: BLE001 — a crash is a failure
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    finally:
        try:
            from backend import database
            if database._pool is not None:
                database._pool.closeall()
                database._pool = None
        except Exception:  # noqa: BLE001
            pass
        _drop()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
