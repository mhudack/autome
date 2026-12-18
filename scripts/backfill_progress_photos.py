#!/usr/bin/env python3
"""Chronologically re-analyze existing progress photos with the BIA-free
continuity prompt.

Usage:

    python3 scripts/backfill_progress_photos.py --user-id 1

Photos are processed strictly oldest -> newest per user so each photo's
continuity context reflects only the newly independent prior photo estimates
and never prior BIA-anchored values. Logs contain counts and status only
(never body-fat numbers, markers, analysis text, or email addresses).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import backend.db_owner  # noqa: E402,F401  (the schema owner: before anything opens the pool)
from backend.database import get_db_context  # noqa: E402
from backend.routers import progress_photos as pp  # noqa: E402
from backend.services import db_context, image_guard, progress_photo_reader  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("backfill_progress_photos")


def _list_users_with_photos(user_id: int | None) -> list[int]:
    if user_id is not None:
        return [int(user_id)]
    with get_db_context() as conn:
        rows = conn.execute(
            "SELECT DISTINCT user_id FROM progress_photos ORDER BY user_id ASC"
        ).fetchall()
    return [int(r["user_id"]) for r in rows]


async def _backfill_user(user_id: int, *, dry_run: bool, limit: int | None) -> tuple[int, int, int]:
    """Re-analyze one user's progress photos oldest -> newest.
    Returns (updated, skipped, failed)."""
    with db_context.as_user(user_id):
        with get_db_context() as conn:
            rows = conn.execute(
                """
                SELECT id, photo_date, file_path
                FROM progress_photos
                WHERE user_id = ?
                ORDER BY photo_date ASC, id ASC
                """,
                (user_id,),
            ).fetchall()
    if limit is not None:
        rows = rows[:limit]

    total = len(rows)
    log.info("user %s: %d progress photo(s) queued (dry_run=%s)", user_id, total, dry_run)
    if dry_run or total == 0:
        return (0, total, 0)

    updated = skipped = failed = 0
    for idx, row in enumerate(rows, start=1):
        photo_id = int(row["id"])
        pdate = str(row["photo_date"])
        file_path = row["file_path"]
        try:
            raw = progress_photo_reader.read_inside_uploads(file_path)
            sniffed = pp._sniff_image_format(raw)
            if sniffed is None:
                log.warning("user %s [%d/%d] photo_id=%d: unreadable image header, skipping",
                            user_id, idx, total, photo_id)
                skipped += 1
                continue
            media_type = sniffed[1]
        except progress_photo_reader.PhotoError:
            log.warning("user %s [%d/%d] photo_id=%d: missing/unreadable file, skipping",
                        user_id, idx, total, photo_id)
            skipped += 1
            continue

        with db_context.as_user(user_id):
            with get_db_context() as conn:
                # Only use photos strictly before this one — which have already been
                # re-analyzed in this chronological pass (or had no prior photo).
                ctx = pp._estimation_context(
                    conn, user_id, before_date=pdate, exclude_photo_id=photo_id
                )
                prior_meta = pp._prior_reference_meta(
                    conn, user_id, before_date=pdate, exclude_photo_id=photo_id
                )
        prior_ref = pp._hydrate_prior_reference_photo(prior_meta)

        try:
            est = await pp._estimate_body_fat(
                raw,
                media_type,
                ctx,
                user_id=user_id,
                photo_date=pdate,
                prior_photo=prior_ref,
            )
        except image_guard.ImageRefused:
            log.warning("user %s [%d/%d] photo_id=%d: refused by image guard, skipping",
                        user_id, idx, total, photo_id)
            skipped += 1
            continue
        except Exception as e:  # noqa: BLE001
            log.error("user %s [%d/%d] photo_id=%d: unexpected error (%s)",
                      user_id, idx, total, photo_id, type(e).__name__)
            failed += 1
            continue

        if (
            est.get("error_kind")
            or est.get("analysis") == pp.UNREAD_ESTIMATE
            or est["low"] is None
            or est["high"] is None
        ):
            log.error("user %s [%d/%d] photo_id=%d: estimation failed (%s); preserving existing row",
                      user_id, idx, total, photo_id, est.get("error_kind") or "unparsed")
            failed += 1
            continue

        with db_context.as_user(user_id):
            with get_db_context() as conn:
                conn.execute(
                    """
                    UPDATE progress_photos
                    SET estimated_bf_pct = ?,
                        claude_analysis = ?,
                        bf_low = ?,
                        bf_high = ?,
                        markers = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (
                        est["midpoint"],
                        est["analysis"],
                        est["low"],
                        est["high"],
                        json.dumps(est["markers"]),
                        photo_id,
                        user_id,
                    ),
                )
                conn.commit()
        updated += 1
        log.info("user %s [%d/%d] photo_id=%d (%s): updated (prior_image=%s)",
                 user_id, idx, total, photo_id, pdate, bool(prior_ref))

    return (updated, skipped, failed)


async def _main() -> int:
    parser = argparse.ArgumentParser(description="Backfill progress photo estimates chronologically.")
    parser.add_argument("--user-id", type=int, default=None, help="Re-analyze a single user_id")
    parser.add_argument("--all-users", action="store_true", help="Re-analyze all users with progress photos")
    parser.add_argument("--dry-run", action="store_true", help="List counts without calling Claude or updating DB")
    parser.add_argument("--limit", type=int, default=None, help="Max photos per user (for testing)")
    args = parser.parse_args()

    if args.user_id is None and not args.all_users:
        parser.error("Specify --user-id <id> or --all-users")

    users = _list_users_with_photos(args.user_id)
    tot_u = tot_s = tot_f = 0
    for uid in users:
        u, s, f = await _backfill_user(uid, dry_run=args.dry_run, limit=args.limit)
        tot_u += u
        tot_s += s
        tot_f += f
    log.info("done: users=%d updated=%d skipped=%d failed=%d", len(users), tot_u, tot_s, tot_f)
    return 1 if tot_f else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
