#!/usr/bin/env python3
"""user_allele_matches built on a real Postgres, at a split site (HUD-323).

test_split_multiallelic.py proves the reading of a multi-allelic site
stored one row per ALT without a database. This runs the builder itself,
refresh_allele_matches, against the real schema: the split-site query
(a row-value IN over a GROUP BY), the COPY, one match per study per site
rather than one per ALT, and another person's row at the same position
never turning this person's single row into a "split site".

`ALLELE_MATCHES_TEST_DATABASE_URL` names a superuser login on a local
throwaway cluster (scripts/pg-suite.sh provides one). It creates and drops
one database, `hh_allele_matches_test`. Unset under ./scripts/test.sh
(FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("ALLELE_MATCHES_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs ALLELE_MATCHES_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: ALLELE_MATCHES_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_allele_matches_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: ALLELE_MATCHES_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="allele_matches_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "allele-matches-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("POSTHOG_ENABLED", None)

UID, OTHER = 3001, 3002
failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def sql(q, params=None, fetch=True):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if fetch and cur.description else None
    c.close()
    return out


def variant(uid, chrom, pos, rsid, ref, alt, gt, zyg="heterozygous") -> int:
    return sql("INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, zygosity) "
               "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
               (uid, chrom, pos, rsid, ref, alt, gt, zyg))[0][0]


def gwas(rsid, risk, key) -> int:
    return sql("INSERT INTO gwas_associations (rsid, risk_allele, study_key, trait) "
               "VALUES (%s, %s, %s, 'a trait') RETURNING id", (rsid, f"{rsid}-{risk}", key))[0][0]


def matches(uid, source):
    return sql("SELECT source_id, variant_id, strand, copies, user_genotype, source_genotype, magnitude "
               "FROM user_allele_matches WHERE user_id = %s AND source = %s ORDER BY source_id, variant_id",
               (uid, source))


def main() -> int:
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.cursor().execute(f"CREATE DATABASE {TEST_DB}")
    c.close()
    try:
        from backend import database
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            database._get_pool()
        bad = [ln for ln in log.getvalue().splitlines() if "failed" in ln.lower()]
        check("schema and migrations bootstrap", not bad, bad)
        for uid, email in ((UID, "pat@allelematches.test"), (OTHER, "sam@allelematches.test")):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, email), fetch=False)

        # The importers create these (pipeline/gwas_client.py swaps a staging
        # table in); the builder reads only these columns.
        sql("CREATE TABLE IF NOT EXISTS gwas_associations (id SERIAL PRIMARY KEY, rsid TEXT, "
            "risk_allele TEXT, study_key TEXT, trait TEXT)", fetch=False)
        sql("CREATE TABLE IF NOT EXISTS pharmgkb_annotations (id SERIAL PRIMARY KEY, rsid TEXT, "
            "clinical_annotation_id TEXT)", fetch=False)

        # A site with two ALTs, stored as two rows; one ordinary site; and
        # the other person's single row at the split site's position.
        v1 = variant(UID, "chr1", 100, "rs1", "A", "G", "1/0")
        v2 = variant(UID, "chr1", 100, "rs1", "A", "C", "0/1")
        v3 = variant(UID, "chr2", 200, "rs2", "C", "T", "0/1")
        variant(UID, "chr3", 300, "rs3", "A", "G", "1/0")
        variant(UID, "chr3", 300, "rs3", "AT", "A", "0/1")
        o1 = variant(OTHER, "chr1", 100, "rs1", "A", "G", "0/1")
        g_ref = gwas("rs1", "A", "s-ref")
        g_g = gwas("rs1", "G", "s-g")
        g_c = gwas("rs1", "C", "s-c")
        g_2 = gwas("rs2", "T", "s-2")
        g_3 = gwas("rs3", "A", "s-3")
        sql("INSERT INTO snpedia_annotations (rsid, orientation) VALUES ('rs1', 'plus')", fetch=False)
        sql("INSERT INTO genotype_annotations (rsid, genotype, magnitude, repute, summary) VALUES "
            "('rs1', '(C;G)', 3, 'Bad', 'theirs'), ('rs1', '(A;G)', 0, 'Good', 'not theirs')", fetch=False)

        from backend.services.allele_matches import refresh_allele_matches
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            counts = refresh_allele_matches(UID)
            refresh_allele_matches(OTHER)
        check("split sites counted per person", counts.get("split_sites") == 2, counts)

        rows = {r[0]: r for r in matches(UID, "gwas")}
        check("one match per study at a split site, not one per ALT",
              sorted(rows) == sorted([g_ref, g_g, g_c, g_2, g_3]) and len(matches(UID, "gwas")) == 5,
              matches(UID, "gwas"))
        check("risk allele = ref at a split site: 0 copies", rows[g_ref][3] == 0, rows.get(g_ref))
        check("each ALT at a merged G/C site: strand ambiguous, no copies asserted",
              rows[g_g][2] == "ambiguous" and rows[g_g][3] is None
              and rows[g_c][2] == "ambiguous" and rows[g_c][3] is None, (rows.get(g_g), rows.get(g_c)))
        check("the match is on the first SNV row", rows[g_ref][1] == v1, rows.get(g_ref))
        check("the person's genotype is both ALTs", rows[g_ref][4] == "(C;G)", rows.get(g_ref))
        check("an ordinary site is read as before", rows[g_2][1] == v3 and rows[g_2][3] == 1, rows.get(g_2))
        check("SNV + padded deletion: the deletion's haplotype has the reference base at the SNV",
              rows[g_3][3] == 1 and rows[g_3][4] == "(A;G)", rows.get(g_3))

        sn = matches(UID, "snpedia")
        check("SNPedia: one row, the page for the person's two ALTs",
              len(sn) == 1 and sn[0][5] == "(C;G)" and sn[0][6] == 3, sn)

        other = {r[0]: r for r in matches(OTHER, "gwas")}
        check("another person's single row is read alone, unchanged",
              other.get(g_ref, (None, None, None, None))[3] == 1 and other[g_ref][1] == o1, other)
        check("no match row for one person points at another's variant",
              not sql("SELECT 1 FROM user_allele_matches m JOIN variants v ON v.id = m.variant_id "
                      "WHERE m.user_id <> v.user_id"))
        check("the second ALT's row carries no match of its own",
              not sql("SELECT 1 FROM user_allele_matches WHERE variant_id = %s", (v2,)))
    finally:
        database_close()
        c = _admin()
        c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        c.close()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall ok")
    return 1 if failures else 0


def database_close() -> None:
    with contextlib.suppress(Exception):
        from backend import database
        pool = getattr(database, "_pool", None)
        if pool is not None:
            pool.closeall()


if __name__ == "__main__":
    sys.exit(main())
