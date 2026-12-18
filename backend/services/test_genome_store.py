#!/usr/bin/env python3
"""The canonical loader's pure parts: allele pairs and concordance (spec §1,
§4.7). The primary-genome rule against a fake connection is exercised in
backend/services/imports/genome_array/test_genome_array.py.

    .venv/bin/python backend/services/test_genome_store.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import genome_store as GS  # noqa: E402


def test_allele_pair():
    assert GS.allele_pair("A", "G", "0/1") == ("A", "G")
    assert GS.allele_pair("A", ".", "0/0") == ("A", "A")
    assert GS.allele_pair("A", "G", "1") == ("G", "G"), "haploid reads as homozygous"
    assert GS.allele_pair("A", "G", "0|1") == ("A", "G")
    assert GS.allele_pair("A", ".", "./.") is None
    assert GS.allele_pair("A", "G", "0/2") is None


def test_concordance():
    pairs = [
        ("chr1", 1, "A", "G", "0/1", "A", "G", "0/1"),     # agree
        ("chr1", 2, "A", ".", "0/0", "A", "G", "0/1"),     # disagree
        ("chr1", 3, "A", ".", "./.", "A", "G", "0/1"),     # not determined: not compared
        ("chr1", 4, "A", "G", "0/1", "A", "G", "0/1"),     # two WGS rows at one position: skipped
        ("chr1", 4, "A", "G", "0/1", "A", "T", "0/1"),
    ]
    c = GS.concordance_of(pairs)
    assert (c["sites"], c["agree"], c["rate"], c["multi_row_skipped"]) == (2, 1, 0.5, 1)
    assert c["sample_mismatch"] is True
    ok = GS.concordance_of([("chr1", i, "A", "G", "0/1", "A", "G", "0/1") for i in range(100)])
    assert ok["rate"] == 1.0 and not ok["sample_mismatch"]
    assert GS.concordance_of([])["rate"] is None


def test_call_tally_counts_rows_by_kind():
    cols = ("chrom", "pos", "genotype", "zygosity", "user_id")
    t = GS.CallTally(cols)
    t.add(["chr1\t1\t0/1\theterozygous\t7", "chr1\t2\t1/1\thomozygous_alt\t7",
           "chrX\t3\t1\themizygous\t7"])
    t.add(["chr1\t4\t0/0\thomozygous_ref\t7", "chr1\t5\t./.\tmissing\t7"])
    assert t.as_dict() == {"rows": 5, "variant_calls": 3, "reference_calls": 1, "no_calls": 1}
    # Without a zygosity column only rows are counted.
    t = GS.CallTally(("chrom", "pos"))
    t.add(["chr1\t1"])
    assert t.as_dict()["rows"] == 1 and t.as_dict()["variant_calls"] == 0


def test_source_endpoint_reads_stored_counts():
    from backend.routers import genome as G

    class Conn:
        def __init__(self):
            self.sql = []

        def execute(self, sql, params=()):
            self.sql.append(sql)
            return self

        def fetchone(self):
            return {"rows": 4, "variant_calls": 1, "reference_calls": 2, "no_calls": 1}

        def commit(self):
            pass

    stored = {"rows": 9, "variant_calls": 3, "reference_calls": 5, "no_calls": 1}
    c = Conn()
    assert G._source_call_counts(c, 7, {"id": 1, "call_counts": stored}) == stored
    assert c.sql == [], "stored counts are read, not recounted"
    c = Conn()
    got = G._source_call_counts(c, 7, {"id": 1, "call_counts": None})
    # Counted without the positions hidden with APOE, and marked so (HUD-109).
    assert got == {"rows": 4, "variant_calls": 1, "reference_calls": 2, "no_calls": 1, "apoe_excluded": True}
    assert "COUNT(*)" in c.sql[0] and "44902787" in c.sql[0], c.sql[0][:200]
    assert c.sql[1].startswith("UPDATE genome_sources SET call_counts")


def test_call_tally_leaves_the_hidden_positions_out():
    """HUD-109 (security review): what a load stores counts the rows outside
    the positions hidden with APOE, so an ε4/ε4 genome and an ε3/ε3 one
    store the same."""
    from backend.services.genome_store import CallTally
    cols = ("user_id", "chrom", "pos", "rsid", "ref", "alt", "genotype", "zygosity")
    shared = ["1\tchr1\t100\trs1\tA\tG\t0/1\theterozygous", "1\tchr2\t200\t\\N\tC\tC\t0/0\thomozygous_ref"]
    e4 = ["1\tchr19\t44908684\trs429358\tT\tC\t0/1\theterozygous",
          "1\tchr19\t44848259\t\\N\tC\tG\t1/1\thomozygous_alt",
          "1\t19\t44728895\t\\N\tG\tG\t0/0\thomozygous_ref",
          "1\tchr19\t44740000\trs62117160\tA\t.\t./.\tmissing"]
    a, b = CallTally(cols), CallTally(cols)
    a.add(shared + e4)
    b.add(shared)
    assert a.as_dict()["rows"] == 6 and b.as_dict()["rows"] == 2
    assert a.visible() == b.visible() == {"rows": 2, "variant_calls": 1, "reference_calls": 1, "no_calls": 0,
                                          "apoe_excluded": True}, (a.visible(), b.visible())


def test_failed_load_commits_nothing_and_keeps_the_previous_genome():
    """HUD-133: a load that fails partway rolls back. Nothing is committed
    after the delete of the previous genome, so it comes back with the
    rollback; the old non-atomic path committed after every batch."""
    from backend.services.genome_store import GenomeSource, load_genome

    class Cur:
        def __init__(self, log):
            self.log = log

        def execute(self, sql, params=()):
            self.log.append(("sql", " ".join(sql.split())))

        def fetchone(self):
            if "pg_try_advisory_lock" in self.log[-1][1]:
                return (True,)
            return None

        def copy_from(self, *a, **k):
            self.log.append(("copy", ""))

    class Raw:
        def __init__(self):
            self.log = []

        def cursor(self):
            return Cur(self.log)

        def commit(self):
            self.log.append(("commit", ""))

        def rollback(self):
            self.log.append(("rollback", ""))

    import inspect
    assert inspect.signature(load_genome).parameters["atomic"].default is True

    cols = ("user_id", "chrom", "pos", "zygosity")

    def batches():
        yield ["1\tchr1\t100\theterozygous"]
        raise RuntimeError("worker died mid-file")

    raw = Raw()
    try:
        load_genome(raw, 1, GenomeSource(kind="wgs_vcf", build_in="GRCh38"), batches(), cols, log=lambda _m: None)
        raise AssertionError("the failure must propagate")
    except RuntimeError:
        pass
    kinds = [k for k, _ in raw.log]
    deleted = next(i for i, (k, v) in enumerate(raw.log) if k == "sql" and v.startswith("DELETE FROM variants"))
    assert "copy" in kinds[deleted:], "the first batch was written"
    assert "commit" not in kinds, "nothing committed, so the old genome survives the rollback"
    assert "rollback" in kinds
    assert not any(k == "sql" and "DROP INDEX" in v for k, v in raw.log), "no shared index is dropped"


class _LogCur:
    """A cursor that records SQL; the advisory lock is always granted."""

    def __init__(self, log, fail_on=None, primary=None):
        self.log, self.fail_on, self.rowcount, self.primary = log, fail_on, 0, primary

    def execute(self, sql, params=()):
        text = " ".join(sql.split())
        self.log.append(("sql", text))
        if self.fail_on and self.fail_on in text:
            raise RuntimeError(f"refused: {self.fail_on}")

    def fetchone(self):
        if "pg_try_advisory_lock" in self.log[-1][1]:
            return (True,)
        if self.primary and self.log[-1][1].startswith("SELECT id, kind, file_sha256 FROM genome_sources"):
            return self.primary
        return None

    def fetchall(self):
        return []

    def copy_from(self, *a, **k):
        self.log.append(("copy", ""))


class _LogRaw:
    def __init__(self, fail_on=None, primary=None):
        self.log, self.fail_on, self.primary = [], fail_on, primary

    def cursor(self):
        return _LogCur(self.log, self.fail_on, self.primary)

    def commit(self):
        self.log.append(("commit", ""))

    def rollback(self):
        self.log.append(("rollback", ""))


def _sqls(raw):
    return [v for k, v in raw.log if k == "sql"]


def test_concordance_sample_is_taken_in_the_load_transaction():
    """HUD-400: the QC sample is written on the load's own cursor, before the
    delete, and is never committed on its own. On a separate connection it
    survived a rolled-back load and described the genome that stayed."""
    from backend.services.genome_store import GenomeSource, load_genome
    seen = []

    def snapshot(cur, platform):
        seen.append((cur, platform))
        cur.execute("INSERT INTO genome_concordance_sample SELECT 1")

    def batches():
        yield ["1\tchr1\t100\theterozygous"]
        raise RuntimeError("worker died mid-file")

    raw = _LogRaw()
    try:
        load_genome(raw, 1, GenomeSource(kind="wgs_vcf"), batches(), ("user_id", "chrom", "pos", "zygosity"),
                    log=lambda _m: None, snapshot=snapshot)
        raise AssertionError("the failure must propagate")
    except RuntimeError:
        pass
    assert len(seen) == 1 and isinstance(seen[0][0], _LogCur), "snapshot gets the load's cursor"
    assert seen[0][1] == "wgs", seen
    sqls = _sqls(raw)
    sample = sqls.index("INSERT INTO genome_concordance_sample SELECT 1")
    delete = next(i for i, v in enumerate(sqls) if v.startswith("DELETE FROM variants"))
    assert sqls[sample - 1] == "SAVEPOINT concordance_sample", sqls[:sample]
    assert sqls[sample + 1] == "RELEASE SAVEPOINT concordance_sample"
    assert sample < delete, "sampled before the old genome is deleted"
    assert "commit" not in [k for k, _ in raw.log], "nothing committed: the sample rolls back with the load"
    assert "rollback" in [k for k, _ in raw.log]


def test_a_failed_sample_does_not_fail_the_load():
    """A sample that errors is rolled back to its savepoint (a failed
    statement would otherwise abort the whole transaction), the sample the
    rollback brings back (of the genome before last) is deleted, and the
    load goes on and commits."""
    from backend.services.genome_store import GenomeSource, load_genome
    logs = []

    def snapshot(cur, platform):
        cur.execute("INSERT INTO genome_concordance_sample BOOM")

    raw = _LogRaw(fail_on="genome_concordance_sample BOOM")
    out = load_genome(raw, 1, GenomeSource(kind="wgs_vcf"), iter([["1\tchr1\t100\theterozygous"]]),
                      ("user_id", "chrom", "pos", "zygosity"), log=logs.append, snapshot=snapshot)
    sqls = _sqls(raw)
    i = sqls.index("INSERT INTO genome_concordance_sample BOOM")
    assert sqls[i + 1] == "ROLLBACK TO SAVEPOINT concordance_sample", sqls[i:i + 2]
    assert sqls[i + 2] == "DELETE FROM genome_concordance_sample WHERE user_id = %s", sqls[i:i + 3]
    assert out.primary and out.rows == 1
    assert ("commit", "") in raw.log, "the load still commits"
    assert any("concordance sample skipped" in m for m in logs), logs


def test_if_clearing_a_failed_sample_fails_the_load_fails():
    """No sample is fine; a stale one is not. If the delete after a failed
    sample fails, the load fails and nothing is committed."""
    from backend.services.genome_store import GenomeSource, load_genome

    class Twice(_LogCur):
        def execute(self, sql, params=()):
            text = " ".join(sql.split())
            self.log.append(("sql", text))
            if "BOOM" in text or text.startswith("DELETE FROM genome_concordance_sample"):
                raise RuntimeError("refused")

    raw = _LogRaw()
    raw.cursor = lambda: Twice(raw.log)

    def snapshot(cur, platform):
        cur.execute("INSERT INTO genome_concordance_sample BOOM")
    try:
        load_genome(raw, 1, GenomeSource(kind="wgs_vcf"), iter([["1\tchr1\t100\theterozygous"]]),
                    ("user_id", "chrom", "pos", "zygosity"), log=lambda _m: None, snapshot=snapshot)
        raise AssertionError("the load must fail")
    except RuntimeError:
        pass
    assert ("commit", "") not in raw.log
    assert not any(v.startswith("DELETE FROM variants") for v in _sqls(raw)), "failed before the delete"


def test_a_replaced_array_is_sampled_as_an_array():
    """The sample is labeled with the platform of the genome it samples,
    the one being replaced, not the incoming one."""
    from backend.services.genome_store import GenomeSource, load_genome
    for kind, want in (("array", "array"), ("wgs_vcf", "wgs"), ("genome_bundle", "wgs")):
        got = []
        raw = _LogRaw(primary=(9, kind, "sha-old"))
        load_genome(raw, 1, GenomeSource(kind="wgs_vcf", file_sha256="sha-new"),
                    iter([["1\tchr1\t100\theterozygous"]]), ("user_id", "chrom", "pos", "zygosity"),
                    log=lambda _m: None, snapshot=lambda cur, platform: got.append(platform))
        assert got == [want], (kind, got)


def test_the_load_waits_a_bounded_time_for_the_lock():
    """HUD-400: a held lock is retried until IMPORT_LOCK_WAIT_S, then
    refused with copy that names what can be holding it."""
    from backend.services import genome_store as G

    class Held:
        def __init__(self, free_after):
            self.n, self.free_after = 0, free_after

        def execute(self, sql, params=()):
            self.n += 1

        def fetchone(self):
            return (self.free_after is not None and self.n > self.free_after,)

    saved = G.IMPORT_LOCK_WAIT_S, G.IMPORT_LOCK_POLL_S
    G.IMPORT_LOCK_WAIT_S, G.IMPORT_LOCK_POLL_S = 0.3, 0.05
    try:
        c = Held(free_after=2)
        G.acquire_import_lock(c, 1)
        assert c.n == 3, "freed on the third try, so it waited"
        c = Held(free_after=None)
        try:
            G.acquire_import_lock(c, 1)
            raise AssertionError("must refuse once the wait is spent")
        except G.ImportInProgress as e:
            assert str(e) == G.IMPORT_BUSY
        assert 4 <= c.n <= 12, c.n
        assert G.acquire_import_lock.__defaults__ == (None,)
    finally:
        G.IMPORT_LOCK_WAIT_S, G.IMPORT_LOCK_POLL_S = saved
    assert G.IMPORT_LOCK_WAIT_S == 60.0
    assert "another import or an update to your genome" in G.IMPORT_BUSY.lower()


def test_snapshot_concordance_sample_never_commits():
    """The sample writer runs on the load's cursor: it has no commit to call,
    and uses %s placeholders (psycopg2), with the platform checked first."""
    from backend.services.genome_qc import snapshot_concordance_sample
    log = []
    cur = _LogCur(log)
    cur.rowcount = 7
    assert not hasattr(cur, "commit")
    n = snapshot_concordance_sample(cur, 5, log=lambda _m: None)
    assert n == 7, n
    assert log[0][1] == "DELETE FROM genome_concordance_sample WHERE user_id = %s", log[0]
    assert "?" not in log[1][1] and "WHERE user_id = %s" in log[1][1] and "%% 25" in log[1][1], log[1]
    try:
        snapshot_concordance_sample(_LogCur([]), 5, platform="x'; DROP")
        raise AssertionError("an unknown platform must be refused")
    except ValueError:
        pass


def test_pg_load_metrics_snapshot_is_safe_on_errors_and_mocks():
    # Cursor that rejects SAVEPOINT (e.g. autocommit or minimal mock): returns None cleanly
    class _RejectSavepointCur:
        def execute(self, sql, params=None):
            if "SAVEPOINT" in sql:
                raise RuntimeError("SAVEPOINT not supported")

    assert GS._pg_load_metrics_snapshot(_RejectSavepointCur()) is None

    # Cursor that returns a non-integer row: rolls back BEFORE releasing savepoint (never rolls back after RELEASE)
    ops: list[str] = []

    class _BadRowCur:
        def execute(self, sql, params=None):
            ops.append(" ".join(sql.split()))

        def fetchone(self):
            return ("0/100", None, 0, 0, 0)  # int(None) raises TypeError

    assert GS._pg_load_metrics_snapshot(_BadRowCur()) is None
    assert ops[0] == "SAVEPOINT load_metrics_snap", ops
    assert "ROLLBACK TO SAVEPOINT load_metrics_snap" in ops, ops
    # Must NOT have released before rollback
    assert ops.index("ROLLBACK TO SAVEPOINT load_metrics_snap") < ops.index("RELEASE SAVEPOINT load_metrics_snap"), ops

    # _log_load_metrics rolls back explicitly when post-commit after-snapshot returns None
    rolled_back = []

    class _FakeRaw:
        def rollback(self):
            rolled_back.append(True)

    GS._log_load_metrics(
        _FakeRaw(), _RejectSavepointCur(),
        {"lsn": "0/1", "variants_bytes": 1, "blocks_bytes": 0, "db_bytes": 1, "dead_tup": 0},
        started=0.0, visible_rows=1, log=lambda _m: None,
    )
    assert rolled_back == [True], rolled_back


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
