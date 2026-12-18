#!/usr/bin/env python3
"""The variant page's "Cited in" query on a real Postgres (HUD-367 step 4).

test_variant_cited_in.py pins the rules on SQLite. This bootstraps a
throwaway database from the code, as a non-superuser app role, writes
insights through the real schema, and runs the real _cited_in through the
app's connection: the `lower(sources) LIKE ?` prefilter, the exact rsID
match, per-person scoping and the APOE disclosure filter.

`CITED_IN_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster; it creates and drops one database and one role. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere
else it fails. scripts/pg-suite.sh runs it.

  docker run -d --rm --name ci-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:55447:5432 postgres:16
  CITED_IN_TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55447/postgres \\
      .venv/bin/python backend/routers/test_variant_cited_in_pg.py
  docker stop ci-pg
"""

from __future__ import annotations

import io
import json
import os
import sys
import types
from contextlib import redirect_stdout
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("CITED_IN_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs CITED_IN_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: CITED_IN_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_citedin_test"
APP_ROLE = "hh_citedin_app"
APP_PASSWORD = "hh-citedin-app"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: CITED_IN_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
APP_URL = f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}"

os.environ["DATABASE_URL"] = APP_URL
os.environ.setdefault("JWT_SECRET_KEY", "citedin-pg-test")
os.environ["USAGE_RECORDING"] = "0"
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

ME, OTHER = 1401, 1402
RSID = "rs1801133"
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def _drop():
    c = _admin()
    cur = c.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    cur.execute(f"DROP ROLE IF EXISTS {APP_ROLE}")
    c.close()


def _reset():
    _drop()
    c = _admin()
    cur = c.cursor()
    cur.execute(f"CREATE ROLE {APP_ROLE} LOGIN NOSUPERUSER CREATEROLE PASSWORD %s", (APP_PASSWORD,))
    cur.execute(f"CREATE DATABASE {TEST_DB} OWNER {APP_ROLE}")
    c.close()


def _bootstrap():
    from backend import database
    log = io.StringIO()
    with redirect_stdout(log):
        database._get_pool()
    bad = [line for line in log.getvalue().splitlines() if "failed" in line.lower()]
    check("schema and migrations bootstrap as a non-superuser", not bad, bad)


def sql(q, params=None, fetch=True):
    c = psycopg2.connect(APP_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if fetch and cur.description else None
    c.close()
    return out


def _required(table):
    """NOT NULL columns without a default, other than the ones given."""
    return sql("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = %s "
               "AND is_nullable = 'NO' AND column_default IS NULL", [table])


_FILL = {"text": "x", "character varying": "x", "integer": 0, "bigint": 0, "real": 0, "double precision": 0,
         "boolean": False, "jsonb": "{}", "json": "{}"}


def insert(table, row):
    row = dict(row)
    for col, typ in _required(table):
        row.setdefault(col, _FILL.get(typ, "x"))
    cols = ", ".join(row)
    marks = ", ".join(["%s"] * len(row))
    sql(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()), fetch=False)


def _seed():
    for uid in (ME, OTHER):
        if sql("SELECT 1 FROM information_schema.tables WHERE table_name = 'users'"):
            insert("users", {"id": uid, "email": f"p{uid}@citedin.test"})

    def ins(id_, user, title, rsids, tier="T2", rank=1, body="Fixture body.", data_refs="[]"):
        insert("dna_insights", {"id": id_, "user_id": user, "domain": "other", "title": title,
                                "verdict": "VERDICT", "confidence": "likely", "body": body,
                                "sources": json.dumps([{"rsid": r, "source": "ClinVar"} for r in rsids]),
                                "data_refs": data_refs, "evidence_tier": tier, "rank": rank})

    ins(1, ME, "Folate metabolism", [RSID, "rs1801131"])
    ins(2, ME, "Homocysteine", ["RS1801133"], rank=2)
    ins(3, ME, "Longer rsID", ["rs18011330"])
    ins(4, OTHER, "Another person's insight", [RSID])
    ins(5, ME, "Neutral title", [RSID], body="Placeholder text naming APOE ε4.", rank=0)
    ins(6, ME, "Wildcard", ["rs1%01133"])


def _set_pref(value):
    from backend.services import disclosure as DISC
    sql("DELETE FROM user_preferences WHERE user_id = %s", [ME], fetch=False)
    if value:
        insert("user_preferences", {"user_id": ME, "key": DISC.TOPICS["apoe"], "value": json.dumps(value)})


def cited(pref, user=ME, rsid=RSID):
    from backend.database import get_db_context
    from backend.routers import variants as V
    from backend.services import disclosure as DISC
    _set_pref(pref)
    with get_db_context() as conn:
        return [c.id for c in V._cited_in(conn, user, rsid, DISC.apoe_hidden(conn, user))]


def test_query():
    got = cited("show")
    check("show: the citing insights, in rank order, exact rsID, any case", got == [5, 1, 2], got)
    check("another person's insight is never listed", 4 not in got and cited("show", OTHER) == [4], got)
    for pref in ("hide", "ask", None):
        got = cited(pref)
        check(f"{pref or 'no preference'}: the APOE insight is dropped", got == [1, 2], got)
    check("a % in the text widens only the prefilter", 6 not in cited("show"))
    check("a wildcard rsID lists nothing", cited("show", rsid="rs%") == [] and cited("show", rsid="_") == [])


def _run():
    _reset()
    try:
        _bootstrap()
        _seed()
        test_query()
    finally:
        _drop()
    if failures:
        print(f"\n{len(failures)} FAILED: {failures}")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
