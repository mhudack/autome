"""m178 drops annotation-set hashes made by the format-1 recipe and keeps
format-2 ones, without regenerating anything (HUD-100).

`python backend/migrations/test_m178_insight_annotation_set_format.py`. No
database: a fake connection that answers the statements m178 and
annotation_runs make and refuses any other, so a statement this test didn't
expect (a write to dna_insights_runs, a DELETE) fails it."""

import hashlib
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

import m178_insight_annotation_set_format as M  # noqa: E402
from backend.services import annotation_runs as AR  # noqa: E402
from backend.services import pipeline_versions as PV  # noqa: E402

T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


def _mk(run_id, source, days, release="r1", checksum="c", n_rows=10):
    return {"run_id": run_id, "source": source, "release": release, "release_date": None,
            "url": None, "checksum": checksum, "build": "GRCh38", "n_rows": n_rows,
            "finished_at": T0 + timedelta(days=days)}


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


class FakeDB:
    """annotation_runs, dna_insights and pipeline_versions in memory."""

    def __init__(self, runs, insights, versions=None, tables=("annotation_runs", "dna_insights",
                                                              "pipeline_versions")):
        self.runs = list(runs)
        self.insights = [dict(i) for i in insights]
        self.versions = dict(versions or {})
        self.tables = set(tables)
        self.sql = []
        self.commits = self.rollbacks = 0

    def execute(self, sql, params=None):
        q = " ".join(sql.split())
        self.sql.append(q)
        if "to_regclass" in q:
            return _Rows([{"t": params[0] if params[0] in self.tables else None}])
        if q.startswith("SELECT run_id, source, release, checksum, n_rows, finished_at FROM annotation_runs"):
            return _Rows(sorted(self.runs, key=lambda r: (r["finished_at"], r["run_id"])))
        if q.startswith("SELECT DISTINCT ON (source)"):
            latest = {}
            for r in sorted(self.runs, key=lambda r: r["finished_at"]):
                latest[r["source"]] = r
            return _Rows([dict(r) for _, r in sorted(latest.items())])
        if q.startswith("UPDATE dna_insights SET annotation_set = NULL WHERE annotation_set IS NOT NULL"):
            keep = set(params[0])
            for i in self.insights:
                if i["annotation_set"] is not None and i["annotation_set"] not in keep:
                    i["annotation_set"] = None
            return _Rows([])
        if q.startswith("SELECT value FROM pipeline_versions WHERE key = 'annotation_set_format'"):
            v = self.versions.get("annotation_set_format")
            return _Rows([{"value": v}] if v is not None else [])
        if q.startswith("SELECT value FROM pipeline_versions WHERE key = ?"):
            v = self.versions.get(params[0])
            return _Rows([{"value": v}] if v is not None else [])
        if q == "DELETE FROM pipeline_versions WHERE key = 'annotation_set'":
            self.versions.pop("annotation_set", None)
            return _Rows([])
        if q.startswith("INSERT INTO pipeline_versions (key, value, updated_at)"):
            self.versions[params[0]] = params[1]
            return _Rows([])
        raise AssertionError(f"unexpected statement: {q[:160]}")

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def format1_hash(runs, counts):
    """The pre-HUD-93 recipe: latest run per source plus a live COUNT(*) of
    each table, snpedia_annotations included (git 54a45cc^)."""
    latest = {}
    for r in sorted(runs, key=lambda r: r["finished_at"]):
        latest[r["source"]] = r
    h = hashlib.sha256()
    for src in AR.SOURCES:
        r = latest.get(src) or {}
        h.update(f"{src}|{r.get('run_id')}|{r.get('release')}|{counts.get(src)}\n".encode())
    return h.hexdigest()[:16]


EARLY = [_mk("clinvar-a", "clinvar", 0), _mk("gwas-a", "gwas", 1)]
LATER = EARLY + [_mk("clinvar-b", "clinvar", 20, release="r2", checksum="c2", n_rows=12)]


def _world(versions=None, **kw):
    """Six insights: two format-1 hashes, a format-2 hash of today's set, one
    of an earlier set (before the ClinVar re-import), one NULL, and one
    format-1 hash with a different SNPedia count."""
    now2 = M.format2_hash({"clinvar": LATER[2], "gwas": LATER[1]})
    then2 = M.format2_hash({"clinvar": EARLY[0], "gwas": EARLY[1]})
    old_a = format1_hash(EARLY, {"clinvar": 100, "gwas": 50, "snpedia": 4321})
    old_b = format1_hash(LATER, {"clinvar": 120, "gwas": 50, "snpedia": 5000})
    old_c = format1_hash(LATER, {"clinvar": 120, "gwas": 50, "snpedia": 5001})
    insights = [
        {"id": 1, "user_id": 7, "title": "a", "body": "x", "annotation_set": old_a},
        {"id": 2, "user_id": 7, "title": "b", "body": "y", "annotation_set": old_b},
        {"id": 3, "user_id": 7, "title": "c", "body": "z", "annotation_set": now2},
        {"id": 4, "user_id": 8, "title": "d", "body": "w", "annotation_set": then2},
        {"id": 5, "user_id": 8, "title": "e", "body": "v", "annotation_set": None},
        {"id": 6, "user_id": 9, "title": "f", "body": "u", "annotation_set": old_c},
    ]
    return FakeDB(LATER, insights, versions, **kw), {"now2": now2, "then2": then2}


# --- what it keeps and what it drops --------------------------------------

def test_version():
    assert M.MIGRATION_VERSION == 178


def test_the_frozen_recipe_is_the_apps_format_2():
    # If annotation_set_hash changes without a format bump, the hashes m178
    # keeps would stop matching the ones insights carry.
    assert AR.ANNOTATION_SET_FORMAT == M.FORMAT == "2", AR.ANNOTATION_SET_FORMAT
    db, h = _world()
    assert AR.annotation_set_hash(db) == h["now2"], (AR.annotation_set_hash(db), h["now2"])
    assert tuple(AR.SOURCES) == M._SOURCES and AR.PERSON_DERIVED_SOURCES == M._PERSON_DERIVED


def test_format_1_hashes_are_nulled_format_2_kept():
    db, h = _world(versions={"annotation_set_format": "2", "annotation_set": "whatever"})
    M.migrate(db)
    got = {i["id"]: i["annotation_set"] for i in db.insights}
    assert got[1] is None and got[2] is None and got[6] is None, got
    assert got[3] == h["now2"], "today's format-2 hash kept"
    assert got[4] == h["then2"], "a format-2 hash from before a re-import kept"
    assert got[5] is None
    assert db.commits == 1


def test_nothing_else_about_an_insight_changes():
    db, _ = _world()
    before = [{k: v for k, v in i.items() if k != "annotation_set"} for i in db.insights]
    M.migrate(db)
    after = [{k: v for k, v in i.items() if k != "annotation_set"} for i in db.insights]
    assert before == after, "only annotation_set may change; no row added or removed"


def test_snpedia_runs_do_not_enter_the_kept_set():
    # A SNPedia run (recorded before HUD-93 stopped recording them) is
    # person-derived and outside format 2: it must not mint extra hashes.
    runs = LATER + [_mk("snpedia-a", "snpedia", 5, n_rows=4321)]
    assert M.format2_history(runs) == M.format2_history(LATER)


def test_runs_finishing_together_hash_once():
    runs = [_mk("clinvar-a", "clinvar", 0), _mk("gwas-a", "gwas", 0)]
    hashes = M.format2_history(sorted(runs, key=lambda r: (r["finished_at"], r["run_id"])))
    # the empty set and the pair; never clinvar alone
    assert hashes == {M.format2_hash({}), M.format2_hash({"clinvar": runs[0], "gwas": runs[1]})}


def test_missing_tables_are_a_no_op():
    db, _ = _world(tables=())
    M.migrate(db)
    assert db.commits == 1
    assert not any(s.startswith(("UPDATE", "INSERT")) for s in db.sql), db.sql


# --- no regeneration -------------------------------------------------------

def _regenerates_after(db) -> bool:
    """Run the startup reconcile the way pipeline_versions does after boot
    and report whether it would regenerate anyone."""
    ran = []
    PV.reconcile_annotation_set(db, AR.annotation_set_hash(db), lambda: ran.append(1))
    return bool(ran)


def test_no_regeneration_when_already_on_format_2():
    db, h = _world(versions={"annotation_set_format": "2", "annotation_set": None})
    db.versions["annotation_set"] = h["now2"]
    M.migrate(db)
    assert db.versions == {"annotation_set_format": "2", "annotation_set": h["now2"]}, db.versions
    assert not any(s.startswith(("INSERT INTO pipeline_versions", "DELETE")) for s in db.sql), \
        "pipeline_versions left alone once format 2 is adopted"
    assert not _regenerates_after(db)


def test_format_1_stored_value_removed_and_reconcile_adopts_without_regenerating():
    # Before the first post-HUD-93 boot: a format-1 hash stored, no format
    # key. m178 removes it; the reconcile then adopts today's hash.
    db, h = _world(versions={"annotation_set": "f1f1f1f1f1f1f1f1"})
    M.migrate(db)
    assert db.versions == {}, db.versions
    assert not _regenerates_after(db)
    assert db.versions == {"annotation_set": h["now2"], "annotation_set_format": "2"}, db.versions
    assert not _regenerates_after(db), "and the boot after that"


def test_an_import_between_migration_and_reconcile_does_not_regenerate():
    db, _ = _world(versions={"annotation_set": "f1f1f1f1f1f1f1f1"})
    M.migrate(db)
    db.runs.append(_mk("gwas-b", "gwas", 30, release="r2"))
    assert not _regenerates_after(db)


def test_only_these_statements_run():
    # The fake refuses anything else; this pins the list so a later edit
    # that, say, clears dna_insights_runs or deletes rows is noticed.
    db, _ = _world(versions={"annotation_set": "f1f1f1f1f1f1f1f1"})
    M.migrate(db)
    writes = [s for s in db.sql if not s.startswith("SELECT")]
    assert all(s.startswith("UPDATE dna_insights SET annotation_set = NULL")
               or s == "DELETE FROM pipeline_versions WHERE key = 'annotation_set'"
               for s in writes), writes
    assert not any("dna_insights_runs" in s for s in db.sql), db.sql
    assert db.rollbacks == 0, "a rollback would undo the UPDATE"


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t(); print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
