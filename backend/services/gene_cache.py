"""Per-user gene → variant_count materialised cache.

Populated by migration 037 for existing data; refreshed by this module
whenever a user's variants or annotations change. Powers the wiki
[[gene:…]] suggest + resolve endpoints without re-doing the
variants ⨝ annotations ⨝ unnest join on every keystroke.
"""

from __future__ import annotations

import logging

from ..database import get_db_context
from .genome_sources import carries_alt_sql

# Only calls that carry the ALT count as a gene's variants: a `0/0` row (an
# array reports one at every assayed reference site) or a no-call is a
# genotype on record, not a variant (spec §2.2).
CARRIED = carries_alt_sql("v")

logger = logging.getLogger(__name__)


def refresh_user_gene_cache(user_id: str) -> int:
    """Rebuild user_gene_variants and user_gene_variant_counts for one user in
    a single pass over `variants` (HUD-529). Returns the number of (symbol)
    rows written. Idempotent — wipes the user's rows first so removed
    annotations / variants drop out of the cache.

    Safe to call from variant upload completion hooks and from manual
    refresh endpoints. Runs in a single transaction so concurrent reads
    see either the pre-refresh or post-refresh state, never a partial
    rebuild.
    """
    with get_db_context() as conn:
        conn.execute("SET LOCAL statement_timeout = '5min'")
        conn.execute(
            "DELETE FROM user_gene_variant_counts WHERE user_id = %s",
            (user_id,),
        )
        conn.execute(
            "DELETE FROM user_gene_variants WHERE user_id = %s",
            (user_id,),
        )
        # Single-pass writable CTE: materializes the carried variants JOIN
        # (SNPedia + ClinVar) once, writes the per-gene variant map to
        # `user_gene_variants`, and aggregates `user_gene_variant_counts`
        # (preserving per-gene `MAX(magnitude)` semantics) from that same CTE.
        cursor = conn.execute(
            f"""
            WITH raw_hits AS MATERIALIZED (
                SELECT symbol, variant_id, rsid, magnitude
                FROM (
                    SELECT trim(unnest(string_to_array(s.gene, ','))) AS symbol,
                           v.id AS variant_id,
                           v.rsid,
                           s.magnitude
                    FROM variants v
                    JOIN snpedia_annotations s ON v.rsid = s.rsid
                    WHERE v.user_id = %s AND {CARRIED}
                      AND s.gene IS NOT NULL AND s.gene <> ''
                    UNION ALL
                    SELECT c.gene_symbol AS symbol,
                           v.id AS variant_id,
                           v.rsid,
                           NULL::real AS magnitude
                    FROM variants v
                    JOIN clinvar_annotations c
                      ON v.chrom = c.chrom AND v.pos = c.pos
                     AND v.ref = c.ref AND v.alt = c.alt
                    WHERE v.user_id = %s AND {CARRIED}
                      AND c.gene_symbol IS NOT NULL AND c.gene_symbol <> ''
                ) u
                WHERE symbol IS NOT NULL AND symbol <> ''
            ),
            ins_variants AS (
                INSERT INTO user_gene_variants (user_id, symbol, variant_id, rsid)
                SELECT DISTINCT %s, symbol, variant_id, rsid
                FROM raw_hits
                ON CONFLICT (user_id, symbol, variant_id) DO NOTHING
            )
            INSERT INTO user_gene_variant_counts
                (user_id, symbol, variant_count, max_magnitude, refreshed_at)
            SELECT %s, symbol,
                   COUNT(DISTINCT variant_id) AS variant_count,
                   MAX(magnitude) AS max_magnitude,
                   NOW() AS refreshed_at
            FROM raw_hits
            GROUP BY symbol
            RETURNING 1
            """,
            (user_id, user_id, user_id, user_id),
        )
        n = sum(1 for _ in cursor.fetchall())
        conn.commit()
    logger.info("gene cache: refreshed %d symbols for %s", n, user_id)
    return n
