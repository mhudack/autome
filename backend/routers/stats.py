"""Statistics API endpoints.

One definition of each count, shared by the dashboard and the overview: a
count is of the person's *variants* (COUNT(DISTINCT v.id)), never of
annotation rows, so the two pages agree. SNPedia repute and magnitude are
read from user_allele_matches — the genotype page's values for the genotype
carried — rather than the rsID-level columns, which describe some other
genotype (audit H6).
"""

import logging
import sqlite3
import time
from typing import List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..database import get_db, get_query_stats, clear_query_stats
from ..models.stats import (
    StatsOverview,
    ChromosomeDistribution,
    ChromosomeCount,
    ReputeDistribution,
)
from ..auth.dependencies import require_auth, require_operator, User
from ..services.genome_sources import carries_alt_sql
from ..services.clinvar_rules import REPORTABLE_SQL as REPORTABLE
from ..services.genome_views import own_clinvar

router = APIRouter()
logger = logging.getLogger(__name__)

# Simple in-memory cache for dashboard stats (DNA data rarely changes)
_dashboard_stats_cache: dict = {}
CACHE_TTL_SECONDS = 300  # 5 minutes

# Words that mark a SNPedia summary as a physical-trait page. Passed as bound
# parameters: written inline as LIKE '%skin%', the connection wrapper read
# the `%s` inside as a placeholder and the count was 0 for every user.
TRAIT_KEYWORDS = [
    'hair', 'eye', 'skin', 'freckle', 'earwax', 'bitter', 'caffeine',
    'alcohol', 'lactose', 'muscle', 'sleep', 'height', 'taste', 'smell',
    'color', 'curly', 'straight', 'bald', 'asparagus', 'cilantro'
]


class DashboardStats(BaseModel):
    """Lightweight stats for dashboard - only what's displayed."""
    total_variants: int = 0
    annotated_variants: int = 0
    good_repute_count: int = 0
    bad_repute_count: int = 0
    clinvar_variants: int = 0
    pathogenic_count: int = 0
    likely_pathogenic_count: int = 0
    pharmgkb_variants: int = 0


# Every count of "variants" counts calls that carry the ALT: a `0/0` row or a
# no-call is a genotype on record, not a variant (spec §2.2). Pathogenic
# counts leave out unconfirmed chip calls (§4.6).
CARRIED = carries_alt_sql("v")

# The one query behind both pages. Every subquery counts variants.
# Keep them as separate subqueries: folding them into shared CTEs (HUD-526)
# made the quality-gated query about 10x slower than the ungated one, which
# test_bundle_depth_pg.py measures and fails on (HUD-542).
def _core_counts_sql(gv: str = "", gc: str = "") -> str:
    """`gv` / `gc`: the APOE gate on a variants alias `v` / on
    user_clinvar_variants, while APOE is not shown (HUD-66)."""
    return f"""
    SELECT
        (SELECT COUNT(*) FROM variants v WHERE v.user_id = ? AND {CARRIED}{gv}) AS total_variants,
        (SELECT COUNT(*) FROM variants v WHERE v.user_id = ? AND {CARRIED} AND v.rsid IS NOT NULL{gv}) AS variants_with_rsid,
        (SELECT COUNT(DISTINCT v.id) FROM variants v
         JOIN snpedia_annotations s ON s.rsid = v.rsid
         WHERE v.user_id = ? AND {CARRIED}{gv}) AS annotated_variants,
        (SELECT COUNT(DISTINCT m.variant_id) FROM user_allele_matches m
         JOIN variants v ON v.id = m.variant_id AND {CARRIED}
         WHERE m.user_id = ? AND m.source = 'snpedia' AND m.magnitude >= 3{gv}) AS high_importance_count,
        (SELECT COUNT(DISTINCT m.variant_id) FROM user_allele_matches m
         JOIN variants v ON v.id = m.variant_id AND {CARRIED}
         WHERE m.user_id = ? AND m.source = 'snpedia' AND m.repute = 'good'{gv}) AS good_repute_count,
        (SELECT COUNT(DISTINCT m.variant_id) FROM user_allele_matches m
         JOIN variants v ON v.id = m.variant_id AND {CARRIED}
         WHERE m.user_id = ? AND m.source = 'snpedia' AND m.repute = 'bad'{gv}) AS bad_repute_count,
        -- ClinVar on the exact allele (m124): an rsID names a position,
        -- and counting on it credited alleles the person does not carry.
        -- Pathogenic counts require assertion criteria (one star or more).
        (SELECT COUNT(DISTINCT variant_id) FROM {own_clinvar()}
         WHERE user_id = ?{gc}) AS clinvar_variants,
        (SELECT COUNT(DISTINCT variant_id) FROM {own_clinvar()}
         WHERE user_id = ?{gc} AND review_stars >= 1 AND {REPORTABLE}
           AND (clinical_significance = 'Pathogenic'
                OR clinical_significance LIKE 'Pathogenic/%%'
                OR clinical_significance LIKE 'Pathogenic;%%')) AS pathogenic_count,
        (SELECT COUNT(DISTINCT variant_id) FROM {own_clinvar()}
         WHERE user_id = ?{gc} AND review_stars >= 1 AND {REPORTABLE}
           AND clinical_significance LIKE '%%Likely pathogenic%%'
           AND clinical_significance NOT LIKE '%%Conflicting%%') AS likely_pathogenic_count,
        (SELECT COUNT(DISTINCT v.id) FROM variants v
         JOIN pharmgkb_annotations p ON p.rsid = v.rsid
         WHERE v.user_id = ? AND {CARRIED}{gv}) AS pharmgkb_variants
"""


def _core_counts(conn, user_id) -> dict:
    from ..services import disclosure as DISC
    sql = _core_counts_sql()   # at call time: the views it names depend on the role
    if DISC.apoe_hidden(conn, user_id):
        sql = _core_counts_sql(f" AND {DISC.variant_sites_sql('v')}",
                               f" AND {DISC.exclude_sites_sql()} AND NOT {DISC.gene_sql('gene_symbol')}")
    row = conn.execute(sql, (user_id,) * sql.count("?")).fetchone()
    return {k: (row[k] or 0) for k in row.keys()}


@router.get("/dashboard", response_model=DashboardStats)
def get_dashboard_stats(
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get lightweight stats for dashboard - one query, cached."""
    from ..services.disclosure import apoe_hidden
    cache_key = f"{user.email}{':apoe_hidden' if apoe_hidden(conn, user.user_id) else ''}"
    now = time.time()

    if cache_key in _dashboard_stats_cache:
        cached, timestamp = _dashboard_stats_cache[cache_key]
        if now - timestamp < CACHE_TTL_SECONDS:
            return cached

    counts = _core_counts(conn, user.user_id)
    result = DashboardStats(**{k: counts[k] for k in DashboardStats.model_fields})
    _dashboard_stats_cache[cache_key] = (result, now)
    return result


@router.get("/overview", response_model=StatsOverview)
def get_overview(
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get summary statistics."""
    stats = {k: 0 for k in StatsOverview.model_fields}
    try:
        stats.update(_core_counts(conn, user.user_id))
    except Exception:
        logger.exception("stats overview: core counts failed for user %s", user.user_id)

    # Trait statistics — the keyword patterns are bound parameters.
    try:
        like_conditions = " OR ".join(["s.summary LIKE ?" for _ in TRAIT_KEYWORDS])
        cursor = conn.execute(f"""
            SELECT COUNT(DISTINCT v.id) as count
            FROM variants v
            INNER JOIN snpedia_annotations s ON v.rsid = s.rsid
            WHERE v.user_id = ? AND {CARRIED} AND ({like_conditions})
        """, [user.user_id] + [f"%{kw}%" for kw in TRAIT_KEYWORDS])
        stats['trait_variants'] = cursor.fetchone()['count']
    except Exception:
        logger.exception("stats overview: trait count failed for user %s", user.user_id)

    # PharmGKB: distinct drugs with an annotation at a carried rsID.
    try:
        cursor = conn.execute(f"""
            SELECT COUNT(DISTINCT p.drug) as count
            FROM variants v
            INNER JOIN pharmgkb_annotations p ON v.rsid = p.rsid
            WHERE v.user_id = ? AND {CARRIED}
        """, (user.user_id,))
        stats['unique_drugs'] = cursor.fetchone()['count']
    except Exception:
        logger.exception("stats overview: drug count failed for user %s", user.user_id)

    # GWAS Catalog statistics (single scan for both distinct counts)
    try:
        gwas_row = conn.execute(f"""
            SELECT COUNT(DISTINCT v.id) AS gwas_variants,
                   COUNT(DISTINCT g.trait) AS unique_traits
            FROM variants v
            INNER JOIN gwas_associations g ON v.rsid = g.rsid
            WHERE v.user_id = ? AND {CARRIED}
        """, (user.user_id,)).fetchone()
        stats['gwas_variants'] = gwas_row['gwas_variants'] or 0
        stats['unique_traits'] = gwas_row['unique_traits'] or 0
    except Exception:
        logger.exception("stats overview: GWAS counts failed for user %s", user.user_id)

    return StatsOverview(**stats)


@router.get("/chromosomes", response_model=ChromosomeDistribution)
def get_chromosome_distribution(
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get variant distribution by chromosome."""
    from ..services import disclosure as DISC
    gv = f" AND {DISC.variant_sites_sql('v')}" if DISC.apoe_hidden(conn, user.user_id) else ""
    query = f"""
        SELECT
            v.chrom,
            COUNT(*) as total,
            COUNT(DISTINCT CASE WHEN s.rsid IS NOT NULL THEN v.id END) as annotated
        FROM variants v
        LEFT JOIN snpedia_annotations s ON v.rsid = s.rsid
        WHERE v.user_id = ? AND {CARRIED}{gv}
        GROUP BY v.chrom
        ORDER BY
            CASE
                WHEN v.chrom LIKE 'chr%' THEN
                    CASE
                        WHEN SUBSTR(v.chrom, 4) ~ '^[0-9]+$'
                        THEN CAST(SUBSTR(v.chrom, 4) AS INTEGER)
                        ELSE 100
                    END
                ELSE 200
            END
    """

    cursor = conn.execute(query, (user.user_id,))
    chromosomes = [
        ChromosomeCount(
            chromosome=row['chrom'],
            count=row['total'],
            annotated=row['annotated'],
        )
        for row in cursor
    ]

    return ChromosomeDistribution(chromosomes=chromosomes)


@router.get("/repute", response_model=ReputeDistribution)
def get_repute_distribution(
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Distribution of the person's SNPedia-annotated variants by the repute
    of the genotype carried. `unknown` is the annotated variants whose
    genotype page has no repute or has not been fetched. APOE's sites are
    left out while it is not shown (HUD-66)."""
    from ..services import disclosure as DISC
    gv = f" AND {DISC.variant_sites_sql('v')}" if DISC.apoe_hidden(conn, user.user_id) else ""
    cursor = conn.execute(f"""
        SELECT m.repute, COUNT(DISTINCT m.variant_id) as count
        FROM user_allele_matches m
        JOIN variants v ON v.id = m.variant_id AND {CARRIED}
        WHERE m.user_id = ? AND m.source = 'snpedia' AND m.repute IN ('good', 'bad', 'neutral'){gv}
        GROUP BY m.repute
    """, (user.user_id,))
    counts = {row['repute']: row['count'] for row in cursor}
    annotated = conn.execute(f"""
        SELECT COUNT(DISTINCT v.id) as count
        FROM variants v
        JOIN snpedia_annotations s ON s.rsid = v.rsid
        WHERE v.user_id = ? AND {CARRIED}{gv}
    """, (user.user_id,)).fetchone()['count'] or 0
    known = sum(counts.values())

    return ReputeDistribution(
        good=counts.get('good', 0),
        bad=counts.get('bad', 0),
        neutral=counts.get('neutral', 0),
        unknown=max(0, annotated - known),
    )


@router.get("/processing")
def get_processing_status(
    user: User = Depends(require_operator),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get processing pipeline status."""
    cursor = conn.execute("""
        SELECT task_name, status, progress_current, progress_total,
               started_at, completed_at
        FROM processing_status
    """)

    tasks = []
    for row in cursor:
        progress_pct = 0
        if row['progress_total'] and row['progress_total'] > 0:
            progress_pct = round(100 * row['progress_current'] / row['progress_total'], 1)

        tasks.append({
            'task': row['task_name'],
            'status': row['status'],
            'current': row['progress_current'],
            'total': row['progress_total'],
            'percent': progress_pct,
            'started_at': row['started_at'],
            'completed_at': row['completed_at'],
        })

    return {'tasks': tasks}


@router.get("/query-timing")
async def get_query_timing(
    user: User = Depends(require_operator),
    clear: bool = False,
):
    """Get query timing statistics for performance analysis.

    Returns timing data grouped by module, sorted by total time.
    Set clear=true to reset stats after reading.
    """
    stats = get_query_stats()

    # Aggregate by module
    module_stats = {}
    all_queries = []

    for module, queries in stats.items():
        total_time = sum(q[1] for q in queries)
        query_count = len(queries)
        avg_time = total_time / query_count if query_count > 0 else 0

        module_stats[module] = {
            "total_time_ms": round(total_time, 2),
            "query_count": query_count,
            "avg_time_ms": round(avg_time, 2),
        }

        # Collect all queries for top-10 slowest
        for query_preview, duration_ms in queries:
            all_queries.append({
                "module": module,
                "query": query_preview,
                "duration_ms": round(duration_ms, 2),
            })

    # Sort modules by total time descending
    sorted_modules = sorted(
        module_stats.items(),
        key=lambda x: x[1]["total_time_ms"],
        reverse=True
    )

    # Get top 10 slowest individual queries
    top_10_slowest = sorted(all_queries, key=lambda x: x["duration_ms"], reverse=True)[:10]

    if clear:
        clear_query_stats()

    return {
        "modules_by_total_time": [
            {"module": m, **s} for m, s in sorted_modules
        ],
        "top_10_slowest_queries": top_10_slowest,
        "total_queries": len(all_queries),
        "total_time_ms": round(sum(q["duration_ms"] for q in all_queries), 2),
    }
