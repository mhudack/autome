#!/usr/bin/env python3
"""Backfill and verify durable `/data` files into Cloudflare R2 (HUD-508).

Idempotent and resumable: lists existing objects in each target bucket prefix
first and skips files whose byte size already matches. Uses streaming PUT and
S3 Multipart Upload (in `backend.services.r2_storage.upload_file`) so large
files (e.g. 942 MB `hg38.fa.bgz`, 707 MB `gwas_catalog.tsv`) stream cleanly
without loading into RAM.

Never deletes local files on `/data`.

Usage:
  python3 scripts/backfill-r2-data.py --uploads [--dry-run] [--verify]
  python3 scripts/backfill-r2-data.py --reference [--dry-run] [--verify]
  python3 scripts/backfill-r2-data.py --all [--dry-run] [--verify]
"""

from __future__ import annotations

import argparse
import mimetypes
import os
import sys
from pathlib import Path
from typing import Iterable, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.services import r2_storage  # noqa: E402

# Directories under `/data/tools` that contain host-specific Python venvs
# (symlinks + absolute paths) and should not be mirrored into object storage.
SKIP_DIR_NAMES = frozenset({
    "__pycache__",
    "preproc-venv",
    "yhaplo-venv",
    ".git",
})

# Transient staging files that belong only to an in-flight request/download.
SKIP_FILE_SUFFIXES = (".part", ".tmp", ".upload", ".rejected")
SKIP_FILE_PREFIXES = (".", "chunked_")
# Reference sidecar hashes/indices are always verified and generated locally
# from code-pinned REFERENCE_FASTA_SHA256 (HUD-508 security review).
SKIP_REFERENCE_NAMES = frozenset({
    "hg38.fa.bgz.sha256",
    "hg38.fa.bgz.fai",
    "hg38.fa.bgz.gzi",
})


def is_eligible_file(path: Path, rel_parts: tuple[str, ...], *, key_prefix: str = "") -> bool:
    """True if `path` should be synced to R2."""
    if not rel_parts:
        return False
    for part in rel_parts[:-1]:
        if part in SKIP_DIR_NAMES or part.startswith("."):
            return False
    name = rel_parts[-1]
    if key_prefix.strip("/") == "cache" and name in SKIP_REFERENCE_NAMES:
        return False
    if any(name.startswith(p) for p in SKIP_FILE_PREFIXES):
        return False
    if any(name.endswith(s) for s in SKIP_FILE_SUFFIXES):
        return False
    if path.is_symlink() or not path.is_file():
        return False
    return True


def collect_local_files(root: Path, key_prefix: str) -> list[tuple[Path, str, int]]:
    """Walk `root` (without following symlinks) and return `[(local_path, r2_key, size)]`."""
    if not root.is_dir():
        return []
    out: list[tuple[Path, str, int]] = []
    clean_prefix = key_prefix.strip("/")
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        # Prune skipped directories in-place so os.walk doesn't descend into venvs.
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIR_NAMES and not d.startswith(".")
        )
        base = Path(dirpath)
        for fname in sorted(filenames):
            p = base / fname
            try:
                rel_parts = p.relative_to(root).parts
            except ValueError:
                continue
            if not is_eligible_file(p, rel_parts, key_prefix=clean_prefix):
                continue
            try:
                size = p.stat().st_size
            except OSError:
                # Live prod files (e.g. expiring exports) may vanish mid-walk.
                continue
            key = f"{clean_prefix}/{'/'.join(rel_parts)}"
            out.append((p, key, size))
    return out


def sync_tree(
    local_root: Path,
    key_prefix: str,
    cfg: r2_storage.R2Config,
    *,
    dry_run: bool = False,
    verbose: bool = False,
) -> dict[str, int]:
    """Upload missing or size-mismatched files from `local_root` into `cfg.bucket`."""
    items = collect_local_files(local_root, key_prefix)
    stats = {"scanned": len(items), "skipped": 0, "uploaded": 0, "bytes_uploaded": 0, "errors": 0}
    if not items:
        print(f"[{cfg.bucket}/{key_prefix}] no files under {local_root}")
        return stats

    existing = {
        o["key"]: int(o["size"])
        for o in r2_storage.list_objects(f"{key_prefix.strip('/')}/", cfg=cfg)
    }
    print(f"[{cfg.bucket}/{key_prefix}] {len(items)} local files, {len(existing)} already in R2")

    for local_path, key, size in items:
        if existing.get(key) == size:
            stats["skipped"] += 1
            continue
        if dry_run:
            stats["uploaded"] += 1
            stats["bytes_uploaded"] += size
            if verbose:
                print(f"  DRY-RUN PUT {key} ({size:,} B)")
            continue
        ctype, _ = mimetypes.guess_type(str(local_path))
        ctype = ctype or "application/octet-stream"
        try:
            r2_storage.upload_file(key, local_path, content_type=ctype, cfg=cfg)
            stats["uploaded"] += 1
            stats["bytes_uploaded"] += size
            if verbose:
                print(f"  PUT {key} ({size / (1024 * 1024):.1f} MiB)")
        except Exception as e:  # noqa: BLE001
            stats["errors"] += 1
            print(f"  ERROR {key}: {type(e).__name__}: {e}", file=sys.stderr)
    return stats


def verify_tree(
    local_root: Path,
    key_prefix: str,
    cfg: r2_storage.R2Config,
) -> tuple[int, list[str]]:
    """Verify every eligible file under `local_root` exists in R2 with identical size."""
    items = collect_local_files(local_root, key_prefix)
    if not items:
        return 0, []
    existing = {
        o["key"]: int(o["size"])
        for o in r2_storage.list_objects(f"{key_prefix.strip('/')}/", cfg=cfg)
    }
    problems: list[str] = []
    verified = 0
    for _local_path, key, size in items:
        r2_size = existing.get(key)
        if r2_size is None:
            problems.append(f"missing: {key}")
        elif r2_size != size:
            problems.append(f"size mismatch: {key} (local={size}, r2={r2_size})")
        else:
            verified += 1
    return verified, problems


def _run_trees(
    trees: Iterable[tuple[Path, str]],
    cfg: Optional[r2_storage.R2Config],
    label: str,
    *,
    dry_run: bool,
    verify: bool,
    verbose: bool,
) -> int:
    if cfg is None:
        print(f"ERROR: R2 {label} bucket is not configured in environment", file=sys.stderr)
        return 2
    rc = 0
    for root, prefix in trees:
        stats = sync_tree(root, prefix, cfg, dry_run=dry_run, verbose=verbose)
        print(
            f"[{cfg.bucket}/{prefix}] scanned={stats['scanned']} "
            f"uploaded={stats['uploaded']} skipped={stats['skipped']} "
            f"bytes={stats['bytes_uploaded']:,} errors={stats['errors']}"
        )
        if stats["errors"]:
            rc = 1
        if verify and not dry_run:
            verified, problems = verify_tree(root, prefix, cfg)
            print(f"[{cfg.bucket}/{prefix}] verified={verified} problems={len(problems)}")
            for p in problems[:20]:
                print(f"  VERIFY FAIL: {p}", file=sys.stderr)
            if problems:
                rc = 1
    return rc


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Backfill /data uploads & reference caches into Cloudflare R2.")
    ap.add_argument("--data-dir", default="/data", help="Root data directory (default: /data)")
    ap.add_argument("--uploads", action="store_true", help="Sync uploads/, genome/, pgsc_results/ to autome-uploads")
    ap.add_argument("--reference", action="store_true", help="Sync cache/, tools/ to autome-reference")
    ap.add_argument("--all", action="store_true", help="Sync both uploads and reference buckets")
    ap.add_argument("--dry-run", action="store_true", help="Report what would be uploaded without writing")
    ap.add_argument("--verify", action="store_true", help="Verify all eligible local files match size in R2")
    ap.add_argument("--verbose", action="store_true", help="Print every uploaded key (avoid in shared logs for PII)")
    args = ap.parse_args(argv)

    if not (args.uploads or args.reference or args.all):
        ap.error("Specify --uploads, --reference, or --all")

    data_dir = Path(args.data_dir)
    rc = 0
    if args.uploads or args.all:
        upload_trees = [
            (data_dir / "uploads", "uploads"),
            (data_dir / "genome", "genome"),
            (data_dir / "pgsc_results", "pgsc_results"),
        ]
        rc |= _run_trees(
            upload_trees,
            r2_storage.load_uploads_config(),
            "uploads",
            dry_run=args.dry_run,
            verify=args.verify,
            verbose=args.verbose,
        )
    if args.reference or args.all:
        ref_trees = [
            (data_dir / "cache", "cache"),
            (data_dir / "tools", "tools"),
        ]
        rc |= _run_trees(
            ref_trees,
            r2_storage.load_reference_config(),
            "reference",
            dry_run=args.dry_run,
            verify=args.verify,
            verbose=args.verbose,
        )
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
