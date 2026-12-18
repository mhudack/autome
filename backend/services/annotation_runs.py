"""Provenance for the annotation tables.

Every import records a run: which source, which release and date, the
URL and checksum of what was downloaded, the build, how many rows landed.
The rows of that import carry the run id (annotation_run_id) and the
release (source_release). The annotation set hash — one string over the
latest run of every source — is stored on each insight when it is
generated and compared at startup: when it changes, the dependent stages
re-run and insights regenerate (pipeline_versions).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

SOURCES = ("clinvar", "gwas", "pharmgkb", "snpedia", "clingen", "dbsnp_merged")
_TABLE_OF = {"clinvar": "clinvar_annotations", "gwas": "gwas_associations",
             "pharmgkb": "pharmgkb_annotations", "snpedia": "snpedia_annotations",
             "clingen": "clingen_variants", "dbsnp_merged": "rsid_merges"}


# Sources whose table is filled from what people carry. SNPedia pages are
# fetched for the rsIDs in someone's genome (pipeline/snpedia_client.py), so
# that table's size and the timing of its runs describe other people's
# genomes. They stay out of every stamp any caller can see (HUD-93).
PERSON_DERIVED_SOURCES = frozenset({"snpedia"})


def record_run(conn, source: str, *, release: Optional[str] = None, release_date: Optional[str] = None,
               url: Optional[str] = None, checksum: Optional[str] = None, build: str = "GRCh38",
               n_rows: Optional[int] = None, started_at: Optional[datetime] = None,
               stamp_rows: bool = True) -> str:
    """Insert the run; stamp the source table's rows that have no run yet.
    Returns the run id. Never raises past a missing table (an older
    database), so an import is not failed by its own bookkeeping."""
    run_id = f"{source}-{uuid.uuid4().hex[:10]}"
    if source in PERSON_DERIVED_SOURCES:
        # annotation_runs is shared reference data, readable by everyone
        # through the SQL tools: a run here would say when someone's genome
        # was annotated and how many sites it added (HUD-93). Not recorded.
        return run_id
    try:
        conn.execute("""
            INSERT INTO annotation_runs (run_id, source, release, release_date, url, checksum, build, n_rows, started_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, [run_id, source, release, release_date, url, checksum, build, n_rows,
              started_at or datetime.now(timezone.utc)])
        table = _TABLE_OF.get(source)
        if stamp_rows and table:
            conn.execute(f"UPDATE {table} SET annotation_run_id = ?, source_release = ? "
                         f"WHERE annotation_run_id IS NULL", [run_id, release])
        conn.commit()
    except Exception:
        conn.rollback()
    return run_id


def latest_runs(conn) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    try:
        rows = conn.execute("""
            SELECT DISTINCT ON (source) run_id, source, release, release_date, url, checksum, build, n_rows, finished_at
            FROM annotation_runs ORDER BY source, finished_at DESC
        """).fetchall()
    except Exception:
        conn.rollback()
        return out
    for r in rows:
        d = dict(r)
        d["finished_at"] = str(d.get("finished_at"))
        out[d["source"]] = d
    return out


# Bumped when the hash's inputs change shape, so pipeline_versions can tell a
# new recipe apart from new annotations and adopt the value without
# regenerating every genome's insights.
#   1  latest run per source + live COUNT(*) of each table
#   2  latest run per reference source + the n_rows recorded at import;
#      person-derived sources left out (HUD-93)
ANNOTATION_SET_FORMAT = "2"


def reference_runs(conn) -> dict[str, dict[str, Any]]:
    """latest_runs without the person-derived sources: what may be shown to
    any caller."""
    return {k: v for k, v in latest_runs(conn).items() if k not in PERSON_DERIVED_SOURCES}


def annotation_set_hash(conn) -> str:
    """One hash over the latest import of every reference source: the
    identity of the annotation set an insight was read from.

    Only what annotation_runs recorded at import goes in (run id, release,
    checksum, n_rows), never a live count: a live COUNT(*) of a table that
    grows with what people carry is an aggregate over other people, and
    16 hex characters over otherwise public inputs can be brute-forced
    back to it. A re-import is a new run id, so the hash changes with it
    and with nothing else."""
    h = hashlib.sha256()
    runs = reference_runs(conn)
    for src in SOURCES:
        if src in PERSON_DERIVED_SOURCES:
            continue
        r = runs.get(src) or {}
        h.update(f"{src}|{r.get('run_id')}|{r.get('release')}|{r.get('checksum')}|{r.get('n_rows')}\n".encode())
    return h.hexdigest()[:16]


def sha256_of(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
