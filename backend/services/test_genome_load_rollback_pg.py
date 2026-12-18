#!/usr/bin/env python3
"""A rolled-back genome load on a real Postgres (HUD-400).

load_genome is one transaction (HUD-133). The QC concordance sample used to
be taken on a connection of its own and committed before the load deleted
anything, so after a load that rolled back, the sample described the genome
that stayed, and the next QC compared that genome with itself. Here the
sample is taken on the load's cursor, so it rolls back with the load. This
runs the real loader, the real sample SQL and QC's concordance read:

  * a load that succeeds samples the genome it replaces;
  * a load that fails leaves the variants and the sample as they were, so
    QC still compares the current genome with the one before it;
  * another person's sample is never touched;
  * the failed job's line says the previous genome is unchanged only when
    there is one that this job didn't write;
  * the allele-match rebuild waits for a load's lock before it takes any
    row lock (it deadlocked with the load's cascade), and a load that finds
    the rebuild holding it is refused as busy;
  * a depth upload takes the same lock, and is refused as busy while a load
    holds it (HUD-424).

`GENOME_LOAD_TEST_DATABASE_URL` names a superuser login on a local
throwaway cluster (scripts/pg-suite.sh provides one). It creates and drops
one database, `hh_genome_load_test`. Unset under ./scripts/test.sh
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

URL = os.environ.get("GENOME_LOAD_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs GENOME_LOAD_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: GENOME_LOAD_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_genome_load_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: GENOME_LOAD_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="genome_load_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "genome-load-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("POSTHOG_ENABLED", None)

UID, OTHER, FRESH = 4001, 4002, 4003
COLS = ("user_id", "chrom", "pos", "rsid", "ref", "alt", "genotype", "zygosity")
SITES = 600            # about 24 land in the 1-in-25 sample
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


def genome(uid, genotype, zygosity, fail_after_first=False):
    """Batches of COPY lines: the same sites, one genotype throughout."""
    def gen():
        lines = []
        for i in range(SITES):
            lines.append(f"{uid}\tchr1\t{1000 + i * 7}\trs{i}\tA\tG\t{genotype}\t{zygosity}")
            if len(lines) == 100:
                yield lines
                lines = []
                if fail_after_first:
                    raise RuntimeError("worker died mid-file")
        if lines:
            yield lines
    return gen()


def load(uid, job_id, batches, sha, snapshot=None):
    from backend.database import get_raw_connection, return_raw_connection
    from backend.services.genome_qc import snapshot_concordance_sample
    from backend.services.genome_store import GenomeSource, load_genome
    raw = get_raw_connection()
    try:
        return load_genome(raw, uid, GenomeSource(kind="wgs_vcf", file_sha256=sha, job_id=job_id),
                           batches, COLS, log=lambda _m: None,
                           snapshot=snapshot or (lambda cur, platform:
                                                 snapshot_concordance_sample(cur, uid, platform=platform)))
    finally:
        return_raw_connection(raw)


def sample(uid):
    return sql("SELECT chrom, pos, ref, alt, genotype FROM genome_concordance_sample "
               "WHERE user_id = %s ORDER BY pos", (uid,))


def genotypes(uid):
    return {r[0] for r in sql("SELECT DISTINCT genotype FROM variants WHERE user_id = %s", (uid,))}


def concordance(uid):
    from backend.database import get_db_context
    from backend.services.genome_qc import _concordance
    with get_db_context() as c:
        return _concordance(c, uid)


def _run() -> int:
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
        for uid in (UID, OTHER, FRESH):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"p{uid}@genomeload.test"), fetch=False)
        sql("INSERT INTO genome_concordance_sample (user_id, chrom, pos, ref, alt, genotype, source_platform) "
            "VALUES (%s, 'chr9', 9, 'C', 'T', '0/1', 'wgs')", (OTHER,), fetch=False)
        other_before = sample(OTHER)

        # Genome A, then genome B: B's load samples A.
        load(UID, "job-a", genome(UID, "0/1", "heterozygous"), "sha-a")
        check("a first load has no earlier genome to sample", sample(UID) == [], sample(UID))
        load(UID, "job-b", genome(UID, "1/1", "homozygous_alt"), "sha-b")
        after_b = sample(UID)
        check("a load samples the genome it replaces", after_b and {r[4] for r in after_b} == {"0/1"},
              after_b[:3])
        check("the sample is the 1-in-25 subset", 0 < len(after_b) < SITES // 5, len(after_b))
        rate_b, n_b, _ = concordance(UID)
        check("QC compares B with A", n_b == len(after_b) and rate_b == 0.0, (rate_b, n_b))

        # Genome C fails after its first batch.
        try:
            load(UID, "job-c", genome(UID, "0/0", "homozygous_ref", fail_after_first=True), "sha-c")
            check("the failed load raises", False)
        except RuntimeError:
            check("the failed load raises", True)
        check("the failed load leaves genome B", genotypes(UID) == {"1/1"}
              and sql("SELECT COUNT(*) FROM variants WHERE user_id = %s", (UID,))[0][0] == SITES,
              genotypes(UID))
        check("the failed load leaves the sample as it was (still A, not B)", sample(UID) == after_b,
              sample(UID)[:3])
        rate_c, n_c, _ = concordance(UID)
        check("QC after the rollback still compares B with A, not with itself",
              (rate_c, n_c) == (rate_b, n_b), (rate_c, n_c))
        primary = sql("SELECT job_id FROM genome_sources WHERE user_id = %s AND is_primary", (UID,))
        check("B is still the primary source", primary == [("job-b",)], primary)
        check("no source row is left for the failed load",
              not sql("SELECT 1 FROM genome_sources WHERE job_id = 'job-c'"))
        check("another person's sample is untouched", sample(OTHER) == other_before, sample(OTHER))
        check("the advisory lock was released",
              not sql("SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted"))

        # The failed job's line.
        from backend.routers import upload as up
        base = up._genome_text("error")
        check("failed load: the line says the previous genome is unchanged",
              up._genome_kept_line(UID, "job-c", base) == f"{base} {up.GENOME_KEPT}",
              up._genome_kept_line(UID, "job-c", base))
        check("a job whose own genome committed: no such line",
              up._genome_kept_line(UID, "job-b", base) == base)
        check("a first import that failed: no such line",
              up._genome_kept_line(FRESH, "job-x", base) == base)
        sql("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, zygosity) "
            "VALUES (%s, 'chr1', 5, 'A', 'G', '0/1', 'heterozygous')", (FRESH,), fetch=False)
        check("a genome from before genome_sources counts as the previous genome",
              up._genome_kept_line(FRESH, "job-x", base) == f"{base} {up.GENOME_KEPT}")
        check("the line fits status_line", len(f"{base} {up.GENOME_KEPT}") <= 300)

        # The allele-match rebuild and the load's lock.
        import threading
        import time
        from backend.services.allele_matches import refresh_allele_matches
        from backend.services.genome_store import IMPORT_LOCK_NAMESPACE, ImportInProgress, _lock_key
        sql("CREATE TABLE IF NOT EXISTS gwas_associations (id SERIAL PRIMARY KEY, rsid TEXT, "
            "risk_allele TEXT, study_key TEXT, trait TEXT)", fetch=False)
        sql("CREATE TABLE IF NOT EXISTS pharmgkb_annotations (id SERIAL PRIMARY KEY, rsid TEXT, "
            "clinical_annotation_id TEXT)", fetch=False)
        sql("INSERT INTO gwas_associations (rsid, risk_allele, study_key, trait) "
            "VALUES ('rs3', 'rs3-G', 's-1', 'a trait')", fetch=False)
        holder = psycopg2.connect(DB_URL)
        holder.autocommit = True
        holder.cursor().execute("SELECT pg_advisory_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
        done: dict = {}

        def rebuild():
            # Not redirect_stdout: that swaps sys.stdout for every thread.
            done["counts"] = refresh_allele_matches(UID, log=lambda _m: None)
        t = threading.Thread(target=rebuild, daemon=True)
        t.start()
        t.join(2.0)
        check("the rebuild waits while a load holds the person's lock", t.is_alive() and not done)
        check("and holds no match-row lock while it waits",
              not sql("SELECT 1 FROM pg_locks l JOIN pg_class c ON c.oid = l.relation "
                      "WHERE c.relname = 'user_allele_matches' AND l.mode = 'RowExclusiveLock'"))
        holder.cursor().execute("SELECT pg_advisory_unlock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
        t.join(30.0)
        check("once the load lets go, the rebuild runs on the genome it left",
              not t.is_alive() and done.get("counts", {}).get("gwas") == 1, done)
        check("matches point at the current genome's rows",
              sql("SELECT v.genotype FROM user_allele_matches m JOIN variants v ON v.id = m.variant_id "
                  "WHERE m.user_id = %s", (UID,)) == [("1/1",)])

        # The rebuild's lock held mid-transaction: a load waits for it.
        from backend.services import allele_matches as AM
        from backend.services import genome_store as GS
        saved_wait, GS.IMPORT_LOCK_WAIT_S = GS.IMPORT_LOCK_WAIT_S, 1.5
        try:
            holder.autocommit = False
            hc = holder.cursor()
            hc.execute("SELECT pg_advisory_xact_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
            started = time.time()
            try:
                load(UID, "job-d", genome(UID, "0/0", "homozygous_ref"), "sha-d")
                check("a load still blocked after its wait is refused as busy", False)
            except ImportInProgress as e:
                check("a load still blocked after its wait is refused as busy",
                      time.time() - started >= 1.4 and str(e) == GS.IMPORT_BUSY, round(time.time() - started, 1))
            check("and changes nothing", genotypes(UID) == {"1/1"}, genotypes(UID))
            # Freed within the wait: the load goes through.
            GS.IMPORT_LOCK_WAIT_S = 20
            threading.Timer(1.0, holder.rollback).start()
            started = time.time()
            load(UID, "job-e", genome(UID, "0/0", "homozygous_ref"), "sha-e")
            waited = time.time() - started
            check("a load that arrives mid-rebuild waits for it, then goes through, cascading the old matches away",
                  waited >= 0.9 and genotypes(UID) == {"0/0"}
                  and not sql("SELECT 1 FROM user_allele_matches WHERE user_id = %s", (UID,)), round(waited, 1))
        finally:
            GS.IMPORT_LOCK_WAIT_S = saved_wait
            holder.close()

        # A rebuild that can't get the lock in time gives up, and the
        # all-users rebuild skips that person and rebuilds the rest.
        variant_rows = "INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, zygosity) " \
                       "VALUES (%s, 'chr1', 1021, 'rs3', 'A', 'G', '0/1', 'heterozygous')"
        sql(variant_rows, (OTHER,), fetch=False)
        holder = psycopg2.connect(DB_URL)
        holder.autocommit = True
        holder.cursor().execute("SELECT pg_advisory_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
        saved_t, AM.LOAD_LOCK_TIMEOUT_MS = AM.LOAD_LOCK_TIMEOUT_MS, 1000
        try:
            started = time.time()
            try:
                refresh_allele_matches(UID, log=lambda _m: None)
                check("a rebuild past its lock_timeout raises ImportInProgress", False)
            except ImportInProgress:
                check("a rebuild past its lock_timeout raises ImportInProgress", time.time() - started < 10)
            res = AM.refresh_all_allele_matches(log=lambda _m: None)
            check("the all-users rebuild skips the person being loaded",
                  res.get(UID) == {"skipped": "genome_load_running"}, res)
            check("and rebuilds everyone else", res.get(OTHER, {}).get("gwas") == 1, res)
        finally:
            AM.LOAD_LOCK_TIMEOUT_MS = saved_t
            holder.close()
        check("the rebuild waits at most 30s for a load",
              AM.LOAD_LOCK_TIMEOUT_MS == 30_000)

        # A depth upload and the load's lock (HUD-424).
        from backend.database import get_db_context
        from pipeline import depth as D
        depth_file = TMP / "depth.tsv"
        depth_file.write_text("chr1\t1000\t31\nchr1\t1007\t12\n")

        def depth_rows(uid):
            return sql("SELECT pos, depth FROM user_locus_depth WHERE user_id = %s ORDER BY pos", (uid,))

        def upload_depth(uid):
            with get_db_context() as c:
                return D.import_depth(c, uid, depth_file, only_sites=False, log=lambda _m: None)

        holder = psycopg2.connect(DB_URL)
        holder.autocommit = True
        holder.cursor().execute("SELECT pg_advisory_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
        saved_d, D.DEPTH_LOCK_WAIT_S = D.DEPTH_LOCK_WAIT_S, 1.0
        try:
            started = time.time()
            try:
                upload_depth(UID)
                check("a depth upload while a load holds the lock is refused as busy", False)
            except ImportInProgress as e:
                check("a depth upload while a load holds the lock is refused as busy",
                      str(e) == GS.IMPORT_BUSY and time.time() - started >= 0.9, str(e))
            check("and writes no depth rows", depth_rows(UID) == [], depth_rows(UID))
            holder.cursor().execute("SELECT pg_advisory_unlock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
            res = upload_depth(UID)
            check("once the load lets go, the upload writes its rows",
                  res["stored"] == 2 and depth_rows(UID) == [(1000, 31), (1007, 12)], res)
            check("the upload's lock is gone after its commit",
                  not sql("SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted"))
            # A load on one person doesn't block another's upload.
            holder.cursor().execute("SELECT pg_advisory_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(OTHER)))
            depth_file.write_text("chr1\t1000\t44\n")
            upload_depth(UID)
            check("a load lock on one person doesn't block another's upload",
                  depth_rows(UID) == [(1000, 44), (1007, 12)], depth_rows(UID))
            holder.cursor().execute("SELECT pg_advisory_unlock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(OTHER)))
            # The step after the import takes the lock too.
            holder.cursor().execute("SELECT pg_advisory_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
            try:
                with get_db_context() as c:
                    D.after_depth_loaded(c, UID, log=lambda _m: None)
                check("the step after the depth import is refused while a load runs", False)
            except ImportInProgress:
                check("the step after the depth import is refused while a load runs", True)
            holder.cursor().execute("SELECT pg_advisory_unlock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))

            # The route turns busy into a 409 and a malformed file into a 400.
            import asyncio
            from fastapi import HTTPException, UploadFile
            from backend.routers import upload as up2
            class _U:
                user_id, email = UID, f"p{UID}@genomeload.test"
            def post(data: bytes):
                f = UploadFile(file=io.BytesIO(data), filename="d.tsv")
                try:
                    asyncio.run(up2.upload_depth(file=f, user=_U()))
                except HTTPException as e:
                    return e.status_code, e.detail
                return 200, None
            holder.cursor().execute("SELECT pg_advisory_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
            code, detail = post(b"chr1\t1000\t31\n")
            check("the depth route answers 409 with the busy text while a load runs",
                  code == 409 and detail == GS.IMPORT_BUSY, (code, detail))
            holder.cursor().execute("SELECT pg_advisory_unlock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
            code, _d = post(b"not a depth line\n")
            check("a malformed depth file is still a 400", code == 400, code)

            # The other direction: a load is refused while an upload holds the lock.
            hold = psycopg2.connect(DB_URL)
            hold.cursor().execute("SELECT pg_advisory_xact_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(UID)))
            saved_w, GS.IMPORT_LOCK_WAIT_S = GS.IMPORT_LOCK_WAIT_S, 0.6
            try:
                load(UID, "job-depth", genome(UID, "0/0", "homozygous_ref"), "sha-depth")
                check("a load is refused as busy while a depth upload holds the lock", False)
            except ImportInProgress:
                check("a load is refused as busy while a depth upload holds the lock", True)
            finally:
                GS.IMPORT_LOCK_WAIT_S = saved_w
                hold.rollback()
                hold.close()
        finally:
            D.DEPTH_LOCK_WAIT_S = saved_d
            holder.close()

        # A sample that fails: the one the savepoint brings back is the
        # genome before last, so it is cleared, and QC says there is none.
        before = sample(UID)
        check("a sample is on record before the failing one", bool(before))

        def broken(cur, platform):
            cur.execute("INSERT INTO genome_concordance_sample (user_id) VALUES (NULL)")
        load(UID, "job-f", genome(UID, "1/1", "homozygous_alt"), "sha-f", snapshot=broken)
        check("a failed sample leaves no sample, not the genome before last", sample(UID) == [], sample(UID)[:3])
        _, n_f, note = concordance(UID)
        check("QC reports no previous genome sample on record",
              n_f == 0 and note == "no previous genome sample on record", note)
        check("and the load itself went through", genotypes(UID) == {"1/1"}, genotypes(UID))

        # An array being replaced is sampled as an array.
        sql("UPDATE genome_sources SET kind = 'array' WHERE user_id = %s AND is_primary", (UID,), fetch=False)
        load(UID, "job-g", genome(UID, "0/1", "heterozygous"), "sha-g")
        plats = {r[0] for r in sql("SELECT DISTINCT source_platform FROM genome_concordance_sample "
                                   "WHERE user_id = %s", (UID,))}
        check("a replaced array's sample is labeled array", plats == {"array"}, plats)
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
    sys.exit(_run())
