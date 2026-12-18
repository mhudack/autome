#!/usr/bin/env python3
"""Import a .genome bundle that is already on the server.

For a bundle too large to push through the browser: copy it to the volume
(`fly sftp` or `fly ssh sftp shell`, into /data/genome/), then on the machine:

    gosu daniel /app/.venv/bin/python /data/FullDNA/scripts/import-genome-bundle.py \\
        /data/genome/sample.genome.tar.gz --email user@example.com

Same loader as the upload endpoint (`backend/services/genome_bundle.py`),
same replace-then-annotate sequence, so the result is indistinguishable from
a browser upload apart from `upload_jobs` having no row for it.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import backend.db_owner  # noqa: E402,F401  (the schema owner: before anything opens the pool)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bundle", help="bundle directory, .tar, .tar.gz or .zip")
    ap.add_argument("--email", required=True, help="owner, as in the users table")
    ap.add_argument("--no-verify", action="store_true", help="skip manifest hash checks")
    ap.add_argument("--skip-annotations", action="store_true",
                    help="load variants only; run POST /api/upload/run-annotations later")
    ap.add_argument("--skip-insights", action="store_true",
                    help="do not regenerate DNA insights afterwards (POST /api/insights/regenerate later)")
    args = ap.parse_args()

    from backend.database import get_db_context
    from backend.services.genome_bundle import BundleError, after_variants_loaded, import_bundle

    with get_db_context() as conn:
        row = conn.execute("SELECT id FROM users WHERE email = ?", (args.email,)).fetchone()
    if not row:
        print("no user with that email", file=sys.stderr)
        return 2
    user_id = str(row["id"])

    path = Path(args.bundle)
    digest = None
    if path.is_file():
        h = hashlib.sha256()
        with path.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                h.update(chunk)
        digest = h.hexdigest()

    try:
        result = import_bundle(path, user_id, filename=path.name, archive_sha256=digest,
                               log=print, verify_hashes=not args.no_verify)
    except BundleError as e:
        print(f"rejected: {e}", file=sys.stderr)
        return 1

    print(f"loaded: {result.variants:,} variants (bundle #{result.bundle_id})")
    if args.skip_annotations:
        return 0

    started = after_variants_loaded(user_id, None, log=print, insights=not args.skip_insights)
    if started:
        # The run is a daemon thread in this process; exiting now would kill
        # it mid-way and leave dna_insights_runs saying "generating" forever.
        _wait_for_insights(user_id)
    return 0


def _wait_for_insights(user_id: str, max_minutes: int = 120) -> None:
    import time
    from backend.database import get_db_context

    last = None
    deadline = time.time() + max_minutes * 60
    while time.time() < deadline:
        with get_db_context() as conn:
            row = conn.execute(
                "SELECT status, progress, progress_message, error_message "
                "FROM dna_insights_runs WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return
        line = f"insights: {row['status']} {row['progress'] or 0}% {row['progress_message'] or ''}"
        if line != last:
            print(line, flush=True)
            last = line
        if row["status"] not in ("pending", "generating"):
            if row["error_message"]:
                print(f"insights failed: {row['error_message']}", file=sys.stderr)
            return
        time.sleep(30)
    print(f"insights still running after {max_minutes} minutes; leaving it — "
          "check /api/insights for its status", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
