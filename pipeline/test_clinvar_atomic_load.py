#!/usr/bin/env python3
"""A ClinVar rebuild never shows readers an empty or partial table (HUD-73).

`load_clinvar_rows` used to drop the indexes, TRUNCATE and commit, then
refill over five minutes in 100k-row commits; every direct reader of
`clinvar_annotations` (variant pages, query_variant, the genome tools) saw
an empty, then half-loaded, index-less table for the duration. It now
stages, gates, and swaps with DELETE + INSERT … SELECT in one transaction,
so readers see the old rows through MVCC until the commit; TRUNCATE's
ACCESS EXCLUSIVE lock would have queued them for minutes and could take
the app's whole connection pool. These tests drive it against a fake
connection that records every statement and every COMMIT/ROLLBACK:

  * success: COPY goes only to staging; the DELETE, INSERT … SELECT and the
    annotation_runs row sit between two COMMITs with none in between; no
    TRUNCATE and no index DDL on the live table anywhere; VACUUM (ANALYZE)
    runs in autocommit after; staging is dropped.
  * the gate: parsed != staged, nothing parsed, a parse that dies, an
    unstamped row, or a rebuild under 95% of the live rows (unless
    allow_shrink) all raise with no statement ever touching the live table.
  * stamp_row gives every row its tier, rule, run id and release, by the
    same rule strings `retier` writes, so retier has nothing to change.
  * a lock timeout on the DELETE is retried; a short INSERT rolls back.
  * the variant-match report runs only with --report, and the refresh
    script does not ask for it.

    .venv/bin/python pipeline/test_clinvar_atomic_load.py
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import clinvar_vcf as C  # noqa: E402

RUN = {"run_id": "clinvar-test", "release": "20261005", "url": "u", "checksum": "c", "started_at": None}


class LockNotAvailable(Exception):
    pgcode = "55P03"


class FakeConn:
    """Enough of psycopg2 for the loader. `log` holds every statement, plus
    'COMMIT' and 'ROLLBACK' markers, in order."""

    def __init__(self, *, lose_rows: int = 0, lock_failures: int = 0, insert_short: int = 0,
                 live_rows: int = 0, unstamped: int = 0, vacuum_fails: bool = False):
        self.vacuum_fails = vacuum_fails
        self.log: list[str] = []
        self.autocommit = False
        self.live_rows = live_rows
        self.unstamped = unstamped
        self.vacuum_autocommit = None
        self.staged = 0
        self.lose_rows = lose_rows        # rows a COPY accepts but staging doesn't hold
        self.lock_failures = lock_failures
        self.insert_short = insert_short  # rows the swap's INSERT comes up short
        self.copied_to: list[str] = []

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.log.append("COMMIT")

    def rollback(self):
        self.log.append("ROLLBACK")


class FakeCursor:
    def __init__(self, conn: FakeConn):
        self.c = conn
        self._result: list = []
        self.rowcount = -1

    def execute(self, sql: str, params=None):
        sql = " ".join(sql.split())
        self.c.log.append(sql)
        if sql.startswith("VACUUM"):
            self.c.vacuum_autocommit = self.c.autocommit
            if self.c.vacuum_fails:
                raise RuntimeError("could not extend file")
        if sql.startswith("DELETE FROM clinvar_annotations") and self.c.lock_failures:
            self.c.lock_failures -= 1
            raise LockNotAvailable("canceling statement due to lock timeout")
        if sql == f"SELECT COUNT(*) FROM {C.STAGING}":
            self._result = [(max(0, self.c.staged - self.c.lose_rows),)]
        elif sql.startswith(f"SELECT COUNT(*) FROM {C.STAGING} WHERE"):
            self._result = [(self.c.unstamped,)]
        elif sql == "SELECT COUNT(*) FROM clinvar_annotations":
            self._result = [(self.c.live_rows,)]
        elif sql.startswith("INSERT INTO clinvar_annotations"):
            self.rowcount = max(0, self.c.staged - self.c.lose_rows) - self.c.insert_short
        else:
            self._result = []

    def fetchone(self):
        return self._result[0]

    def fetchall(self):
        return self._result

    def copy_from(self, f, table, columns=None, null=None):
        n = sum(1 for line in f.read().split("\n") if line)
        self.c.log.append(f"COPY {table} ({n})")
        self.c.copied_to.append(table)
        self.c.staged += n


def _rows(n: int):
    for i in range(n):
        yield C.stamp_row({"chrom": "chr1", "pos": 1000 + i, "ref": "A", "alt": "G",
                           "clinical_significance": "Benign", "review_stars": 1}, RUN["run_id"], RUN["release"])


def _touches_live(stmt: str) -> bool:
    """A statement that reads or changes the live table's rows or indexes.
    The staging CREATE … AS SELECT … FROM clinvar_annotations WITH NO DATA
    reads only its column types, so it does not count."""
    if stmt in ("COMMIT", "ROLLBACK") or stmt.startswith("COPY "):
        return False
    if "WITH NO DATA" in stmt:
        return False
    if stmt == "SELECT COUNT(*) FROM clinvar_annotations":   # the floor's read
        return False
    return bool(re.search(r"\bclinvar_annotations\b(?!_staging)", stmt))


def _load(conn, n=250, **kw):
    out: list[str] = []
    return C.load_clinvar_rows(_rows(n) if isinstance(n, int) else n, log=out.append,
                               batch_size=100, conn=conn, run=RUN, **kw), out


def test_success_is_one_delete_insert_transaction_and_no_truncate():
    conn = FakeConn(live_rows=250)
    loaded, _ = _load(conn, 250)
    assert loaded == 250, loaded
    assert set(conn.copied_to) == {C.STAGING}, conn.copied_to
    assert conn.log.count(f"COPY {C.STAGING} (100)") == 2 and f"COPY {C.STAGING} (50)" in conn.log

    log = conn.log
    assert not any(s.startswith("TRUNCATE") for s in log), "TRUNCATE locks readers out"
    assert not any(s.startswith(("DROP INDEX", "REINDEX")) for s in log), "live indexes stay in place"
    d = log.index("DELETE FROM clinvar_annotations")
    end = next(i for i in range(d, len(log)) if log[i] in ("COMMIT", "ROLLBACK"))
    assert log[end] == "COMMIT", log[d:end + 1]
    start = max(i for i in range(d) if log[i] in ("COMMIT", "ROLLBACK"))
    swap = log[start + 1:end]
    assert swap[0].startswith("SET LOCAL lock_timeout"), swap
    assert swap[-2].startswith("INSERT INTO clinvar_annotations") and f"FROM {C.STAGING}" in swap[-2], swap
    for col in C.STAMPED + ("source_release",):
        assert col in swap[-2], (col, swap[-2])
    # The run row commits with the rows that carry its id.
    assert swap[-1].startswith("INSERT INTO annotation_runs"), swap[-1]
    # Every statement that changes the live table is inside that span,
    # except the VACUUM and the IF NOT EXISTS index guards after it.
    outside = [s for i, s in enumerate(log) if _touches_live(s) and not (start < i < end)
               and not s.startswith(("VACUUM", "CREATE INDEX IF NOT EXISTS", "CREATE UNIQUE INDEX IF NOT EXISTS"))]
    assert not outside, outside
    v = log.index("VACUUM (ANALYZE) clinvar_annotations")
    assert v > end and conn.vacuum_autocommit is True and conn.autocommit is False
    assert all("IF NOT EXISTS" in s for s in log[v:] if s.startswith(("CREATE INDEX", "CREATE UNIQUE INDEX")))
    assert f"DROP TABLE IF EXISTS {C.STAGING}" in log[end:v]


def test_a_failed_vacuum_after_the_swap_does_not_fail_the_import():
    """The swap has committed; a VACUUM failure is logged, not raised."""
    conn = FakeConn(live_rows=250, vacuum_fails=True)
    loaded, out = _load(conn, 250)
    assert loaded == 250, loaded
    assert any("VACUUM after the swap failed" in line for line in out), out
    assert conn.autocommit is False


def test_a_rebuild_under_the_floor_is_refused_unless_allowed():
    conn = FakeConn(live_rows=1000)
    try:
        _load(conn, 940)
    except C.ClinvarLoadIncomplete as e:
        assert "suspiciously small" in str(e) and "940" in str(e), e
    else:
        raise AssertionError("a rebuild at 94% of the live rows was swapped")
    assert not [s for s in conn.log if _touches_live(s)]
    # At the floor it passes; below it, allow_shrink lets it through.
    assert _load(FakeConn(live_rows=1000), 950)[0] == 950
    assert _load(FakeConn(live_rows=1000), 940, allow_shrink=True)[0] == 940
    # A first load into an empty table has no floor.
    assert _load(FakeConn(live_rows=0), 10)[0] == 10


def test_an_unstamped_row_aborts():
    conn = FakeConn(unstamped=3)
    try:
        _load(conn, 120)
    except C.ClinvarLoadIncomplete as e:
        assert "lack" in str(e), e
    else:
        raise AssertionError("unstamped rows were swapped live")
    assert not [s for s in conn.log if _touches_live(s)]


def test_stamp_row_fills_every_stamped_column_by_retiers_rules():
    from backend.services import evidence_tiers as T
    cases = [
        ("Pathogenic", 2, "MSH6"), ("Pathogenic", 2, "CFTR"), ("Likely pathogenic", 1, None),
        ("Pathogenic", 0, "BRCA1"), ("Benign", 3, "MSH6"),
        ("Conflicting classifications of pathogenicity", 1, "HFE"), ("Pathogenic/Likely pathogenic", None, "LDLR"),
    ]
    rules = set()
    for sig, stars, gene in cases:
        r = C.stamp_row({"clinical_significance": sig, "review_stars": stars, "gene_symbol": gene},
                        "clinvar-x", "20261005")
        for col in C.STAMPED:
            assert r[col], (col, r)
        assert r["source_release"] == "20261005"
        assert r["evidence_tier"] in T.TIERS
        rules.add(r["tier_rule"])
    assert {C.stamp_row({"clinical_significance": s, "review_stars": st, "gene_symbol": g}, "x", None)
            ["evidence_tier"] for s, st, g in cases} == {"T1", "T2", "T3"}
    # Every rule written here is a literal in retier's SQL, so retier's
    # rewrite (and its tier_rule) would be the same string: a no-op.
    sql = T.RETIER_SQL["clinvar_annotations"]
    for rule in rules:
        assert f"'{rule}'" in sql, rule
    # Every stamped column is loaded, so it is in staging and in the swap.
    for col in C.STAMPED + ("source_release",):
        assert col in C.COLUMNS, col


def test_a_lost_batch_aborts_before_the_live_table_is_touched():
    conn = FakeConn(lose_rows=100)
    try:
        _load(conn, 250)
    except C.ClinvarLoadIncomplete as e:
        assert "parsed 250" in str(e) and "staged 150" in str(e), e
    else:
        raise AssertionError("a short staging table was swapped live")
    assert not [s for s in conn.log if _touches_live(s)], [s for s in conn.log if _touches_live(s)]
    assert f"DROP TABLE IF EXISTS {C.STAGING}" in conn.log[-3:]


def test_nothing_parsed_aborts():
    conn = FakeConn()
    try:
        _load(conn, 0)
    except C.ClinvarLoadIncomplete:
        pass
    else:
        raise AssertionError("an empty parse emptied the live table")
    assert not [s for s in conn.log if _touches_live(s)]


def test_a_parse_that_dies_midway_never_reaches_the_swap():
    def rows():
        yield from _rows(150)
        raise OSError("truncated gzip")
    conn = FakeConn()
    try:
        _load(conn, rows())
    except OSError:
        pass
    else:
        raise AssertionError("expected the parse error to propagate")
    assert not [s for s in conn.log if _touches_live(s)]


def test_a_lock_timeout_is_retried_then_the_swap_runs():
    C.time.sleep, real = (lambda s: None), C.time.sleep
    try:
        conn = FakeConn(lock_failures=2)
        loaded, out = _load(conn, 120, lock_attempts=3)
    finally:
        C.time.sleep = real
    assert loaded == 120
    assert conn.log.count("DELETE FROM clinvar_annotations") == 3
    assert sum("lock not available" in m for m in out) == 2, out
    # Each failed attempt was rolled back before the next began.
    for i, s in enumerate(conn.log):
        if s.startswith("DELETE FROM clinvar_annotations") and i + 1 < len(conn.log) and conn.log[i + 1] == "ROLLBACK":
            break
    else:
        raise AssertionError("a failed lock attempt was not rolled back")


def test_lock_timeouts_that_never_clear_give_up_without_swapping():
    C.time.sleep, real = (lambda s: None), C.time.sleep
    try:
        conn = FakeConn(lock_failures=99)
        _load(conn, 120, lock_attempts=2)
    except LockNotAvailable:
        pass
    else:
        raise AssertionError("expected the lock error after the last attempt")
    finally:
        C.time.sleep = real
    assert not any(s.startswith("INSERT INTO clinvar_annotations") for s in conn.log)


def test_a_short_insert_rolls_the_whole_swap_back():
    conn = FakeConn(insert_short=1)
    try:
        _load(conn, 120)
    except C.ClinvarLoadIncomplete:
        pass
    else:
        raise AssertionError("a short insert was committed")
    t = conn.log.index("DELETE FROM clinvar_annotations")
    after = conn.log[t:]
    first_end = next(s for s in after if s in ("COMMIT", "ROLLBACK"))
    assert first_end == "ROLLBACK", after


def test_match_report_runs_only_when_asked():
    from pipeline import cli
    import pipeline.clinvar_vcf as vcf
    calls, rebuilds = [], []
    real_rebuild, real_match = vcf.rebuild_clinvar, cli.annotate_variants_from_clinvar
    vcf.rebuild_clinvar = lambda **kw: rebuilds.append(kw) or {"loaded": 1}
    cli.annotate_variants_from_clinvar = lambda db: calls.append(db) or {"rsid_matches": 0, "position_matches": 0}
    try:
        import pipeline.clingen_client as cg
        real_backfill = cg.backfill_clingen_rsids
        cg.backfill_clingen_rsids = lambda db: None
        try:
            base = dict(database=None, from_summary=False, force=False, assembly="GRCh38",
                        resume=False, skip_match=False)
            cli.cmd_import_clinvar(argparse.Namespace(report=False, **base))
            assert calls == [], "the match step ran without --report"
            cli.cmd_import_clinvar(argparse.Namespace(report=True, **base))
            assert len(calls) == 1
            cli.cmd_import_clinvar(argparse.Namespace(report=False, allow_shrink=True, **base))
            assert [k.get("allow_shrink") for k in rebuilds] == [False, False, True], rebuilds
        finally:
            cg.backfill_clingen_rsids = real_backfill
    finally:
        vcf.rebuild_clinvar, cli.annotate_variants_from_clinvar = real_rebuild, real_match

    # The real argument parser: --report defaults off, --skip-match still parses.
    seen = []
    real_cmd, real_argv = cli.cmd_import_clinvar, sys.argv
    cli.cmd_import_clinvar = seen.append
    try:
        for argv in (["import-clinvar"], ["import-clinvar", "--skip-match"], ["import-clinvar", "--report"]):
            sys.argv = ["cli"] + argv
            cli.main()
    finally:
        cli.cmd_import_clinvar, sys.argv = real_cmd, real_argv
    assert [a.report for a in seen] == [False, False, True], [a.report for a in seen]
    assert not any(a.allow_shrink for a in seen)


def test_refresh_script_does_not_ask_for_the_report():
    script = (ROOT / "scripts" / "refresh-annotations.sh").read_text()
    clinvar_lines = [l for l in script.splitlines() if "import-clinvar" in l and not l.lstrip().startswith("#")]
    assert clinvar_lines, "refresh-annotations.sh no longer imports ClinVar"
    assert not any("--report" in l for l in clinvar_lines), clinvar_lines


def _run() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
