#!/usr/bin/env python3
"""The VCF loader's per-record conversion and its order of operations,
without a database.

Drives `_process_vcf_background` over a small VCF written here — a diploid
het, a hom alt, a haploid chrY call, a no-call, a multi-allelic 1/2, a
LowQual row, a phased call — through a fake psycopg2 connection that records
every statement and every COPY buffer. What it guards:

  * the exact COPY line for each genotype shape (a haploid call is "1",
    not "1/False"; a no-call is "./."), shared with the bundle loader
  * non-PASS rows are skipped, FILTER and GQ are stored, rsIDs are the first
    rs token lowercased, multi-allelic records split the way bcftools would
  * a file the loader must refuse (two samples, unknown chromosome names)
    fails the job before any DELETE, and the upload stays for a retry

    .venv/bin/python backend/routers/test_vcf_loader.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="vcf_loader_test_"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")
os.environ["UPLOAD_DIR"] = str(TMP)

import backend.database as DB  # noqa: E402
import pipeline.clinvar_vcf as CV  # noqa: E402
from backend.routers import upload as U  # noqa: E402
from backend.services import genome_bundle as G  # noqa: E402

# ------------------------------------------------------------- harness --

LOG: list[tuple] = []          # every statement and COPY, in order
AFTER: list[tuple] = []        # calls to after_variants_loaded


class FakeCursor:
    def __init__(self):
        self._last = ""

    def execute(self, sql, params=None):
        self._last = sql
        LOG.append(("sql", " ".join(sql.split()), tuple(params) if params else ()))

    def fetchone(self):
        if "pg_try_advisory_lock" in self._last:
            return (True,)
        return None

    def copy_from(self, buf, table, columns=None, null=None):
        LOG.append(("copy", table, tuple(columns), buf.getvalue().rstrip("\n").split("\n")))


class FakeConn:
    made = 0

    def __init__(self):
        FakeConn.made += 1
        self.n = FakeConn.made

    def cursor(self):
        return FakeCursor()

    def commit(self):
        LOG.append(("commit", self.n))

    def rollback(self):
        pass


DB.get_raw_connection = lambda: FakeConn()
DB.return_raw_connection = lambda conn: None
CV.CACHE_DIR = TMP / "no-cache-here"        # no reference: the Python split path
G.after_variants_loaded = lambda user_id, job_id, log=print, **kw: (AFTER.append((user_id, job_id)), False)[1]

HEADER = """##fileformat=VCFv4.2
##contig=<ID={c1}{c1len}>
##contig=<ID={cY}>
##contig=<ID={cM}>
##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">
##FORMAT=<ID=DP,Number=1,Type=Integer,Description="Depth">
##FORMAT=<ID=GQ,Number=1,Type=Integer,Description="Genotype quality">
##FILTER=<ID=LowQual,Description="Low quality">
"""


def write_vcf(name: str, rows: list[str], samples=("S1",), chroms=("chr1", "chrY", "chrM")) -> str:
    c1, cY, cM = chroms
    # chr1's GRCh38 length: the positive GRCh38 evidence a load needs (HUD-127).
    c1len = ",length=248956422" if c1 in ("chr1", "1") else ""
    lines = [HEADER.format(c1=c1, c1len=c1len, cY=cY, cM=cM).rstrip("\n"),
             "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t" + "\t".join(samples)]
    lines += rows
    path = TMP / name
    path.write_text("\n".join(lines) + "\n")
    return str(path)


ROWS = [
    "chr1\t100\trs1\tA\tG\t50\tPASS\t.\tGT:DP:GQ\t0/1:30:99",
    "chr1\t200\t.\tC\tT\t60\t.\t.\tGT:DP:GQ\t1/1:12:.",
    "chrY\t70\trs5;rs9\tA\tC\t20\tPASS\t.\tGT:DP:GQ\t1:8:20",
    "chr1\t300\trs3\tG\tA\t10\tLowQual\t.\tGT:DP:GQ\t0/1:5:3",
    "chr1\t400\tRS4\tT\tC,A\t40\tPASS\t.\tGT:DP:GQ\t1/2:22:44",
    "chr1\t500\trs6\tG\tC\t.\tPASS\t.\tGT\t./.",
    "chr1\t600\trs7\tA\tT\t30\tPASS\t.\tGT:DP:GQ\t0|1:.:10",
    "chr1\t700\trs8\tAT\tA,ATT\t35\tPASS\t.\tGT:DP:GQ\t0/2:19:31",
    "chrM\t750\tCOSM1\tG\tA\t99\tPASS\t.\tGT:DP:GQ\t1:900:99",
]

EXPECTED = [
    "chr1\t100\trs1\tA\tG\t50.0\tPASS\t0/1\theterozygous\t30\t99\t7",
    "chr1\t200\t\\N\tC\tT\t60.0\t.\t1/1\thomozygous_alt\t12\t\\N\t7",
    "chrY\t70\trs5\tA\tC\t20.0\tPASS\t1\themizygous\t8\t20\t7",
    # rs3 is LowQual: skipped
    "chr1\t400\trs4\tT\tC\t40.0\tPASS\t1/0\theterozygous\t22\t44\t7",
    "chr1\t400\trs4\tT\tA\t40.0\tPASS\t0/1\theterozygous\t22\t44\t7",
    "chr1\t500\trs6\tG\tC\t\\N\tPASS\t./.\tmissing\t\\N\t\\N\t7",
    "chr1\t600\trs7\tA\tT\t30.0\tPASS\t0|1\theterozygous\t\\N\t10\t7",
    "chr1\t700\trs8\tAT\tA\t35.0\tPASS\t0/0\thomozygous_ref\t19\t31\t7",
    "chr1\t700\trs8\tA\tAT\t35.0\tPASS\t0/1\theterozygous\t19\t31\t7",
    "chrM\t750\t\\N\tG\tA\t99.0\tPASS\t1\themizygous\t900\t99\t7",
]
# The canonical loader appends the genome_sources id (the fake returns no
# row, so it is NULL here).
EXPECTED = [line + "\t\\N" for line in EXPECTED]


def worker_conn() -> int:
    """The worker's own connection: the one that commits the job's start."""
    return next(e[1] for e in LOG if e[0] == "commit")


def run_worker(path: str, job_id="job-0000-test"):
    LOG.clear()
    FakeConn.made = 0
    AFTER.clear()
    U._process_vcf_background(job_id, path, 7)


def sql_index(fragment: str) -> int:
    for i, entry in enumerate(LOG):
        if entry[0] == "sql" and fragment in entry[1]:
            return i
    return -1


def copy_lines() -> list[str]:
    out = []
    for entry in LOG:
        if entry[0] == "copy":
            out.extend(entry[3])
    return out


def job_updates() -> list[tuple]:
    return [(e[1], e[2]) for e in LOG if e[0] == "sql" and "UPDATE upload_jobs" in e[1]]


def final_code() -> str:
    """error_code of the last failure write (HUD-78)."""
    for sql, params in reversed(job_updates()):
        if "error_code = %s" in sql:
            return params[2]
    raise AssertionError("no coded failure write")


def final_status() -> tuple[str, str]:
    for sql, params in reversed(job_updates()):
        if "status = %s" in sql:
            return params[0], params[1] if len(params) > 1 else ""
    raise AssertionError("no status write")


# --------------------------------------------------------------- tests --

def test_copy_lines_for_every_genotype_shape():
    path = write_vcf("shapes.vcf", ROWS)
    run_worker(path)
    assert copy_lines() == EXPECTED, "\n".join(copy_lines())
    copies = [e for e in LOG if e[0] == "copy"]
    assert copies[0][2] == U.VCF_COPY_COLUMNS + ("source_id",)
    status, msg = final_status()
    assert status == "completed", (status, msg)
    assert "10 variants" in msg
    assert AFTER == [("7", "job-0000-test")]
    assert not Path(path).exists(), "the upload is removed after a successful load"


def test_deletes_happen_after_preflight_and_under_the_lock():
    path = write_vcf("order.vcf", ROWS)
    run_worker(path)
    lock = sql_index("pg_try_advisory_lock")
    delete_variants = sql_index("DELETE FROM variants")
    delete_bundles = sql_index("DELETE FROM genome_bundles")
    first_copy = next(i for i, e in enumerate(LOG) if e[0] == "copy")
    unlock = sql_index("pg_advisory_unlock")
    assert 0 <= lock < delete_variants < first_copy < unlock
    assert delete_bundles > lock, "a VCF import invalidates the previous bundle's provenance"
    # HUD-133: one transaction, so no shared index is dropped and no commit
    # lands between the delete and the end of the copy.
    assert sql_index("DROP INDEX") == -1 and sql_index("CREATE INDEX") == -1
    last_copy = max(i for i, e in enumerate(LOG) if e[0] == "copy")
    worker = worker_conn()
    assert not [i for i, e in enumerate(LOG) if e[0] == "commit" and e[1] == worker and delete_variants < i < last_copy], \
        "no commit between the delete of the old genome and the last batch"
    assert any(e[0] == "commit" and e[1] == worker for e in LOG[last_copy:]), "the load commits once, at the end"
    started = [p for s, p in job_updates() if "started_at = COALESCE(started_at" in s]
    assert len(started) == 1, "started_at is stamped once"


def test_progress_reports_do_not_commit_the_load():
    """HUD-133 (security review): a progress report used to commit the
    worker's connection, and with it the half-loaded genome. It reports on
    its own connection now."""
    rows = [f"chr1\t{100 + i}\t.\tA\tG\t50\tPASS\t.\tGT:DP:GQ\t0/1:30:99" for i in range(100_500)]
    run_worker(write_vcf("progress.vcf", rows))
    delete_variants = sql_index("DELETE FROM variants")
    last_copy = max(i for i, e in enumerate(LOG) if e[0] == "copy")
    worker = worker_conn()
    progress = [i for i, e in enumerate(LOG) if e[0] == "sql" and "progress_current" in e[1]
                and delete_variants < i < last_copy]
    assert progress, "a progress report ran during the load"
    assert not [i for i, e in enumerate(LOG) if e[0] == "commit" and e[1] == worker and delete_variants < i < last_copy]
    assert any(e[0] == "commit" and e[1] != worker for e in LOG), "the report committed on a connection of its own"


def test_two_samples_are_refused_before_the_delete():
    rows = [r + "\t0/0:1:1" if "GT:DP:GQ" in r else r + "\t0/0" for r in ROWS]
    path = write_vcf("two.vcf", rows, samples=("S1", "S2"))
    run_worker(path)
    assert sql_index("DELETE FROM") == -1, "nothing may be deleted for a file that is refused"
    assert sql_index("DROP INDEX") == -1
    assert copy_lines() == []
    status, msg = final_status()
    # HUD-78: a code and a fixed sentence; the reason is in the log only.
    assert status == "failed" and msg == "This VCF has more than one sample. Export a single-sample VCF.", msg
    assert final_code() == "multi_sample"
    assert Path(path).exists(), "the upload stays so the job can be retried"
    assert AFTER == []


def test_unknown_chromosome_names_are_refused_before_the_delete():
    rows = [r.replace("chr1\t", "NC_000001.11\t").replace("chrY\t", "NC_000024.10\t")
            .replace("chrM\t", "NC_012920.1\t") for r in ROWS]
    path = write_vcf("refseq.vcf", rows, chroms=("NC_000001.11", "NC_000024.10", "NC_012920.1"))
    run_worker(path)
    assert sql_index("DELETE FROM") == -1
    status, msg = final_status()
    assert status == "failed" and "NC_000001" not in msg, "file content is never echoed"
    assert msg == ("This VCF's chromosome names aren't recognized. Export it with chr1 to chrM "
                   "or 1 to MT names."), msg
    assert final_code() == "chrom_names"


def test_ensembl_chromosome_names_are_mapped_to_ucsc():
    rows = [r.replace("chr1\t", "1\t").replace("chrY\t", "Y\t").replace("chrM\t", "MT\t") for r in ROWS]
    path = write_vcf("ensembl.vcf", rows, chroms=("1", "Y", "MT"))
    run_worker(path)
    assert final_status()[0] == "completed"
    assert copy_lines() == EXPECTED, "\n".join(copy_lines())


def test_import_in_progress_fails_the_job_without_deleting():
    class BusyCursor(FakeCursor):
        def fetchone(self):
            if "pg_try_advisory_lock" in self._last:
                return (False,)
            return None

    class BusyConn(FakeConn):
        def cursor(self):
            return BusyCursor()

    from backend.services import genome_store as GS
    DB.get_raw_connection = lambda: BusyConn()
    saved_wait, GS.IMPORT_LOCK_WAIT_S = GS.IMPORT_LOCK_WAIT_S, 0
    try:
        path = write_vcf("busy.vcf", ROWS)
        run_worker(path)
    finally:
        DB.get_raw_connection = lambda: FakeConn()
        GS.IMPORT_LOCK_WAIT_S = saved_wait
    assert sql_index("DELETE FROM") == -1
    status, msg = final_status()
    assert status == "failed" and msg == GS.IMPORT_BUSY, msg
    assert final_code() == "busy"
    assert Path(path).exists()


def test_a_failed_load_says_the_previous_genome_is_unchanged():
    """HUD-400: a load that fails partway rolls back, and the job's line
    says the genome the person had is unchanged (fail_job, code "error")."""
    import contextlib

    class FailingCursor(FakeCursor):
        def copy_from(self, buf, table, columns=None, null=None):
            raise RuntimeError("disk full")

    class FailingConn(FakeConn):
        def cursor(self):
            return FailingCursor()

    class Sources:
        def execute(self, sql, params=()):
            class R:
                def fetchone(self_inner):
                    return {"job_id": "job-old"} if "FROM genome_sources" in sql else None
            return R()

    DB.get_raw_connection = lambda: FailingConn()
    saved = U.get_db_context
    U.get_db_context = contextlib.contextmanager(lambda: (yield Sources()))
    try:
        run_worker(write_vcf("fails.vcf", ROWS))
    finally:
        DB.get_raw_connection = lambda: FakeConn()
        U.get_db_context = saved
    status, msg = final_status()
    assert status == "failed" and final_code() == "error", (status, final_code())
    assert msg == f"{U.GENOME_ERRORS['error'][1]} {U.GENOME_KEPT}", msg


def test_rsid_and_allele_helpers():
    assert U._vcf_rsid("rs5;rs9") == "rs5"
    assert U._vcf_rsid("RS4") == "rs4"
    assert U._vcf_rsid("COSM12;rs77") == "rs77"
    assert U._vcf_rsid("COSM12") is None
    assert U._vcf_rsid(".") is None and U._vcf_rsid(None) is None
    assert U._trim_alleles(700, "AT", "ATT") == (700, "A", "AT")
    assert U._trim_alleles(700, "GAT", "GA") == (701, "AT", "A")
    assert U._trim_alleles(700, "A", "G") == (700, "A", "G")
    assert U._trim_alleles(700, "AC", "*") == (700, "AC", "*")
    assert U._vcf_chrom_style(["chr1", "HLA-A*01:01"]) == "ucsc"
    assert U._vcf_chrom_style(["1", "2", "MT"]) == "ensembl"
    assert U._vcf_chrom_style(["NC_000001.11"]) == "unknown"


def test_legacy_parser_agrees_on_haploid_and_missing():
    from pipeline import vcf_parser as P
    assert P.genotype_fields is G.genotype_fields, "one genotype_fields (spec §2.3)"
    assert not hasattr(P, "parse_vcf_to_database"), "the owner-less SQLite loader is retired"
    assert P.genotype_fields([1]) == ("1", "hemizygous")
    assert P.genotype_fields([0, 1]) == ("0/1", "heterozygous")
    assert P.genotype_fields([-1, -1]) == ("./.", "missing")
    assert P.determine_zygosity("1") == "hemizygous"
    assert P.determine_zygosity("./.") == "missing"
    assert P.determine_zygosity("-1/1") == "missing"
    assert P.determine_zygosity("0|0") == "homozygous_ref"
    assert P.determine_zygosity("x/y") == "unknown"
    from cyvcf2 import VCF
    path = write_vcf("legacy.vcf", ROWS)
    got = {(r["chrom"], r["pos"]): (r["genotype"], r["zygosity"], r["filter"], r["genotype_quality"])
           for r in (P.parse_vcf_record(v) for v in VCF(path))}
    assert got[("chrY", 70)] == ("1", "hemizygous", "PASS", 20)
    assert got[("chr1", 500)] == ("./.", "missing", "PASS", None)
    assert got[("chr1", 600)] == ("0|1", "heterozygous", "PASS", 10)
    assert got[("chr1", 300)][2] == "LowQual"

    # Phased multi-allelic split (1|2 -> 1|0 and 0|1) and phased missing (1|.)
    phased_path = write_vcf("phased_multi.vcf", [
        "chr1\t410\trs41\tT\tC,A\t40\tPASS\t.\tGT:DP:GQ\t1|2:22:44",
        "chr1\t420\trs42\tA\tG\t30\tPASS\t.\tGT:DP:GQ\t1|0:20:30",
        "chr1\t430\trs43\tG\tC\t20\tPASS\t.\tGT:DP:GQ\t1|.:15:20",
    ])
    lines_phased = []
    for v in VCF(phased_path):
        lines_phased.extend(U._vcf_record_lines(
            v, "7", split_multiallelic=True, has_dp=True, has_gq=True,
            genotype_fields=G.genotype_fields, chrom_rename={},
        ))
    gts_phased = [ln.split("\t")[7] for ln in lines_phased]
    assert gts_phased == ["1|0", "0|1", "1|0", "1/."], gts_phased


# ------------------------------------------- the build, before any row --
# HUD-127. A GRCh37 file loaded and then failed QC's build check, and its
# rows stayed; in GRCh37 the APOE region sits near chr19:45.41 Mb, outside
# every GRCh38 position gate, so a person hiding APOE could read it there.

def _markers(build: str, n: int, with_ids: bool) -> list[str]:
    """VCF rows at the first n build markers' positions in `build`, het."""
    from backend.services.prs_scoring import _BUILD_MARKERS
    out = []
    for rsid, chrom, p37, p38 in _BUILD_MARKERS[:n]:
        pos = p37 if build == "GRCh37" else p38
        out.append(f"{chrom}\t{pos}\t{rsid if with_ids else '.'}\tA\tG\t50\tPASS\t.\tGT:DP:GQ\t0/1:30:99")
    return out


# GRCh37 coordinates of the two APOE-defining sites and a neighbor, written
# with no ID or an unlisted one: the rows no rsID gate catches.
APOE_37_ROWS = [
    "chr19\t45411941\t.\tT\tC\t50\tPASS\t.\tGT:DP:GQ\t0/1:30:99",
    "chr19\t45412079\t.\tC\tT\t50\tPASS\t.\tGT:DP:GQ\t0/1:30:99",
    "chr19\t45410000\trs999999999\tG\tA\t50\tPASS\t.\tGT:DP:GQ\t1/1:30:99",
]


def write_built_vcf(name: str, rows: list[str], contigs: list[str], extra_header: str = "",
                    gz: bool = False) -> str:
    lines = ["##fileformat=VCFv4.2"] + contigs + ([extra_header] if extra_header else []) + [
        '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">',
        '##FORMAT=<ID=DP,Number=1,Type=Integer,Description="Depth">',
        '##FORMAT=<ID=GQ,Number=1,Type=Integer,Description="Genotype quality">',
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS1"]
    order = {f"chr{i}": i for i in range(1, 23)}
    rows = sorted(rows, key=lambda r: (order.get(r.split("\t")[0], 99), int(r.split("\t")[1])))
    text = "\n".join(lines + rows) + "\n"
    path = TMP / name
    if gz:
        import gzip
        with gzip.open(path, "wt") as f:
            f.write(text)
    else:
        path.write_text(text)
    return str(path)


def _contigs(rows: list[str], lengths: dict | None = None) -> list[str]:
    seen = []
    for r in rows:
        c = r.split("\t")[0]
        if c not in seen:
            seen.append(c)
    lengths = lengths or {}
    return [f"##contig=<ID={c},length={lengths[c]}>" if c in lengths else f"##contig=<ID={c}>"
            for c in seen]


def _assert_refused_untouched(path: str, code: str = "wrong_build"):
    assert sql_index("DELETE FROM") == -1, "nothing may be deleted for a file that is refused"
    assert sql_index("DROP INDEX") == -1
    assert sql_index("pg_try_advisory_lock") == -1, "refused before the loader is entered"
    assert copy_lines() == [], "no row of a refused file is written"
    assert not any(e[0] == "sql" and "INSERT INTO genome_sources" in e[1] for e in LOG)
    status, msg = final_status()
    assert status == "failed" and msg == U.GENOME_ERRORS[code][1], msg
    assert final_code() == code
    assert AFTER == [], "nothing downstream runs"
    assert Path(path).exists(), "the upload stays until the job is deleted, like every refusal"


def test_grch37_rows_sit_outside_the_grch38_gates():
    # Why the build has to be decided first: these rows pass every
    # position gate, and only a listed rsID would have hidden them.
    from backend.services import disclosure as D
    for r in APOE_37_ROWS:
        chrom, pos, rsid, ref = r.split("\t")[:4]
        assert not D.is_apoe_site(chrom, int(pos), None if rsid == "." else rsid, ref), r


def test_grch37_header_is_refused_before_anything_is_written():
    rows = _markers("GRCh37", 2, with_ids=True) + APOE_37_ROWS
    path = write_built_vcf("h37.vcf", rows, _contigs(rows, {"chr1": 249250621, "chr19": 59128983}))
    run_worker(path)
    _assert_refused_untouched(path)


def test_grch37_by_markers_without_ids_is_refused_and_leaves_no_apoe_rows():
    # No contig lengths, no ##reference, every ID `.`: only the marker
    # positions say GRCh37. A person hiding APOE sees nothing from it,
    # because nothing of it is stored.
    rows = _markers("GRCh37", 6, with_ids=False) + APOE_37_ROWS
    path = write_built_vcf("m37.vcf.gz", rows, _contigs(rows), gz=True)
    run_worker(path)
    _assert_refused_untouched(path)
    near_apoe = [ln for ln in copy_lines()
                 if ln.split("\t")[0] == "chr19" and 44_000_000 <= int(ln.split("\t")[1]) <= 46_000_000]
    assert near_apoe == []


def test_grch37_markers_win_over_a_grch38_header():
    # QC votes with the rsIDs of the loaded rows; whatever it would fail a
    # load for, the preflight refuses first.
    rows = _markers("GRCh37", 6, with_ids=True) + APOE_37_ROWS
    path = write_built_vcf("lying.vcf", rows, _contigs(rows, {"chr1": 248956422, "chr19": 58617616}))
    run_worker(path)
    _assert_refused_untouched(path)


def test_grch38_file_with_markers_loads():
    rows = _markers("GRCh38", 6, with_ids=True)
    path = write_built_vcf("ok38.vcf", rows, _contigs(rows, {"chr1": 248956422}),
                           extra_header="##reference=file:///ref/Homo_sapiens_assembly38.fasta")
    run_worker(path)
    status, msg = final_status()
    assert status == "completed", (status, msg)
    assert len(copy_lines()) == 6
    assert final_code_or_none() is None


def final_code_or_none():
    try:
        return final_code()
    except AssertionError:
        return None


def test_t2t_is_refused_as_another_build():
    rows = ROWS[:2]
    path = write_built_vcf("t2t.vcf", rows, _contigs(rows, {"chr1": 248387328}))
    run_worker(path)
    _assert_refused_untouched(path)
    rows = ROWS[:2]
    path = write_built_vcf("t2t-ref.vcf", rows, _contigs(rows),
                           extra_header="##reference=file:///refs/chm13v2.0.fa")
    run_worker(path)
    _assert_refused_untouched(path)


def test_a_file_nothing_decides_is_refused():
    # No header build, `.` IDs, two GRCh37 marker hits: under quorum, so
    # not shown to be GRCh38.
    rows = _markers("GRCh37", 2, with_ids=False) + APOE_37_ROWS
    path = write_built_vcf("undecided.vcf", rows, _contigs(rows))
    run_worker(path)
    _assert_refused_untouched(path, "unknown_build")
    # No header build and no markers at all.
    path = write_built_vcf("bare.vcf", ROWS[:2], _contigs(ROWS[:2]))
    run_worker(path)
    _assert_refused_untouched(path, "unknown_build")


def test_a_grch38_header_over_grch37_votes_is_refused():
    rows = _markers("GRCh37", 2, with_ids=True) + APOE_37_ROWS
    path = write_built_vcf("h38-v37.vcf", rows, _contigs(rows, {"chr1": 248956422}))
    run_worker(path)
    _assert_refused_untouched(path, "unknown_build")


def test_mixed_build_contigs_are_refused():
    rows = _markers("GRCh38", 6, with_ids=True)
    path = write_built_vcf("mixed.vcf", rows, _contigs(rows, {"chr1": 248956422, "chr22": 51304566}))
    run_worker(path)
    _assert_refused_untouched(path, "unknown_build")


def test_a_grch38_header_alone_loads():
    path = write_built_vcf("h38.vcf", ROWS[:2], _contigs(ROWS[:2], {"chr1": 248956422}))
    run_worker(path)
    assert final_status()[0] == "completed"
    assert len(copy_lines()) == 2


def test_markers_reaching_quorum_load_without_a_header_build():
    rows = _markers("GRCh38", 3, with_ids=False)
    path = write_built_vcf("q38.vcf", rows, _contigs(rows))
    run_worker(path)
    assert final_status()[0] == "completed"


def test_an_overlong_line_refuses_the_file():
    rows = ROWS[:1] + ["chr1\t900\t.\tA\tG\t50\tPASS\t" + "X" * (U._VCF_MAX_LINE + 10)
                       + "\tGT\t0/1"]
    path = write_built_vcf("long.vcf", rows, _contigs(rows))
    try:
        list(U._vcf_text_lines(path))
        raise AssertionError("an overlong line was read")
    except U.VCFRejected as e:
        assert e.code == "malformed_input"
    assert len(list(U._vcf_text_lines(write_built_vcf("short.vcf", ROWS[:1], _contigs(ROWS[:1]))))) > 1


def test_marker_read_stops_once_every_marker_has_an_rsid():
    from backend.services.prs_scoring import _BUILD_MARKERS
    read = []

    def lines():
        for r in _markers("GRCh38", len(_BUILD_MARKERS), with_ids=True) + ["chr1\t5\trs6265\tA\tG"]:
            read.append(r)
            yield r
    got = U._vcf_marker_positions(lines())
    assert len(got) == len(_BUILD_MARKERS)
    assert len(read) == len(_BUILD_MARKERS), "nothing past the last marker is read"


def test_header_build_and_decision_are_pure():
    H = U._vcf_header_build
    assert H("##contig=<ID=chr1,length=249250621>") == "GRCh37"
    assert H("##contig=<ID=1,length=249250621,assembly=b37>") == "GRCh37"
    assert H("##contig=<ID=chr1,length=248956422>\n##contig=<ID=chrX,length=156040895>") == "GRCh38"
    assert H("##contig=<ID=chr1,length=247249719>") == "NCBI36"
    assert H("##contig=<ID=chr1,length=248387328>") == "T2T-CHM13"
    assert H("##contig=<ID=chr1,length=249250621>\n##contig=<ID=chr2,length=242193529>") == U.MIXED_BUILDS
    assert H("##contig=<ID=chr1,length=249250621>\n##reference=hg38.fa") == "GRCh37", "lengths beat the name"
    assert H("##reference=file:///data/hs37d5.fa") == "GRCh37"
    assert H("##reference=/refs/b37/human.fa") == "GRCh37"
    assert H("##reference=file:///ref/hg19.fa") == "GRCh37"
    assert H("##reference=GRCh38") == "GRCh38"
    assert H("##reference=file:///refs/hs1.fa") == "T2T-CHM13"
    assert H("##reference=T2T-CHM13v2.0") == "T2T-CHM13"
    assert H("##contig=<ID=chr1>\n##reference=genome.fa") is None
    assert H("") is None

    D = U._decide_vcf_build
    g37 = {"build": "GRCh37", "votes": {"GRCh38": 0, "GRCh37": 5}}
    g38 = {"build": "GRCh38", "votes": {"GRCh38": 5, "GRCh37": 0}}
    under37 = {"build": "unknown", "votes": {"GRCh38": 0, "GRCh37": 2}}
    none = {"build": "unknown", "votes": {"GRCh38": 0, "GRCh37": 0}}
    assert D(None, g37)[1] == "wrong_build"
    assert D("GRCh38", g37)[1] == "wrong_build", "whatever the header says"
    assert D("GRCh37", g38)[1] == "wrong_build", "a header stating another build refuses"
    assert D("T2T-CHM13", {})[1] == "wrong_build"
    assert D(U.MIXED_BUILDS, g38)[1] == "unknown_build"
    assert D("GRCh38", under37)[1] == "unknown_build", "GRCh37 votes under quorum still refuse"
    assert D(None, under37)[1] == "unknown_build"
    assert D(None, none)[1] == "unknown_build", "undecided is refused"
    assert D("GRCh38", none) == ("GRCh38", None, None)
    assert D(None, g38) == ("GRCh38", None, None)
    assert D("GRCh38", {"build": "GRCh38", "votes": {"GRCh38": 9, "GRCh37": 1}})[1] is None

    M = U._vcf_marker_positions
    assert M(["11\t27679916\t.\tC\tT"]) == {"rs6265": 27679916}, "Ensembl names, position only"
    assert M(["chr11\t5\trs6265;rs1\tC\tT"]) == {"rs6265": 5}, "an rsID hit counts at any position"
    assert M(["chr12\t5\trs6265\tC\tT"]) == {}, "an rsID on the wrong chromosome does not"
    assert M(["chr11\t27679916\t.\tC\tT", "chr11\t27658369\trs6265\tC\tT"]) == {"rs6265": 27658369}, \
        "an rsID hit wins over a position hit"


# -------------------------------------------------------------- runner --

def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    try:
        for name, fn in tests:
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
