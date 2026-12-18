"""SNPedia on the right strand, and the genotype page that is actually yours.

Two stages, both idempotent and cache-first:

  1. `backfill_orientation()` — every snpedia_annotations row gets the
     page's StabilizedOrientation, ReferenceAllele and genotype list,
     parsed from the local page cache (pages not cached are fetched in
     batches of 50). A page with no orientation field is recorded as
     `unknown` so it is not re-read on every run; a page that could not
     be fetched stays NULL and is retried.

  2. `fetch_user_genotype_pages(user_id)` — for each variant the person
     carries at a SNPedia rsID with a known orientation, the genotype
     page named on the page's own strand (`Rs1042838(G;T)` for a
     forward (C;A) call on a minus page; `Rs1050828(T;T)` for a man's
     hemizygous T) is fetched and stored in genotype_annotations. A miss
     is recorded with `checked_at` and looked for again after 30 days.

The genotype page's values stay in genotype_annotations. They used to be
copied onto the rsID-level snpedia_annotations row as well, so that
consumers still joining on rsID read something about the person's
genotype — which is exactly what made that row about one person's
genotype for everyone. user_allele_matches is where a person's values
live now.
"""

from __future__ import annotations

import json
import time
from typing import Callable

from backend.services.alleles import genotype_string, letter_alleles

Log = Callable[[str], None]
BATCH = 50
RECHECK_DAYS = 30


def backfill_orientation(log: Log = print, fetch_missing: bool = True) -> dict:
    from .snpedia_client import SNPediaClient
    from backend.database import get_db_context

    client = SNPediaClient(rate_limit=0.2)
    with get_db_context() as conn:
        todo = [r["rsid"] for r in conn.execute(
            "SELECT rsid FROM snpedia_annotations WHERE orientation IS NULL ORDER BY rsid")]
    log(f"orientation missing for {len(todo):,} SNPedia rows")
    updated = 0
    unknown = 0
    unfetched = 0
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        cached = client._get_cached_pages(batch)
        pages = dict(cached)
        missing = [r for r in batch if r.lower() not in pages]
        if missing and fetch_missing:
            pages.update({k.lower(): v for k, v in client.get_snp_pages_batch(missing).items()})
        rows = []
        for rsid in batch:
            content = pages.get(rsid.lower())
            if not content:
                unfetched += 1
                continue
            p = client.parse_snp_page(content)
            orientation = p.get("orientation")
            if not orientation:
                unknown += 1
                orientation = "unknown"
            rows.append((orientation, p.get("reference_allele"),
                         json.dumps(p.get("genotypes") or []), rsid))
        if rows:
            with get_db_context() as conn:
                conn.executemany(
                    "UPDATE snpedia_annotations SET orientation = ?, reference_allele = ?, genotypes = ? WHERE rsid = ?",
                    rows)
                conn.commit()
            updated += len(rows)
        if (i // BATCH) % 40 == 0:
            log(f"  orientation: {min(i + BATCH, len(todo)):,}/{len(todo):,}")
    result = {"updated": updated, "no_orientation": unknown, "page_unavailable": unfetched}
    log(f"orientation backfill: {result}")
    return result


def _wanted_pages(conn, user_id: int) -> list[tuple[str, str]]:
    """(rsid, page genotype) for every SNPedia rsID the person carries at
    a page with a known strand. A haploid call names the doubled page.

    At a multi-allelic site stored one row per ALT the call is read from
    every row there (HUD-323), as user_allele_matches reads it, so the
    page fetched is the one the match table will look up."""
    from backend.services.allele_matches import site_call, split_sites

    sites = split_sites(conn, int(user_id))
    wanted: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for r in conn.execute("""
        SELECT v.id AS variant_id, v.rsid, v.chrom, v.pos, v.genotype, v.ref, v.alt, s.orientation
        FROM variants v JOIN snpedia_annotations s ON s.rsid = v.rsid
        WHERE v.user_id = ? AND s.orientation IN ('plus', 'minus')
          AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
    """, (int(user_id),)):
        site, _ = site_call(sites, r["variant_id"], r["chrom"], r["pos"], r["ref"], r["alt"], r["genotype"])
        letters = letter_alleles(site[2], site[0], site[1]) if site else None
        if not letters or len(letters) not in (1, 2) or any(a not in "ACGT" or len(a) != 1 for a in letters):
            continue
        page = (r["rsid"], genotype_string(letters, r["orientation"], diploid=True))
        if page not in seen:
            seen.add(page)
            wanted.append(page)
    return wanted


def fetch_user_genotype_pages(user_id: int, log: Log = print, limit: int | None = None) -> dict:
    from .snpedia_client import SNPediaClient
    from backend.database import get_db_context

    client = SNPediaClient(rate_limit=0.2)
    started = time.time()
    with get_db_context() as conn:
        wanted = _wanted_pages(conn, user_id)
        # A page we hold, or a miss checked within the window, is not refetched.
        have = {(g["rsid"], g["genotype"]) for g in conn.execute(f"""
            SELECT rsid, genotype FROM genotype_annotations
            WHERE magnitude IS NOT NULL OR repute IS NOT NULL OR summary IS NOT NULL
               OR (checked_at IS NOT NULL AND checked_at > NOW() - INTERVAL '{RECHECK_DAYS} days')
        """)}
    todo = [w for w in wanted if w not in have]
    if limit:
        todo = todo[:limit]
    log(f"genotype pages: {len(wanted):,} wanted, {len(todo):,} to fetch")

    fetched = 0
    empty = 0
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        titles = [f"{rsid.capitalize()}{geno}" for rsid, geno in batch]
        pages = client.fetch_genotype_pages_batch(titles)   # title.lower() → parsed dict
        rows = []
        for (rsid, geno), title in zip(batch, titles):
            data = pages.get(title.lower())
            if data is None:
                empty += 1
                # Record the miss, dated, so the next run within the window
                # does not refetch it and the one after the window does.
                rows.append((rsid, geno, None, None, None))
                continue
            rows.append((rsid, geno, data.get("magnitude"), data.get("repute"), data.get("summary")))
            fetched += 1
        with get_db_context() as conn:
            conn.executemany("""
                INSERT INTO genotype_annotations (rsid, genotype, magnitude, repute, summary, checked_at)
                VALUES (?, ?, ?, ?, ?, NOW())
                ON CONFLICT (rsid, genotype) DO UPDATE SET
                    magnitude = EXCLUDED.magnitude, repute = EXCLUDED.repute, summary = EXCLUDED.summary,
                    checked_at = NOW()
            """, rows)
            conn.commit()
        if (i // BATCH) % 20 == 0:
            log(f"  genotype pages: {min(i + BATCH, len(todo)):,}/{len(todo):,}")

    result = {"wanted": len(wanted), "fetched": fetched, "missing_pages": empty,
              "seconds": round(time.time() - started)}
    log(f"genotype pages: {result}")
    return result
