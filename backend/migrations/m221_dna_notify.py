"""
Migration 221: remember which DNA uploads owe the person an email (HUD-302).

An email goes out when the whole pipeline for one *uploaded* genome ends:
imported, annotated, scored and the insights written, or failed on the way.
A reanalysis (a prompt bump, a PRS panel expansion, an operator re-run) is
not an upload and must send nothing, so the mark lives on the upload job:

* notify_from: set when the upload's worker starts. NULL on every job that
  exists now, so nothing is backfilled.
* notify_failed_at / notify_ready_at: when each email was queued. Each is
  claimed with one UPDATE, so two finishers racing send one.
* notify_failed_stage: a stage that failed without failing the job (QC).
* notify_closed_at: the upload was superseded by a newer one, was cancelled,
  or ended with nothing to analyze (an array kept beside a whole genome).

Columns on upload_jobs, which already belongs to the person and is already
classified for export, erasure and the SQL tools.
"""

MIGRATION_VERSION = 221


def migrate(conn) -> None:
    for col, typ in (("notify_from", "TIMESTAMPTZ"), ("notify_failed_at", "TIMESTAMPTZ"),
                     ("notify_ready_at", "TIMESTAMPTZ"), ("notify_closed_at", "TIMESTAMPTZ"),
                     ("notify_failed_stage", "TEXT")):
        conn.execute(f"ALTER TABLE upload_jobs ADD COLUMN IF NOT EXISTS {col} {typ}")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
