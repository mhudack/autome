#!/usr/bin/env python3
"""Bundle block depth on a real Postgres (HUD-321).

The verdicts themselves are tested without a database in
test_bundle_callability.py. This covers what only Postgres can show:

  migration  m225 bootstraps as a non-superuser: the new columns, the
             call_status CHECK, the partial index
  write      write_bundle_depth replaces the person's earlier bundle rows,
             keeps their samtools rows at other sites, lets the bundle's
             verdict win at a shared site and a callability row win over a
             block row, and never touches another person's rows
  read       site_calls on those rows: hom_ref / no_call / not_determined,
             with no inference from the deep calls around the gap
  backfill   pipeline/bundle_backfill.load writes depth, the call quality of
             the rows given and the source profile for one person only, and
             refuses a person whose primary genome is not whole-genome

`BUNDLE_DEPTH_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster; it creates and drops one database and one role. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere
else it fails. scripts/pg-suite.sh runs it.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import sys
import tempfile
import types
from contextlib import redirect_stdout
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("BUNDLE_DEPTH_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs BUNDLE_DEPTH_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: BUNDLE_DEPTH_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres; "
          "see the top of this file. (Under ./scripts/test.sh it reports and exits 0.)")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402

TEST_DB = "hh_bundle_depth_test"
APP_ROLE = "hh_bundle_depth_app"
APP_PASSWORD = "hh-bundle-depth-app"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: BUNDLE_DEPTH_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
APP_URL = f"postgresql://{APP_ROLE}:{APP_PASSWORD}@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}"

for _r2_var in ("R2_UPLOADS_BUCKET", "R2_UPLOADS_ACCESS_KEY_ID", "R2_UPLOADS_SECRET_ACCESS_KEY"):
    os.environ.pop(_r2_var, None)

os.environ["DATABASE_URL"] = APP_URL
os.environ.setdefault("JWT_SECRET_KEY", "bundle-depth-pg-test")
os.environ["USAGE_RECORDING"] = "0"
_UPLOAD_TMP = Path(tempfile.mkdtemp(prefix="bundle_depth_uploads_"))
os.environ["UPLOAD_DIR"] = str(_UPLOAD_TMP)
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

A, B, C = 1501, 1502, 1503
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
    out = cur.fetchall() if fetch else None
    c.close()
    return out


def test_migration():
    cols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns WHERE table_name = 'user_locus_depth'")}
    check("m225: user_locus_depth has call_status, gq, filter", {"call_status", "gq", "filter"} <= cols, cols)
    vcols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns WHERE table_name = 'variants'")}
    check("m225: variants has call_confidence, call_origin, allele_balance",
          {"call_confidence", "call_origin", "allele_balance"} <= vcols, vcols)
    bcols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns WHERE table_name = 'genome_bundles'")}
    check("m225: genome_bundles has source_profile", "source_profile" in bcols)
    idx = sql("SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_user_locus_depth_bundle'")
    check("m225: the partial index exists", idx and "call_status IS NOT NULL" in idx[0][0], idx)
    try:
        sql("INSERT INTO user_locus_depth (user_id, chrom, pos, depth, call_status) VALUES (%s, 'chr1', 1, 30, 'maybe')",
            (A,), fetch=False)
        check("m225: an unknown call_status is refused", False)
    except psycopg2.errors.CheckViolation:
        check("m225: an unknown call_status is refused", True)


def _copy_file(lines: list[str]) -> Path:
    d = Path(tempfile.mkdtemp(prefix="bundle_depth_pg_"))
    p = d / "depth.copy"
    p.write_text("".join(l + "\n" for l in lines))
    return p


def test_write():
    from backend.database import get_raw_connection, return_raw_connection
    from backend.services.genome_bundle import write_bundle_depth
    # A's earlier state: a stale bundle row, a samtools row elsewhere, a
    # samtools row at a site the bundle now covers. B has a bundle row.
    sql("INSERT INTO user_locus_depth (user_id, chrom, pos, depth, source, call_status) VALUES "
        "(%s, 'chr1', 9999, 30, 'bundle:gvcf_block', 'hom_ref'), "
        "(%s, 'chr2', 5, 33, 'depth.tsv', NULL), (%s, 'chr1', 500, 18, 'depth.tsv', NULL), "
        "(%s, 'chr1', 500, 40, 'bundle:gvcf_block', 'hom_ref')", (A, A, A, B), fetch=False)
    path = _copy_file([
        f"{A}\tchr1\t500\t31\tbundle:gvcf_block\thom_ref\t60\tPASS",
        f"{A}\tchr1\t1050\t30\tbundle:gvcf_block\tno_call\t12\tLowGQ",
        f"{A}\tchr10\t10\t31\tbundle:gvcf_block\tno_call\t\\N\tlow_depth",
        f"{A}\tchr10\t10\t35\tbundle:callability\thom_ref\t50\tPASS",
        f"{B}\tchr1\t777\t31\tbundle:gvcf_block\thom_ref\t60\tPASS",   # someone else's line: ignored
    ])
    raw = get_raw_connection()
    try:
        n = write_bundle_depth(raw.cursor(), A, path)
        raw.commit()
    finally:
        return_raw_connection(raw)
        shutil.rmtree(path.parent)
    rows = {(r[0], r[1]): r[2:] for r in sql(
        "SELECT chrom, pos, depth, source, call_status, filter FROM user_locus_depth WHERE user_id = %s", (A,))}
    check("write: three sites written", n == 3, n)
    check("write: the stale bundle row is gone", ("chr1", 9999) not in rows, rows)
    check("write: a samtools row at another site is kept", rows.get(("chr2", 5)) == (33, "depth.tsv", None, None), rows)
    check("write: the bundle's verdict replaces a samtools row at the same site",
          rows.get(("chr1", 500)) == (31, "bundle:gvcf_block", "hom_ref", "PASS"), rows)
    check("write: a callability row wins over a block row",
          rows.get(("chr10", 10)) == (35, "bundle:callability", "hom_ref", "PASS"), rows)
    b = sql("SELECT chrom, pos FROM user_locus_depth WHERE user_id = %s ORDER BY pos", (B,))
    check("write: another person's rows are untouched, and a line for them is ignored", b == [("chr1", 500)], b)


def test_read():
    from backend.database import get_db_context
    from backend.services.site_calls import site_calls
    # Deep calls all around the uncovered site: the 5 kb inference would
    # call it reference. With block data it must not.
    for pos in (1700, 1750, 1850, 1900, 1950, 1990):
        sql("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, zygosity, depth) "
            "VALUES (%s, 'chr1', %s, 'A', 'G', '0/1', 'heterozygous', 40)", (A, pos), fetch=False)
    with get_db_context() as conn:
        calls = site_calls(conn, A, [("chr1", 500), ("chr1", 1050), ("chr1", 1800)], source={"kind": "genome_bundle"})
    got = [calls[k]["status"] for k in (("chr1", 500), ("chr1", 1050), ("chr1", 1800))]
    check("read: hom_ref / no_call / not_determined, nothing inferred",
          got == ["hom_ref", "no_call", "not_determined"], calls)


D, E = 1504, 1505
SITE_ROWS = [  # ClinVar P/LP sites: two reference sites and two carried calls
    ("chr1", 500, "A", "G", "rs500"), ("chr1", 1050, "C", "T", "rs1050"),
    ("chr1", 3000, "A", "G", "rs3000"), ("chr1", 3100, "C", "T", "rs3100")]


N_MARKERS = 6


def _marker_parts(root: Path) -> None:
    """GRCh38 build-marker rows (HUD-131 refuses a bundle whose rows don't
    confirm its manifest's build), one hive partition per chromosome, in
    the real schema."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    from backend.services import test_bundle_callability as TB
    from backend.services.prs_scoring import _BUILD_MARKERS
    fields = dict(TB.SCHEMA["variants.parquet"])
    q, g = TB._arrow_type(fields["quality"]), TB._arrow_type(fields["genotype"])
    for i, (rsid, chrom, _p37, p38) in enumerate(_BUILD_MARKERS[:N_MARKERS]):
        part = root / "variants.parquet" / f"chrom={chrom}"
        part.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table({
            "variant_id": [f"{chrom}:{p38}:A:G"], "pos": pa.array([p38], pa.int64()), "ref": ["A"], "alt": ["G"],
            "rsid": pa.array([rsid], pa.string()),
            "quality": pa.array([{"call_confidence": "high", "origin": "observed", "imputation_r2": None,
                                  "imputation_panel": None, "dp": 40, "gq": 99}], q),
            "genotype": pa.array([{"gt": [0, 1], "phased": False, "zygosity": "het", "allele_balance": 0.5}], g),
        }), part / f"marker-{i}.parquet")


def _bundle(root: Path, *, generated_at="2026-09-19T12:00:00+00:00", corrupt_regions=False) -> Path:
    """A bundle in the real 1.1.0 schema (testdata/real_bundle_schema.json),
    synthetic rows: blocks, three calls (DP 35 high, DP 7 low, DP 30
    skewed), a manifest and a source profile that names a sample."""
    from backend.services import test_bundle_callability as TB
    TB._write_bundle(root)
    TB._variants_part(root)
    _marker_parts(root)
    if corrupt_regions:
        (root / "callable_regions.parquet").write_bytes(b"PAR1 this is not parquet")
    (root / "manifest.json").write_text(json.dumps({
        "schema_version": "1.1.0", "genome_build": "GRCh38", "generated_at": generated_at,
        "files": {"variants.parquet": {"rows": 3 + N_MARKERS}}}))
    (root / "source_profile.json").write_text(json.dumps({
        "sample_id": "SAMPLE-XYZ", "variant_caller": "DRAGEN",
        "detected_input": {"is_gvcf": True, "vcf_sample_name": "LAB-ACC-1"}}))
    return root


def _seed_clinvar():
    for chrom, pos, ref, alt, rsid in SITE_ROWS:
        sql("INSERT INTO clinvar_annotations (rsid, chrom, pos, ref, alt, clinical_significance, review_status, "
            "review_stars, gene_symbol, phenotype_list) VALUES (%s, %s, %s, %s, %s, 'Pathogenic', "
            "'reviewed by expert panel', 3, 'BRCA2', 'x') ON CONFLICT DO NOTHING",
            (rsid, chrom, pos, ref, alt), fetch=False)


def test_import_real_schema():
    """QA 8: import_bundle end to end from the real schema."""
    from backend.database import get_db_context
    from backend.services import callable_blocks_store as CBS
    from backend.services import site_calls as SC
    from backend.services.genome_bundle import import_bundle
    tmp = Path(tempfile.mkdtemp(prefix="bundle_import_pg_"))
    try:
        res = import_bundle(_bundle(tmp / "u.genome"), str(D), log=lambda _m: None, verify_hashes=False)
        check("import: variants loaded", res.variants == 3 + N_MARKERS, res)
        check("import: callable_blocks loaded", res.callable_blocks > 0, res)
        if CBS.tabix_available():
            check("import: tabix callable blocks indexed (offloaded from Postgres)",
                  CBS.has_tabix_blocks(D)
                  and sql("SELECT COUNT(*) FROM user_callable_blocks WHERE user_id = %s", (D,))[0][0] == 0)
            with get_db_context() as conn:
                tb = SC.fetch_blocks(conn, D, [("chr1", 500), ("chr1", 1050)])
            check("import: site_calls.fetch_blocks reads tabix blocks seamlessly",
                  tb.get(("chr1", 500), {}).get("call_status") == "hom_ref"
                  and tb.get(("chr1", 1050), {}).get("call_status") == "no_call", tb)
        else:
            check("import: user_callable_blocks populated (fallback)",
                  sql("SELECT COUNT(*) FROM user_callable_blocks WHERE user_id = %s", (D,))[0][0] == res.callable_blocks)
        rows = {(r[0], r[1]): r[2:] for r in sql(
            "SELECT chrom, pos, call_status, filter, source FROM user_locus_depth WHERE user_id = %s", (D,))}
        check("import: PASS block site is hom_ref",
              rows.get(("chr1", 500)) == ("hom_ref", "PASS", "bundle:gvcf_block"), rows)
        check("import: LowGQ block site is no_call", rows.get(("chr1", 1050), (None,))[0] == "no_call", rows)
        q = sql("SELECT pos, call_confidence, call_origin, allele_balance FROM variants WHERE user_id = %s "
                "AND chrom = 'chr1' AND pos < 10000 ORDER BY pos", (D,))
        check("import: call quality stored", q == [(3000, "high", "observed", 0.5), (3100, "low", "observed", 0.5),
                                                   (3200, "high", "observed", 0.1)], q)
        prof = sql("SELECT source_profile FROM genome_bundles WHERE user_id = %s", (D,))[0][0]
        check("import: source profile allowlisted (no sample or lab ids)",
              prof == {"variant_caller": "DRAGEN", "detected_input": {"is_gvcf": True}}, prof)
        # A corrupt block file: the import continues, with a warning, and no block rows.
        res2 = import_bundle(_bundle(tmp / "c.genome", corrupt_regions=True), str(E), log=lambda _m: None,
                             verify_hashes=False)
        check("corrupt blocks: the import continues", res2.variants == 3 + N_MARKERS, res2)
        check("corrupt blocks: a warning says so",
              any("reference blocks not imported" in w for w in res2.warnings), res2.warnings)
        check("corrupt blocks: no block rows",
              sql("SELECT COUNT(*) FROM user_locus_depth WHERE user_id = %s", (E,)) == [(0,)])
        check("corrupt blocks: no callable range rows or tabix files",
              res2.callable_blocks == 0
              and not CBS.has_tabix_blocks(E)
              and sql("SELECT COUNT(*) FROM user_callable_blocks WHERE user_id = %s", (E,)) == [(0,)])
        # Array arriving behind primary WGS preserves WGS tabix blocks (HUD-518)
        if CBS.tabix_available():
            from backend.database import get_raw_connection, return_raw_connection
            from backend.services.genome_store import GenomeSource, load_genome
            raw_arr = get_raw_connection()
            try:
                arr_cols = ("chrom", "pos", "rsid", "ref", "alt", "genotype", "zygosity", "depth", "user_id")
                arr_out = load_genome(
                    raw_arr, D,
                    GenomeSource(kind="array", vendor="23andme", build_in="GRCh38", file_sha256="arr-behind-wgs"),
                    [[f"chr1\t3000\trs3000\tA\tG\t0/1\theterozygous\t\\N\t{D}"]],
                    arr_cols, log=lambda _m: None, drop_indexes=False, atomic=True,
                )
            finally:
                return_raw_connection(raw_arr)
            check("array behind WGS: non-primary and preserves WGS tabix blocks",
                  (not arr_out.primary) and CBS.has_tabix_blocks(D), arr_out)
            # Corrupt/no-regions bundle replacing a bundle WITH tabix blocks clears old tabix blocks
            d_gz, d_tbi = CBS.user_tabix_paths(D)
            CBS.install_prepared_tabix(E, d_gz, d_tbi)
            check("corrupt replacement: E starts with prior tabix blocks", CBS.has_tabix_blocks(E))
            res3 = import_bundle(_bundle(tmp / "c2.genome", corrupt_regions=True), str(E), log=lambda _m: None,
                                 verify_hashes=False)
            check("corrupt replacement: clears prior tabix blocks after commit",
                  res3.callable_blocks == 0 and not CBS.has_tabix_blocks(E), res3)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_vcf_after_bundle_clears_blocks():
    """Geneticist 2: a different genome replacing a bundle leaves no block rows."""
    from backend.database import get_raw_connection, return_raw_connection
    from backend.services import callable_blocks_store as CBS
    from backend.services.genome_store import GenomeSource, load_genome
    sql("INSERT INTO user_locus_depth (user_id, chrom, pos, depth, source, call_status) "
        "VALUES (%s, 'chr9', 9, 40, 'bundle:gvcf_block', 'hom_ref'), (%s, 'chr9', 10, 33, 'depth.tsv', NULL)",
        (E, E), fetch=False)
    sql("INSERT INTO user_callable_blocks (user_id, chrom, start_pos, end_pos, min_depth, gq, call_status, filter, source) "
        "VALUES (%s, 'chr9', 1, 100, 40, 60, 'hom_ref', 'PASS', 'bundle:gvcf_block')", (E,), fetch=False)
    if CBS.tabix_available():
        d_gz, d_tbi = CBS.user_tabix_paths(D)
        if d_gz.is_file() and d_tbi.is_file():
            CBS.install_prepared_tabix(E, d_gz, d_tbi)
            check("vcf after bundle: seeded tabix blocks for E", CBS.has_tabix_blocks(E))
    raw = get_raw_connection()
    try:
        cols = ("chrom", "pos", "rsid", "ref", "alt", "genotype", "zygosity", "depth", "user_id")
        load_genome(raw, E, GenomeSource(kind="wgs_vcf", build_in="GRCh38", file_sha256="vcf-other"),
                    [[f"chr2\t5\t\\N\tA\tG\t0/1\theterozygous\t30\t{E}"]], cols, log=lambda _m: None,
                    drop_indexes=False, atomic=True)
    finally:
        return_raw_connection(raw)
    left = sql("SELECT source FROM user_locus_depth WHERE user_id = %s", (E,))
    check("vcf after bundle: no block rows, and the old reads depth too", left == [], left)
    check("vcf after bundle: user_callable_blocks and tabix cleared",
          sql("SELECT COUNT(*) FROM user_callable_blocks WHERE user_id = %s", (E,)) == [(0,)]
          and not CBS.has_tabix_blocks(E))


def test_failed_load_keeps_the_previous_genome():
    """HUD-133: a load that dies partway rolls back whole. The person keeps
    the genome they had: its rows, its primary source, its depth rows, and
    its tabix callable blocks; no new source row is left; the lock is released."""
    from backend.database import get_raw_connection, return_raw_connection
    from backend.services import callable_blocks_store as CBS
    from backend.services.genome_store import GenomeSource, load_genome
    cols = ("chrom", "pos", "rsid", "ref", "alt", "genotype", "zygosity", "depth", "user_id")
    raw = get_raw_connection()
    try:
        load_genome(raw, E, GenomeSource(kind="wgs_vcf", build_in="GRCh38", file_sha256="keep-old"),
                    [[f"chr3\t{p}\t\\N\tA\tG\t0/1\theterozygous\t30\t{E}" for p in (10, 20, 30)]],
                    cols, log=lambda _m: None)
        sql("INSERT INTO user_locus_depth (user_id, chrom, pos, depth, source) "
            "VALUES (%s, 'chr3', 10, 31, 'depth.tsv')", (E,), fetch=False)
        seeded_tabix = False
        if CBS.tabix_available():
            d_gz, d_tbi = CBS.user_tabix_paths(D)
            if d_gz.is_file() and d_tbi.is_file():
                CBS.install_prepared_tabix(E, d_gz, d_tbi)
                seeded_tabix = True
        before = (sql("SELECT chrom, pos FROM variants WHERE user_id = %s ORDER BY pos", (E,)),
                  sql("SELECT id, is_primary, superseded_at FROM genome_sources WHERE user_id = %s ORDER BY id", (E,)),
                  sql("SELECT pos FROM user_locus_depth WHERE user_id = %s", (E,)))

        def dies():
            yield [f"chr4\t{p}\t\\N\tC\tT\t1/1\thomozygous_alt\t20\t{E}" for p in (1, 2)]
            raise RuntimeError("worker died mid-file")

        for hook in ("batches", "on_loaded"):
            def boom(_cur, _sid, _rows):
                raise RuntimeError("worker died after the copy")
            try:
                load_genome(raw, E, GenomeSource(kind="wgs_vcf", build_in="GRCh38", file_sha256="new"),
                            dies() if hook == "batches" else [[f"chr4\t5\t\\N\tC\tT\t1/1\thomozygous_alt\t20\t{E}"]],
                            cols, log=lambda _m: None, on_loaded=boom if hook == "on_loaded" else None)
                check(f"failed load ({hook}): the error propagates", False)
            except RuntimeError:
                pass
            after = (sql("SELECT chrom, pos FROM variants WHERE user_id = %s ORDER BY pos", (E,)),
                     sql("SELECT id, is_primary, superseded_at FROM genome_sources WHERE user_id = %s ORDER BY id", (E,)),
                     sql("SELECT pos FROM user_locus_depth WHERE user_id = %s", (E,)))
            check(f"failed load ({hook}): variants, sources and depth are untouched", after == before, (before, after))
            if seeded_tabix:
                check(f"failed load ({hook}): tabix callable blocks are untouched", CBS.has_tabix_blocks(E))
    finally:
        CBS.delete_tabix_blocks(E)
        return_raw_connection(raw)
    free = sql("SELECT pg_try_advisory_lock(%s, %s)", (0x47454E4F, E))
    check("failed load: the import lock was released", free == [(True,)], free)
    sql("SELECT pg_advisory_unlock(%s, %s)", (0x47454E4F, E))


def test_backfill():
    """Security 1: extract binds to the bundle; load refuses any other."""
    from pipeline import bundle_backfill as BB
    sql("INSERT INTO genome_sources (user_id, kind, is_primary) VALUES (%s, 'array', TRUE)", (C,), fetch=False)
    tmp = Path(tempfile.mkdtemp(prefix="bundle_depth_pg_dir_"))
    try:
        root = _bundle(tmp / "u.genome")       # the same bundle D was imported from
        sites = [(c, p, 1) for c, p, _r, _a, _s in SITE_ROWS]
        sql("DELETE FROM user_locus_depth WHERE user_id = %s", (D,), fetch=False)
        BB.extract(root, sites, tmp / "out", verify_hashes=False, log=lambda _m: None)
        out = BB.load(D, tmp / "out", with_quality=True, log=lambda _m: None)
        check("backfill: depth rows written", out.get("depth_rows") == 4, out)
        check("backfill: provenance matched", out.get("provenance", {}).get("manifest_sha256"), out)
        prof = sql("SELECT source_profile FROM genome_bundles WHERE user_id = %s", (D,))[0][0]
        check("backfill: source profile allowlisted", "sample_id" not in json.dumps(prof), prof)
        other = _bundle(tmp / "other.genome", generated_at="2026-10-01T00:00:00+00:00")
        BB.extract(other, sites, tmp / "out2", verify_hashes=False, log=lambda _m: None)
        try:
            BB.load(D, tmp / "out2", log=lambda _m: None)
            check("backfill: another bundle's extract is refused", False)
        except BB.ProvenanceMismatch:
            check("backfill: another bundle's extract is refused", True)
        (tmp / "out" / BB.PROVENANCE_FILE).unlink()
        try:
            BB.load(D, tmp / "out", log=lambda _m: None)
            check("backfill: no provenance file is refused", False)
        except BB.ProvenanceMismatch:
            check("backfill: no provenance file is refused", True)
        try:
            BB.load(C, tmp / "out2", log=lambda _m: None)
            check("backfill: refuses an array primary genome", False)
        except (RuntimeError, BB.ProvenanceMismatch) as e:
            check("backfill: refuses an array primary genome", "array" in str(e), e)
        check("backfill: nothing written for the refused person",
              sql("SELECT COUNT(*) FROM user_locus_depth WHERE user_id = %s", (C,)) == [(0,)])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class _U:
    user_id = D
    email = "d@bundle-depth.test"


def test_reportable_gate():
    """QA 2: the ClinVar reportable gate on real Postgres, at each call site.
    D carries P/LP calls at DP 35 (chr1:3000) and DP 7 / low (chr1:3100)."""
    from backend.database import get_db_context
    from backend.routers import stats as ST
    from backend.routers import variants as V
    from backend.services import dna_insights as DI
    # Annotation tables an importer creates, not the bootstrap: empty here.
    for ddl in (
        "CREATE TABLE IF NOT EXISTS pharmgkb_annotations (id SERIAL PRIMARY KEY, rsid TEXT, gene TEXT, drug TEXT, "
        "phenotype_category TEXT, evidence_level TEXT, phenotype TEXT, summary TEXT, clinical_annotation_id TEXT, "
        "evidence_tier TEXT, tier_rule TEXT)",
        "CREATE TABLE IF NOT EXISTS pharmgkb_alleles (id SERIAL PRIMARY KEY, clinical_annotation_id TEXT, "
        "genotype TEXT, annotation_text TEXT, allele_function TEXT)",
        "CREATE TABLE IF NOT EXISTS clingen_variants (id SERIAL PRIMARY KEY, clinvar_variation_id INTEGER, "
        "rsid TEXT, gene_symbol TEXT, disease TEXT, classification TEXT)",
        "CREATE TABLE IF NOT EXISTS gwas_associations (id SERIAL PRIMARY KEY, rsid TEXT, trait TEXT, "
        "mapped_trait TEXT, gene TEXT, mapped_gene TEXT, p_value DOUBLE PRECISION, odds_ratio DOUBLE PRECISION, "
        "or_beta DOUBLE PRECISION, beta DOUBLE PRECISION, beta_unit TEXT, ci_95 TEXT, effect_direction TEXT, "
        "effect_type TEXT, risk_allele TEXT, risk_allele_freq DOUBLE PRECISION, sample_size TEXT, study TEXT, "
        "first_author TEXT, pubmed_id TEXT, date TEXT, evidence_tier TEXT, tier_rule TEXT)",
    ):
        sql(ddl, fetch=False)
    sql("REFRESH MATERIALIZED VIEW user_clinvar_variants", fetch=False)
    ucv = sorted(r[0] for r in sql("SELECT pos FROM user_clinvar_variants WHERE user_id = %s", (D,)))
    check("gate: both calls are in the matview", ucv == [3000, 3100], ucv)
    with get_db_context() as conn:
        counts = ST._core_counts(conn, D)
        notable = V.get_notable_findings(limit=20, user=_U, conn=conn)
        items = DI._gather_signal(conn, D)
    check("gate: stats count only the DP 35 call", counts.get("pathogenic_count") == 1, counts)
    found = notable["data"] if isinstance(notable, dict) else notable
    rs = [f["pos"] for f in found if f.get("source") == "ClinVar"]
    check("gate: the variant browser lists only the DP 35 call", rs == [3000], (rs, notable))
    got = sorted(i.get("variant", "").split(" ")[0] for i in items if str(i.get("source", "")).startswith("ClinVar"))
    check("gate: the insight signal carries only the DP 35 call", got == ["chr1:3000"], got)


def test_qc_fraction():
    """QA 6 / geneticist 7: a deep LowGQ row is not >= 20x, and the
    denominator is every asserted site."""
    from backend.database import get_db_context
    from backend.services.disclosure import exclude_sites_sql
    from backend.services.genome_qc import asserted_depth
    sql("INSERT INTO user_locus_depth (user_id, chrom, pos, depth, source, call_status, filter) VALUES "
        "(%s, 'chr5', 1, 45, 'bundle:gvcf_block', 'no_call', 'LowGQ'), "
        "(%s, 'chr5', 2, 30, 'bundle:gvcf_block', 'hom_ref', 'PASS')", (B, B), fetch=False)
    sql("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, zygosity, depth) VALUES "
        "(%s, 'chr5', 3, 'A', 'G', '0/1', 'heterozygous', 41)", (B,), fetch=False)
    sites = [("chr5", 1), ("chr5", 2), ("chr5", 3), ("chr5", 4)]
    with get_db_context() as conn:
        frac, note = asserted_depth(conn, B, exclude_sites_sql, sites=sites)
    check("qc: 2 of 4 asserted sites at >= 20x (deep LowGQ excluded, the call counted)", frac == 0.5, (frac, note))


def test_stats_plan():
    """QA performance: the stats counts after m225, at a realistic size."""
    sql("""
        INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, zygosity, depth, genotype_quality)
        SELECT %s, 'chr7', g, 'A', 'G', '0/1', 'heterozygous', 30 + (g %% 20), 60
        FROM generate_series(1, 300000) g
    """, (A,), fetch=False)
    sql("""
        INSERT INTO clinvar_annotations (chrom, pos, ref, alt, clinical_significance, review_stars, gene_symbol)
        SELECT 'chr7', g * 10, 'A', 'G', CASE WHEN g % 3 = 0 THEN 'Pathogenic' ELSE 'Benign' END, 2, 'G'
        FROM generate_series(1, 30000) g ON CONFLICT DO NOTHING
    """, fetch=False)
    sql("ANALYZE variants", fetch=False)
    sql("ANALYZE clinvar_annotations", fetch=False)
    sql("REFRESH MATERIALIZED VIEW user_clinvar_variants", fetch=False)
    sql("ANALYZE user_clinvar_variants", fetch=False)
    from backend.database import get_db_context
    from backend.routers import stats as ST
    from backend.services.clinvar_rules import quality_ok_sql

    def explain(q):
        # Through the app's connection wrapper, so the SQL is exactly what runs.
        with get_db_context() as conn:
            return [list(dict(r).values())[0] for r in
                    conn.execute("EXPLAIN (ANALYZE, BUFFERS) " + q, (A,) * q.count("?")).fetchall()]
    gated_sql, base_sql = ST._core_counts_sql(), ST._core_counts_sql().replace(quality_ok_sql(), "TRUE")
    explain(gated_sql), explain(base_sql)             # warm the cache; the second run is measured
    plan, base = explain(gated_sql), explain(base_sql)
    print("  --- stats plan (300k variants, 30k ClinVar; scans, subplans, timing) ---")
    for line in plan:
        if any(k in line for k in ("Scan", "SubPlan", "Execution Time", "Planning Time")):
            print("   ", line.rstrip()[:160])
    if os.environ.get("BUNDLE_DEPTH_PLAN_FULL"):
        print("\n".join(plan))
    tb = next((l for l in base if "Execution Time" in l), "")
    print(f"    baseline without the gate: {tb.strip()}")
    seq = lambda p: sum("Seq Scan on variants" in l for l in p)  # noqa: E731
    check("plan: the quality gate adds no sequential scan of variants",
          seq(plan) == seq(base), (seq(plan), seq(base)))
    check("plan: no JIT compilation", not any(l.startswith("JIT") for l in plan), [l for l in plan if "JIT" in l])
    ms = lambda p: float(next(l for l in p if "Execution Time" in l).split(":")[1].split()[0])  # noqa: E731
    check("plan: the gate costs under 500 ms over the same query without it, warm",
          ms(plan) - ms(base) < 500, (ms(plan), ms(base)))


def test_gather_signal_plan():
    """HUD-353: the insight gather's variants queries at a realistic size.
    User 1's regen logged the SNPedia/ClinGen reads at 22 s after HUD-322."""
    sql("""
        INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, zygosity, depth, genotype_quality, rsid)
        SELECT %s, 'chr8', g, 'A', 'G', '0/1', CASE WHEN g %% 2 = 0 THEN 'heterozygous' ELSE 'homozygous_alt' END,
               30 + (g %% 20), 60, 'rs' || (g + 1000000)
        FROM generate_series(1, 1200000) g
    """, (A,), fetch=False)
    sql("""
        INSERT INTO clinvar_annotations (rsid, chrom, pos, ref, alt, clinical_significance, review_stars, gene_symbol,
                                         variation_id)
        SELECT 'rs' || (g * 3 + 1000000), 'chr8', g * 3, 'A', 'G', 'Pathogenic', 2, 'G', g
        FROM generate_series(1, 400000) g ON CONFLICT DO NOTHING
    """, fetch=False)
    sql("""
        INSERT INTO clingen_variants (clinvar_variation_id, rsid, gene_symbol, disease, classification)
        SELECT g * 50, 'rs' || (g * 150 + 1000000), 'G', 'd', CASE WHEN g % 2 = 0 THEN 'Pathogenic' ELSE 'Benign' END
        FROM generate_series(1, 8000) g
    """, fetch=False)
    sql("CREATE INDEX IF NOT EXISTS idx_clingen_var_clinvar ON clingen_variants(clinvar_variation_id)", fetch=False)
    sql("""
        INSERT INTO snpedia_annotations (rsid, gene, magnitude, repute, summary)
        SELECT 'rs' || (g * 4 + 1000000), 'G', (g % 5), 'Good', 's' FROM generate_series(1, 300000) g
        ON CONFLICT DO NOTHING
    """, fetch=False)
    sql("""
        INSERT INTO user_allele_matches (user_id, source, variant_id, source_id, user_genotype, source_genotype,
                                         strand, magnitude, repute, summary)
        SELECT v.user_id, 'snpedia', v.id, 0, 'AG', 'AG', 'plus', (v.pos %% 5), 'Good', 's'
        FROM variants v WHERE v.user_id = %s AND v.chrom = 'chr8' AND v.pos %% 4 = 0
    """, (A,), fetch=False)
    for t in ("variants", "clinvar_annotations", "clingen_variants", "snpedia_annotations", "user_allele_matches"):
        sql(f"ANALYZE {t}", fetch=False)
    from backend.database import get_db_context
    from backend.services import dna_insights as DI
    import re
    src = open(DI.__file__).read()
    gather = src[src.index("def _gather_signal("):src.index("def _chunk(")]
    qs = re.findall(r'conn\.execute\(f"""(.*?)""", \[user_id\]\)', gather, re.S)
    qs = [q for q in qs if "FROM variants v" in q or "JOIN variants v" in q or "user_clinvar_variants" in q]
    check("gather plan: found the variants queries", len(qs) >= 4, len(qs))
    for q in qs:
        # The f-string holes are module constants and calls: evaluate them as the source does.
        # own_clinvar is imported inside _gather_signal, so it isn't a module global.
        from backend.services.genome_views import own_clinvar
        q = eval('f"""' + q + '"""', {**vars(DI), "own_clinvar": own_clinvar})
        with get_db_context() as conn:
            plan = [list(dict(r).values())[0] for r in
                    conn.execute("EXPLAIN (ANALYZE, BUFFERS) " + q, [A]).fetchall()]
        name = ("SNPedia" if "snpedia_annotations" in q else "ClinGen" if "clingen" in q
                else "PharmGKB" if "pharmgkb" in q else "ClinVar")
        ms = float(next(l for l in plan if "Execution Time" in l).split(":")[1].split()[0])
        print(f"  --- gather plan: {name} {ms:.0f} ms ---")
        for line in plan:
            if any(k in line for k in ("Scan", "Join", "Sort", "Execution Time")):
                print("   ", line.rstrip()[:170])
        check(f"gather plan: {name} under 5 s", ms < 5000, ms)
        if name == "ClinGen":
            check("gather plan: ClinGen reads the expert side once, not once per variant row",
                  any("CTE expert" in l for l in plan), plan[:12])


def test_clingen_gather_rows():
    """HUD-353: the rewritten ClinGen read returns exactly the rows it did:
    carried alleles only, P/LP/VUS only, the chip frequency gate, order, LIMIT."""
    cases = [  # (pos, zygosity, assay, af, classification, gene, variation_id)
        (11, "heterozygous", "wgs", None, "Likely pathogenic", "GB", 9000011),
        (12, "heterozygous", "wgs", None, "Pathogenic", "GA", 9000012),
        (13, "homozygous_ref", "wgs", None, "Pathogenic", "GC", 9000013),    # not carried
        (14, "heterozygous", "wgs", None, "Benign", "GD", 9000014),          # not a finding
        (15, "heterozygous", "wgs", None, "Likely benign", "GE", 9000015),
        (16, "heterozygous", "wgs", None, "Uncertain significance", "GF", 9000016),
        (17, "heterozygous", "array", 0.0001, "Pathogenic", "GG", 9000017),  # chip, rare: gated out
        (18, "heterozygous", "array", 0.01, "Pathogenic", "GH", 9000018),    # chip, common enough
        (19, "heterozygous", "array", None, "Pathogenic", "GI", 9000019),    # chip, no frequency
    ]
    for pos, zyg, assay, af, cls, gene, vid in cases:
        sql("INSERT INTO variants (user_id, chrom, pos, ref, alt, genotype, zygosity, depth, genotype_quality, rsid, assay) "
            "VALUES (%s, 'chr9', %s, 'C', 'T', '0/1', %s, 40, 60, %s, %s)", (B, pos, zyg, f"rs{vid}", assay), fetch=False)
        sql("INSERT INTO clinvar_annotations (rsid, chrom, pos, ref, alt, variation_id, af_exac) "
            "VALUES (%s, 'chr9', %s, 'C', 'T', %s, %s)", (f"rs{vid}", pos, vid, af), fetch=False)
        sql("INSERT INTO clingen_variants (clinvar_variation_id, rsid, gene_symbol, disease, classification) "
            "VALUES (%s, %s, %s, 'd', %s)", (vid, f"rs{vid}", gene, cls), fetch=False)
    from backend.database import get_db_context
    from backend.services import dna_insights as DI
    with get_db_context() as conn:
        items = DI._gather_signal(conn, B)
    got = [(i["rsid"], i["classification"], i["gene"]) for i in items if i.get("source") == "ClinGen"]
    want = [("rs9000012", "Pathogenic", "GA"), ("rs9000011", "Likely pathogenic", "GB"),
            ("rs9000016", "Uncertain significance", "GF"), ("rs9000018", "Pathogenic", "GH")]
    # _gather_signal sorts by gene afterwards, so this pins the set and its final order.
    check("clingen rows: carried, P/LP/VUS, chip gate (rare or unknown-frequency chip calls out)", got == want, got)


def test_callable_blocks_and_rsid_lookup():
    """HUD-507: m253 user_callable_blocks table, coalesced range writes,
    site_calls range lookup (PASS / LowGQ / no_call / outside / variant beating
    no_call depth), APOE range_sql gating, and uncarried rsid lookup."""
    from backend.database import get_db_context
    from backend.services import disclosure as DISC
    from backend.services import genome_bundle as G
    from backend.services import site_calls as SC
    from backend.services.test_bundle_callability import _block, _write_bundle

    cb_cols = {r[0] for r in sql("SELECT column_name FROM information_schema.columns WHERE table_name = 'user_callable_blocks'")}
    check("m253: user_callable_blocks exists with expected columns",
          {"user_id", "chrom", "start_pos", "end_pos", "min_depth", "gq", "call_status", "filter", "source"} <= cb_cols,
          cb_cols)
    check("m253: user_callable_blocks registered in disclosure.SQL_GATED",
          "user_callable_blocks" in DISC.SQL_GATED)

    tmp = Path(tempfile.mkdtemp(prefix="hud507_blocks_"))
    try:
        blocks = [
            _block("chr22", 43928000, 43928500, "hom_ref_block", "0/0", 42, 60, 38, "PASS"),
            _block("chr22", 43928501, 43929000, "hom_ref_block", "0/0", 40, 55, 36, "PASS"),
            _block("chr19", 19268700, 19268800, "hom_ref_block", "0/0", 30, 10, 28, "LowGQ"),
            _block("chr19", 19270000, 19270500, "no_call_block", "./.", 0, 0, 0, "PASS"),
        ]
        root = _write_bundle(tmp / "b.genome", blocks)
        out_tsv = tmp / "blocks.tsv"
        # Use a dedicated WGS/bundle user (C is an array user from test_backfill)
        F = 1506
        sql("INSERT INTO users (id, email) VALUES (%s, %s)", (F, f"p{F}@bundle-depth.test"), fetch=False)
        sql("INSERT INTO genome_sources (user_id, kind, is_primary) VALUES (%s, 'genome_bundle', TRUE)", (F,), fetch=False)
        counts = G.prepare_bundle_blocks(root, F, out_tsv, log=lambda _m: None)
        check("hud507: coalesced block counts (1 hom_ref, 2 no_call)",
              counts == {"hom_ref": 1, "no_call": 2}, counts)
        # Append a line targeting another tenant (B) — write_bundle_blocks must ignore it!
        with open(out_tsv, "a") as f:
            f.write(f"{B}\tchr22\t1\t100\t40\t60\thom_ref\tPASS\tbundle:gvcf_block\n")
        c_raw = psycopg2.connect(APP_URL)
        try:
            cur = c_raw.cursor()
            n_written = G.write_bundle_blocks(cur, F, out_tsv)
            c_raw.commit()
        finally:
            c_raw.close()
        check("hud507: write_bundle_blocks wrote 3 coalesced ranges", n_written == 3, n_written)
        check("hud507: write_bundle_blocks ignores other-tenant lines",
              sql("SELECT COUNT(*) FROM user_callable_blocks WHERE user_id = %s AND chrom = 'chr22' AND start_pos = 1", (B,)) == [(0,)])

        # Insert het variant at rs738407 + contradictory no_call depth -> write_bundle_depth drops no_call
        sql("INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, zygosity, depth, genotype_quality) "
            "VALUES (%s, 'chr22', 43928075, 'rs738407', 'T', 'C', '0/1', 'heterozygous', 41, 60)", (F,), fetch=False)
        d_tsv = tmp / "depth.tsv"
        d_tsv.write_text(f"{F}\tchr22\t43928075\t0\tbundle:gvcf_block\tno_call\t0\tno_call\n")
        c_raw = psycopg2.connect(APP_URL)
        try:
            cur = c_raw.cursor()
            G.write_bundle_depth(cur, F, d_tsv)
            c_raw.commit()
        finally:
            c_raw.close()
        stale = sql("SELECT COUNT(*) FROM user_locus_depth WHERE user_id = %s AND chrom = 'chr22' AND pos = 43928075", (F,))
        check("hud507: write_bundle_depth omits no_call row where a variant is called", stale == [(0,)], stale)

        with get_db_context() as conn:
            res = SC.site_calls(conn, F, [
                ("chr22", 43928847),
                ("chr22", 43928075),
                ("chr19", 19268740),
                ("chr19", 19270200),
                ("chr22", 43935000),
            ])
            check("hud507 pg: PNPLA3 rs738409 inside PASS range -> hom_ref depth 36",
                  res[("chr22", 43928847)]["status"] == "hom_ref" and res[("chr22", 43928847)]["depth"] == 36,
                  res[("chr22", 43928847)])
            check("hud507 pg: rs738407 -> variant (het)",
                  res[("chr22", 43928075)]["status"] == "variant", res[("chr22", 43928075)])
            check("hud507 pg: TM6SF2 inside LowGQ range -> no_call",
                  res[("chr19", 19268740)]["status"] == "no_call", res[("chr19", 19268740)])
            check("hud507 pg: inside no_call range -> no_call",
                  res[("chr19", 19270200)]["status"] == "no_call", res[("chr19", 19270200)])
            check("hud507 pg: outside range -> not_determined",
                  res[("chr22", 43935000)]["status"] == "not_determined", res[("chr22", 43935000)])
            tm = SC.resolve_rsid_position(conn, "rs58542926")
            check("hud507 pg: resolves uncarried TM6SF2 rs58542926 to chr19:19268740",
                  tm and tm["chrom"] == "chr19" and tm["pos"] == 19268740, tm)
            sql("INSERT INTO clinvar_annotations (rsid, chrom, pos, ref, alt, clinical_significance, review_status, "
                "review_stars, gene_symbol, phenotype_list) VALUES ('rs738409', 'chr22', 43928847, 'C', 'G', 'risk factor', "
                "'criteria provided', 1, 'PNPLA3', 'MASLD') ON CONFLICT DO NOTHING", fetch=False)
            sql("INSERT INTO rsid_merges (old_rsid, current_rsid, release) VALUES ('rs77700001', 'rs738409', 'b156') "
                "ON CONFLICT DO NOTHING", fetch=False)
            mg = SC.resolve_rsid_position(conn, "rs77700001")
            check("hud507 pg: rsid_merges(current_rsid) resolves merged rsID",
                  mg and mg["chrom"] == "chr22" and mg["pos"] == 43928847 and mg["resolved_rsid"] == "rs738409", mg)
            check("hud507 pg: unknown rsid resolves to None",
                  SC.resolve_rsid_position(conn, "rs999999999999") is None)

            # Batched Postgres UNNEST/JOIN LATERAL fetch_blocks across >2,000 loci (2 chunks)
            check("batched PG fetch_blocks detects HHConnection as Postgres",
                  SC._is_postgres_conn(conn) is True)
            many_loci = [("chr22", 43928500 + i) for i in range(2_100)] + [
                ("chr22", 43928000),  # start_pos boundary
                ("chr22", 43929000),  # end_pos boundary (coalesced block is 43928000..43929000)
                ("chr22", 43929001),  # just outside end_pos
                ("chr19", 19268740),  # LowGQ no_call block
            ]
            batched = SC.fetch_blocks(conn, F, many_loci)
            check("batched PG fetch_blocks exact hit count across 2 chunks (501 + start boundary + chr19 no_call = 503)",
                  len(batched) == 503
                  and batched[("chr22", 43928000)]["call_status"] == "hom_ref"
                  and batched[("chr22", 43929000)]["call_status"] == "hom_ref"
                  and ("chr22", 43929001) not in batched
                  and batched[("chr19", 19268740)]["call_status"] == "no_call",
                  len(batched))
            # Cross-tenant isolation on batched PG fetch_blocks (user B sees none of user F's blocks)
            other_batched = SC.fetch_blocks(conn, B, [("chr22", 43928000), ("chr22", 43928847), ("chr19", 19268740)])
            check("batched PG fetch_blocks enforces tenant isolation", other_batched == {}, other_batched)

        # Verify HUD-426 load metrics, phased genotype persistence, and phased-vs-unphased
        # QC concordance on a real HHConnection (non-superuser hh_app role) Postgres load
        from backend.database import get_raw_connection, return_raw_connection
        from backend.services import genome_qc as QC
        from backend.services import genome_store as GS
        sql("INSERT INTO genome_concordance_sample (user_id, chrom, pos, ref, alt, genotype, source_platform) "
            "VALUES (%s, 'chr22', 43928075, 'C', 'T', '0/1', 'wgs'), "
            "       (%s, 'chr22', 43928080, 'G', 'A', '0/1', 'wgs'), "
            "       (%s, 'chr22', 43928085, 'A', 'G', '1/1', 'wgs') "
            "ON CONFLICT DO NOTHING", (F, F, F), fetch=False)
        metrics_logs: list[str] = []
        raw_m = get_raw_connection()
        try:
            GS.load_genome(
                raw_m, F,
                GS.GenomeSource(kind="genome_bundle", build_in="GRCh38"),
                [[
                    f"chr22\t43928075\trs738407\tC\tT\t0|1\theterozygous\t38\t99\t{F}\thigh\tobserved\t0.5",
                    f"chr22\t43928080\trs738408\tG\tA\t1|0\theterozygous\t35\t99\t{F}\thigh\tobserved\t0.5",
                    f"chr22\t43928085\trs738410\tA\tG\t1|1\thomozygous_alt\t40\t99\t{F}\thigh\tobserved\t1.0",
                ]],
                G.COPY_COLUMNS,
                log=metrics_logs.append,
                clear_bundles=False,
            )
        finally:
            return_raw_connection(raw_m)
        metric_line = next((m for m in metrics_logs if "HUD-426 load metrics:" in m), None)
        check("HUD-426 load metrics logged on Postgres WGS load (duration, wal, variants, blocks, db, dead_tup)",
              metric_line is not None
              and all(k in metric_line for k in ("duration=", "wal=+", "variants=", "blocks=", "db=", "dead_tup=")),
              metrics_logs)
        stored_gt = sql("SELECT genotype FROM variants WHERE user_id = %s AND chrom = 'chr22' ORDER BY pos", (F,))
        check("phased genotypes 0|1, 1|0, 1|1 persisted intact in Postgres variants",
              stored_gt == [("0|1",), ("1|0",), ("1|1",)], stored_gt)
        with get_db_context() as conn:
            rate, n_shared, _basis = QC._concordance(conn, F)
            check("QC concordance normalizes phased (0|1, 1|0, 1|1) vs unphased (0/1, 0/1, 1/1) to 1.0",
                  rate == 1.0 and n_shared == 3, (rate, n_shared))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run():
    _reset()
    try:
        _bootstrap()
        for uid in (A, B, C, D, E):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, f"p{uid}@bundle-depth.test"), fetch=False)
        test_migration()
        test_write()
        test_read()
        _seed_clinvar()
        test_import_real_schema()
        test_vcf_after_bundle_clears_blocks()
        test_failed_load_keeps_the_previous_genome()
        test_backfill()
        test_reportable_gate()
        test_qc_fraction()
        test_stats_plan()
        test_gather_signal_plan()
        test_clingen_gather_rows()
        test_callable_blocks_and_rsid_lookup()
    finally:
        _drop()
        shutil.rmtree(_UPLOAD_TMP, ignore_errors=True)
    if failures:
        print(f"\n{len(failures)} FAILED: {failures}")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    _run()
