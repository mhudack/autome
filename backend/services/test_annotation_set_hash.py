#!/usr/bin/env python3
"""The annotation-set hash has no input derived from people (HUD-93).

Every read tool's response carries `data_version`, the annotation-set hash,
and every caller can see it. It used to include a live COUNT(*) of each
annotation table, snpedia_annotations among them. That table is filled from
the rsIDs people carry (pipeline/snpedia_client.py), every other input was
visible, and 16 hex characters can be brute-forced: the stamp leaked how
many SNPedia sites everyone carries, and when someone's genome added more.

Pinned here, with a fake connection and no database:

  * the hash reads annotation_runs only, never an annotation table;
  * it is stable across calls, and changes when a reference source is
    re-imported (a new run id) or its recorded n_rows changes;
  * a person-derived source (SNPedia) moves nothing: not its rows, not a
    run recorded for it;
  * reference_runs, which /provenance and the MCP stamp show, leaves the
    person-derived sources out;
  * the new hash recipe is adopted at startup without regenerating
    anyone's insights, while a real annotation change still regenerates.

`python backend/services/test_annotation_set_hash.py`.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from backend.services import annotation_runs as A  # noqa: E402
from backend.services import pipeline_versions as PV  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:300]}")
        failures.append(name)


def _run_row(source, run_id, n_rows, release="2026-10-01", checksum="abc"):
    return {"run_id": run_id, "source": source, "release": release, "release_date": None,
            "url": None, "checksum": checksum, "build": "GRCh38", "n_rows": n_rows,
            "finished_at": "2026-10-01 00:00:00"}


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


class FakeConn:
    """latest_runs' query answers with `runs`; any COUNT(*) answers with
    `counts[table]`, so a hash that still counted would move with it.
    pipeline_versions reads and writes `versions`."""

    def __init__(self, runs, counts=None, versions=None):
        self.runs = runs
        self.counts = counts or {}
        self.versions = dict(versions or {})
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        if "FROM annotation_runs" in sql:
            return _Result(self.runs)
        if "COUNT(*)" in sql:
            table = sql.split("FROM", 1)[1].split()[0]
            return _Result([{"n": self.counts.get(table, 0)}])
        if "FROM pipeline_versions" in sql:
            v = self.versions.get(params[0])
            return _Result([{"value": v}] if v is not None else [])
        if "INSERT INTO pipeline_versions" in sql:
            self.versions[params[0]] = params[1]
            return _Result([])
        raise AssertionError(f"unexpected SQL: {sql}")

    def commit(self):
        pass

    def rollback(self):
        pass


BASE = [_run_row("clinvar", "clinvar-1", 3_000_000), _run_row("gwas", "gwas-1", 700_000),
        _run_row("pharmgkb", "pharmgkb-1", 5_000), _run_row("clingen", "clingen-1", 2_000),
        _run_row("dbsnp_merged", "dbsnp_merged-1", 9_000_000)]


def test_reads_annotation_runs_only():
    conn = FakeConn(BASE, counts={"snpedia_annotations": 1234})
    A.annotation_set_hash(conn)
    tables = set(A._TABLE_OF.values())
    touched = [s for s in conn.sql if any(t in s for t in tables) or "COUNT(" in s.upper()]
    check("no annotation table read, no COUNT", touched == [], touched)
    check("annotation_runs read", any("FROM annotation_runs" in s for s in conn.sql), conn.sql)


def test_stable_across_calls():
    conn = FakeConn(BASE)
    a, b = A.annotation_set_hash(conn), A.annotation_set_hash(conn)
    check("same inputs, same hash", a == b, (a, b))
    check("16 hex characters", len(a) == 16 and all(c in "0123456789abcdef" for c in a), a)


def test_snpedia_moves_nothing():
    base = A.annotation_set_hash(FakeConn(BASE, counts={"snpedia_annotations": 10}))
    more_rows = A.annotation_set_hash(FakeConn(BASE, counts={"snpedia_annotations": 11}))
    check("more SNPedia rows: same hash", base == more_rows, (base, more_rows))
    with_run = A.annotation_set_hash(FakeConn(BASE + [_run_row("snpedia", "snpedia-9", 4242)]))
    check("a SNPedia run recorded: same hash", base == with_run, (base, with_run))
    other_run = A.annotation_set_hash(FakeConn(BASE + [_run_row("snpedia", "snpedia-10", 4243)]))
    check("a different SNPedia run: same hash", base == other_run, (base, other_run))
    # Reference tables' live counts are ignored too: only what was recorded.
    counted = A.annotation_set_hash(FakeConn(BASE, counts={"clinvar_annotations": 1}))
    check("a reference table's live count: same hash", base == counted, (base, counted))


def test_reimport_changes_the_hash():
    base = A.annotation_set_hash(FakeConn(BASE))
    for i, src in enumerate(r["source"] for r in BASE):
        runs = list(BASE)
        runs[i] = _run_row(src, f"{src}-2", BASE[i]["n_rows"])
        check(f"{src} re-imported (new run id): hash changes",
              A.annotation_set_hash(FakeConn(runs)) != base)
    runs = list(BASE)
    runs[0] = _run_row("clinvar", "clinvar-1", 3_000_001)
    check("recorded n_rows changes: hash changes", A.annotation_set_hash(FakeConn(runs)) != base)
    runs[0] = _run_row("clinvar", "clinvar-1", 3_000_000, checksum="def")
    check("recorded checksum changes: hash changes", A.annotation_set_hash(FakeConn(runs)) != base)


def test_reference_runs_leave_person_derived_sources_out():
    runs = A.reference_runs(FakeConn(BASE + [_run_row("snpedia", "snpedia-9", 4242)]))
    check("snpedia not shown", "snpedia" not in runs, sorted(runs))
    check("every reference source shown", set(runs) == {r["source"] for r in BASE}, sorted(runs))
    check("snpedia is person-derived", "snpedia" in A.PERSON_DERIVED_SOURCES)


def test_record_run_writes_nothing_for_a_person_derived_source():
    # annotation_runs is readable by everyone through the SQL tools; a
    # SNPedia run would say when someone's genome was annotated.
    conn = FakeConn([])
    A.record_run(conn, "snpedia", n_rows=4242)
    check("no SQL for a SNPedia run", conn.sql == [], conn.sql)
    conn = FakeConn([])
    try:
        A.record_run(conn, "clinvar", n_rows=3)
    except AssertionError:
        pass  # the fake refuses the INSERT; only that it was tried matters
    check("a reference run is still recorded",
          any("INSERT INTO annotation_runs" in q for q in conn.sql), conn.sql)


def _reconcile(versions, current):
    conn = FakeConn([], versions=versions)
    applied = []
    PV.reconcile_annotation_set(conn, current, lambda: applied.append(True))
    return conn.versions, applied


def test_new_recipe_is_adopted_without_regenerating():
    # The live database holds a format-1 hash and no format key.
    versions, applied = _reconcile({"annotation_set": "0123456789abcdef"}, "fedcba9876543210")
    check("recipe change: nothing regenerated", applied == [], applied)
    check("recipe change: new hash stored", versions.get("annotation_set") == "fedcba9876543210", versions)
    check("recipe change: format stored",
          versions.get("annotation_set_format") == A.ANNOTATION_SET_FORMAT, versions)


def test_annotation_change_still_regenerates():
    fmt = A.ANNOTATION_SET_FORMAT
    versions, applied = _reconcile({"annotation_set": "aaaa", "annotation_set_format": fmt}, "bbbb")
    check("same recipe, new annotations: regenerated", applied == [True], applied)
    check("new hash stored", versions.get("annotation_set") == "bbbb", versions)
    versions, applied = _reconcile({"annotation_set": "bbbb", "annotation_set_format": fmt}, "bbbb")
    check("nothing changed: nothing regenerated", applied == [], applied)


def _run():
    tests = [
        test_reads_annotation_runs_only,
        test_stable_across_calls,
        test_snpedia_moves_nothing,
        test_reimport_changes_the_hash,
        test_reference_runs_leave_person_derived_sources_out,
        test_record_run_writes_nothing_for_a_person_derived_source,
        test_new_recipe_is_adopted_without_regenerating,
        test_annotation_change_still_regenerates,
    ]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:  # a crash is a failure, not a skip
            print(f"  FAIL {t.__name__} raised {type(e).__name__}: {e}")
            failures.append(t.__name__)
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
