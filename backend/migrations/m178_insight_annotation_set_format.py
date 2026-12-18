"""
Migration 178: drop annotation-set hashes made by the old recipe (HUD-100).

Until HUD-93 the annotation-set hash (annotation_runs.annotation_set_hash)
took in a live COUNT(*) of every annotation table, snpedia_annotations
among them. That table is filled from what people carry, so each
dna_insights.annotation_set written then encodes a past global SNPedia row
count, and 16 hex characters over inputs annotation_runs still exposes can
be brute-forced back to it. The insights page returns the value
(routers/insights.py, provenance.annotation_set).

Format 2 hashes only what annotation_runs recorded at import. This migration
keeps every insight's annotation_set that format 2 could have produced and
sets the rest to NULL, meaning "made under a recipe that no longer
identifies anything". Overwriting them with today's hash was the other
option and is wrong: it would say an insight was read from annotations that
may have been re-imported since.

The format-2 values are recomputed from annotation_runs itself: the latest
reference run per source as of every point in that table's history, plus
today's set. Missing one would cost an insight its provenance and nothing
else, so the reconstruction errs toward NULL.

It also removes the stored annotation_set from pipeline_versions while the
stored format is still 1, so /api/genome/provenance's stored_versions
never shows the old value. It does not adopt a new one: the startup
reconcile (pipeline_versions.reconcile_annotation_set) sees a format other
than 2 and adopts the hash it computes then, without reading the stored
value and without regenerating. Adopting here instead would turn an import
that lands between this migration and the reconcile into "new
annotations", and regenerate every genome.

Nothing here regenerates insights. dna_insights.annotation_set is
provenance only: nothing compares it or starts a run from it. The only
regeneration trigger on the annotation set is pipeline_versions, which this
leaves to the reconcile's format branch, which adopts without running
anything. dna_insights_runs is not touched.

The recipe that decides what to keep is frozen here rather than imported,
so a later format 3 can't change what this migration does to dna_insights
on a database that runs it late.
"""

import hashlib

# HUD-100 claims m178 (Oct 10), after HUD-25's m177.
MIGRATION_VERSION = 178

FORMAT = "2"

# annotation_runs.SOURCES and PERSON_DERIVED_SOURCES as of format 2.
_SOURCES = ("clinvar", "gwas", "pharmgkb", "snpedia", "clingen", "dbsnp_merged")
_PERSON_DERIVED = frozenset({"snpedia"})


def format2_hash(latest: dict) -> str:
    """annotation_runs.annotation_set_hash, format 2, over `latest`
    ({source: run row}) instead of a live query."""
    h = hashlib.sha256()
    for src in _SOURCES:
        if src in _PERSON_DERIVED:
            continue
        r = latest.get(src) or {}
        h.update(f"{src}|{r.get('run_id')}|{r.get('release')}|{r.get('checksum')}|{r.get('n_rows')}\n".encode())
    return h.hexdigest()[:16]


def format2_history(runs: list) -> set:
    """Every format-2 hash annotation_runs could have produced: the latest
    reference run per source as of each finished_at in its history, the
    empty set before the first, and the set as it stands now. `runs` are
    rows ordered by finished_at; a source's latest is the last one seen,
    which matches latest_runs' ORDER BY finished_at DESC."""
    latest: dict = {}
    hashes = {format2_hash(latest)}
    i = 0
    while i < len(runs):
        # Runs sharing a finished_at landed together as far as a reader at
        # that instant could tell; hash once they are all in.
        at = runs[i]["finished_at"]
        while i < len(runs) and runs[i]["finished_at"] == at:
            r = runs[i]
            if r["source"] not in _PERSON_DERIVED:
                latest[r["source"]] = r
            i += 1
        hashes.add(format2_hash(latest))
    return hashes


def _live_hash(conn):
    """annotation_runs.annotation_set_hash() when the code's format is still
    this migration's; None otherwise."""
    from backend.services import annotation_runs
    if annotation_runs.ANNOTATION_SET_FORMAT != FORMAT:
        return None
    return annotation_runs.annotation_set_hash(conn)


def _exists(conn, table: str) -> bool:
    return conn.execute("SELECT to_regclass(?) AS t", [table]).fetchone()["t"] is not None


def migrate(conn) -> None:
    runs = []
    if _exists(conn, "annotation_runs"):
        runs = conn.execute("""
            SELECT run_id, source, release, checksum, n_rows, finished_at
            FROM annotation_runs ORDER BY finished_at, run_id
        """).fetchall()
    known = format2_history(runs)
    # What the app computes today, kept too. Read before any write:
    # latest_runs rolls back on an error, which would undo an UPDATE made
    # before it.
    live = _live_hash(conn)
    if live is not None:
        known.add(live)

    if _exists(conn, "dna_insights"):
        # NULL is not in `known`, so rows that never had a value stay NULL;
        # the IS NOT NULL keeps them out of the UPDATE.
        conn.execute("""
            UPDATE dna_insights SET annotation_set = NULL
            WHERE annotation_set IS NOT NULL AND NOT (annotation_set = ANY(?))
        """, [sorted(known)])

    if _exists(conn, "pipeline_versions"):
        row = conn.execute(
            "SELECT value FROM pipeline_versions WHERE key = 'annotation_set_format'").fetchone()
        # Format 1 never wrote this key. A later format has its own adoption.
        if (row["value"] if row else None) in (None, "1"):
            conn.execute("DELETE FROM pipeline_versions WHERE key = 'annotation_set'")
    conn.commit()
