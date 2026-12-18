#!/usr/bin/env python3
"""Backfill and locally cache supplement product images.

For each unarchived supplement_definitions row whose image_url is missing or
still points at an external http(s) URL:
  1. If image_url is an external URL that currently downloads as a valid image,
     cache those bytes locally.
  2. Otherwise, if info_url is set, fetch the product page (JSON-LD -> og:image
     -> twitter:image) and cache the downloaded product image locally.

Updates `supplement_definitions.image_url` to `/api/supplements/<id>/image/<hash>.<ext>`.

Usage:
  .venv/bin/python scripts/cache-supplement-images.py [--dry-run] [--user-id N]
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import backend.db_owner  # noqa: F401, E402
from backend.database import get_db_context  # noqa: E402
from backend.services import supplement_images as SI  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Report actions without writing files or DB")
    parser.add_argument("--user-id", type=int, default=None, help="Limit to one user_id")
    parser.add_argument("--force", action="store_true", help="Re-fetch even if already cached locally")
    args = parser.parse_args()

    where = "WHERE d.archived_at IS NULL"
    params: list = []
    if args.user_id is not None:
        where += " AND d.user_id = %s"
        params.append(args.user_id)

    with get_db_context() as conn:
        rows = conn.execute(
            f"""
            SELECT d.id, d.user_id, u.email, d.name, d.info_url, d.image_url
            FROM supplement_definitions d
            JOIN users u ON u.id = d.user_id
            {where}
            ORDER BY d.user_id, d.id
            """,
            params,
        ).fetchall()

        ok = skipped = failed = 0
        for r in rows:
            sid = r["id"]
            uid = r["user_id"]
            email = r["email"]
            name = r["name"]
            info_url = r["info_url"]
            img_url = r["image_url"] or ""

            if img_url.startswith(f"/api/supplements/{sid}/image/") and not args.force:
                filename = img_url.rsplit("/", 1)[-1]
                if SI.resolve_cached_file(email, filename):
                    skipped += 1
                    continue

            if args.dry_run:
                print(f"[dry-run] id={sid} user={uid} {name!r}: img={img_url!r} info={info_url!r}")
                continue

            cached = None
            # Prefer existing direct image URL if it is not an expiring Next.js
            # opengraph-image route; otherwise fetch fresh from info_url.
            tried_img_directly = False
            if img_url.startswith(("http://", "https://")) and "opengraph-image-" not in img_url:
                tried_img_directly = True
                cached = SI.download_and_cache_image(email, sid, img_url)
            if not cached and info_url:
                cached = SI.fetch_and_cache_from_url(email, sid, info_url)
            if not cached and not tried_img_directly and img_url.startswith(("http://", "https://")):
                cached = SI.download_and_cache_image(email, sid, img_url)

            if cached:
                conn.execute(
                    "UPDATE supplement_definitions SET image_url = %s, updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = %s AND user_id = %s",
                    (cached, sid, uid),
                )
                conn.commit()
                print(f"cached  id={sid:3d} {name!r} -> {cached}")
                ok += 1
            else:
                print(f"MISSING id={sid:3d} {name!r} (info={info_url!r})")
                failed += 1

        print(f"\nDone: cached={ok}, already_cached={skipped}, missing={failed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
