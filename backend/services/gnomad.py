"""gnomAD population frequencies, via cached GraphQL lookups.

The design constraint is the box, not the API: gnomAD's sites files run tens
of GB per chromosome and the volume has single-digit GB free, so bulk import
is out. Instead every lookup lands in `gnomad_frequencies` (m073) — including
misses, as found=FALSE — so any given variant costs the public API at most one
request ever. The seeder (pipeline CLI `import-gnomad`) warms the cache for
the variants the app actually displays; everything else fills on view.

Requests go at one per second with backoff. gnomAD's API is a shared academic
resource; being a polite client matters more than being a fast one.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

GNOMAD_API = "https://gnomad.broadinstitute.org/api"
DATASET = "gnomad_r4"

_QUERY = """
query ($variantId: String!, $dataset: DatasetId!) {
  variant(variantId: $variantId, dataset: $dataset) {
    variant_id
    rsids
    joint {
      ac
      an
      homozygote_count
      populations { id ac an }
    }
  }
}
"""


def _variant_id(chrom: str, pos: int, ref: str, alt: str) -> str:
    """gnomAD's variant id format: '7-140753336-A-T', no 'chr' prefix."""
    return f"{chrom.removeprefix('chr')}-{pos}-{ref}-{alt}"


def fetch_from_api(chrom: str, pos: int, ref: str, alt: str,
                   timeout: float = 15.0) -> Optional[dict[str, Any]]:
    """One live API lookup. Returns the parsed frequency dict, or None when
    gnomAD doesn't have the variant (which is itself an answer: too rare or
    not called there). Raises on transport errors so callers can retry."""
    resp = httpx.post(
        GNOMAD_API,
        json={"query": _QUERY,
              "variables": {"variantId": _variant_id(chrom, pos, ref, alt),
                            "dataset": DATASET}},
        timeout=timeout,
    )
    resp.raise_for_status()
    payload = resp.json()

    variant = (payload.get("data") or {}).get("variant")
    # "Variant not found" comes back as a GraphQL error, not a transport error.
    if variant is None:
        return None

    joint = variant.get("joint") or {}
    ac, an = joint.get("ac"), joint.get("an")
    af = (ac / an) if ac is not None and an else None

    # grpmax: the highest-frequency genetic ancestry group, excluding the
    # small bottlenecked groups gnomAD itself excludes from popmax.
    popmax_af, popmax_pop = None, None
    for p in joint.get("populations") or []:
        if p["id"] in ("asj", "fin", "oth", "ami", "remaining") or not p.get("an"):
            continue
        paf = p["ac"] / p["an"]
        if popmax_af is None or paf > popmax_af:
            popmax_af, popmax_pop = paf, p["id"]

    return {
        "af": af,
        "ac": ac,
        "an": an,
        "nhomalt": joint.get("homozygote_count"),
        "popmax_af": popmax_af,
        "popmax_pop": popmax_pop,
    }


def get_frequency(conn, chrom: str, pos: int, ref: str, alt: str,
                  rsid: Optional[str] = None,
                  allow_fetch: bool = True) -> Optional[dict[str, Any]]:
    """Cache-through lookup. Returns a frequency dict with a `found` flag, or
    None when allow_fetch is False and the cache is cold."""
    row = conn.execute(
        "SELECT found, af, ac, an, nhomalt, popmax_af, popmax_pop "
        "FROM gnomad_frequencies WHERE chrom = ? AND pos = ? AND ref = ? AND alt = ?",
        [chrom, pos, ref, alt]).fetchone()
    if row:
        return dict(row)
    if not allow_fetch:
        return None

    try:
        result = fetch_from_api(chrom, pos, ref, alt)
    except Exception as e:
        logger.warning("gnomAD fetch failed for %s:%s %s>%s: %s", chrom, pos, ref, alt, e)
        return None  # transient: don't cache, try again next view

    found = result is not None
    result = result or {}
    conn.execute("""
        INSERT INTO gnomad_frequencies
            (rsid, chrom, pos, ref, alt, found, af, ac, an, nhomalt,
             popmax_af, popmax_pop)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (chrom, pos, ref, alt) DO NOTHING
    """, [rsid, chrom, pos, ref, alt, found,
          result.get("af"), result.get("ac"), result.get("an"),
          result.get("nhomalt"), result.get("popmax_af"), result.get("popmax_pop")])
    conn.commit()
    return {"found": found, **result} if found else {"found": False}


def seed_cache(conn, user_id: str, rate_limit_s: float = 4.0,
               log=print) -> dict[str, int]:
    """Warm the cache for every variant the app actually displays: ClinVar
    pathogenic, SNPedia mag >= 2, PharmGKB 1A-2B, ClinGen. Skips whatever is
    already cached, so re-running is cheap and resumable. Only calls that
    carry the ALT: a reference call (an array's `0/0` has alt `.`) names no
    variant to look up."""
    targets: dict[tuple, Optional[str]] = {}

    from .genome_views import own_clinvar
    for row in conn.execute(f"""
        SELECT DISTINCT v.chrom, v.pos, v.ref, v.alt, v.rsid
        FROM {own_clinvar().replace(' AS user_clinvar_variants', '')} u
        JOIN variants v ON v.id = u.variant_id
        WHERE u.user_id = ?
          AND u.clinical_significance IN
              ('Pathogenic', 'Likely pathogenic', 'Pathogenic/Likely pathogenic')
    """, [user_id]):
        targets[(row["chrom"], row["pos"], row["ref"], row["alt"])] = row["rsid"]

    for row in conn.execute("""
        SELECT DISTINCT v.chrom, v.pos, v.ref, v.alt, v.rsid
        FROM variants v
        JOIN snpedia_annotations s ON v.rsid = s.rsid
        WHERE v.user_id = ? AND s.magnitude >= 2.0
          AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
    """, [user_id]):
        targets[(row["chrom"], row["pos"], row["ref"], row["alt"])] = row["rsid"]

    for join, cond in (
        ("JOIN pharmgkb_annotations p ON v.rsid = p.rsid",
         "p.evidence_level IN ('1A','1B','2A','2B')"),
        ("JOIN clingen_variants cg ON v.rsid = cg.rsid", "TRUE"),
    ):
        for row in conn.execute(f"""
            SELECT DISTINCT v.chrom, v.pos, v.ref, v.alt, v.rsid
            FROM variants v {join}
            WHERE v.user_id = ? AND {cond}
              AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
        """, [user_id]):
            targets[(row["chrom"], row["pos"], row["ref"], row["alt"])] = row["rsid"]

    cached = {
        (r["chrom"], r["pos"], r["ref"], r["alt"])
        for r in conn.execute("SELECT chrom, pos, ref, alt FROM gnomad_frequencies")
    }
    todo = [(k, v) for k, v in targets.items() if k not in cached]
    log(f"gnomAD seed: {len(targets)} display variants, {len(todo)} not yet cached")

    stats = {"fetched": 0, "found": 0, "errors": 0}
    for (chrom, pos, ref, alt), rsid in todo:
        try:
            result = get_frequency(conn, chrom, pos, ref, alt, rsid=rsid)
            stats["fetched"] += 1
            if result and result.get("found"):
                stats["found"] += 1
        except Exception as e:
            stats["errors"] += 1
            log(f"  error at {chrom}:{pos}: {e}")
        if stats["fetched"] % 100 == 0 and stats["fetched"]:
            log(f"  {stats['fetched']}/{len(todo)} fetched, {stats['found']} found")
        time.sleep(rate_limit_s)

    log(f"gnomAD seed done: {stats}")
    return stats


def cached_grpmax_af(conn, chrom: str, pos: int, ref: str, alt: str,
                     fallback: Optional[float] = None) -> Optional[float]:
    """The grpmax AF the call-quality rules read (HUD-322), from the cache
    only, never the API: the cached popmax_af; 0.0 for a variant gnomAD
    does not have (found = FALSE); else `fallback` (ClinVar's own max AF),
    else None, which the rules read as "no population frequency on record"."""
    try:
        row = get_frequency(conn, chrom, pos, ref, alt, allow_fetch=False)
    except Exception:  # noqa: BLE001 — a missing cache table is "not on record"
        row = None
    if row:
        if not row.get("found"):
            return 0.0
        if row.get("popmax_af") is not None:
            return float(row["popmax_af"])
        if row.get("af") is not None:
            return float(row["af"])
    return fallback

