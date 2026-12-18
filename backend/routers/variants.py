"""Variant API endpoints.

SNPedia magnitude and repute come from user_allele_matches — the genotype
page's values for the genotype carried — and are NULL when that page has
not been fetched. The rsID-level columns on snpedia_annotations describe
some other genotype and are never substituted (audit H6); every row says
which case it is in `magnitude_source`.

The old "DNA summary" generator (dna_summary_cache, /summary,
/summary/status, /summary/regenerate) is gone: it joined ClinGen on rsID
alone, read the rsID-level magnitude, called a 0.02 SD beta a large
protective effect, and was superseded by the insights pipeline
(backend/services/dna_insights.py). The table stays for the migration
chain; nothing reads it.
"""

import json
import logging
import math
import time
from typing import Optional, List
from fastapi import APIRouter, Query, HTTPException, Depends
import sqlite3

from ..database import get_db
from ..models.variant import CitedInsight, Variant, VariantDetail, VariantListResponse, PharmGKBAnnotation, GWASAnnotation
from ..auth.dependencies import require_auth, User
from ..services.gwas_effect import dosage_phrase, effect_phrase
from ..services.evidence_tiers import tier_clinvar, tier_gwas, tier_pharmgkb, tier_snpedia
from ..services.genome_sources import carries_alt_sql
from ..services.clinvar_rules import ARRAY_ROW_LABEL, confirmation_of, reportable_sql
from ..services import disclosure as DISC

# Lists of "variants" hold calls that carry the ALT. A `0/0` row (an array
# reports one at every assayed reference site; some VCFs carry them too) or a
# no-call is a genotype on record and is shown as such on its detail page,
# never listed or counted as a variant (spec §2.2).
CARRIED = carries_alt_sql("v")


def _clinvar_tier(row) -> Optional[str]:
    """The tier of a ClinVar-joined row when the stored column is empty."""
    try:
        return tier_clinvar(row['clinical_significance'], row['review_stars'] if 'review_stars' in row.keys() else None,
                            row['gene_symbol'] if 'gene_symbol' in row.keys() else None)[0]
    except Exception:
        return None

router = APIRouter()
logger = logging.getLogger(__name__)

# The SNPedia columns every list selects, and the join that binds them to
# the genotype carried. `m.magnitude`/`m.repute` are the genotype page's;
# `summary` falls back to the rsID page, which is about the site.
SNPEDIA_COLS = """m.magnitude, m.repute, s.magnitude AS site_magnitude,
               COALESCE(m.summary, s.summary) AS summary,
               CASE WHEN m.magnitude IS NOT NULL THEN 'genotype'
                    WHEN s.rsid IS NOT NULL THEN 'unresolved' END AS magnitude_source"""
# A row passes a magnitude threshold on its genotype page's value, or, when
# no genotype page is bound, on the site's — listed with magnitude NULL and
# magnitude_source 'unresolved', never with the site's number as its own.
# Filter, sort and display use this same pair.
MAGNITUDE_AT_LEAST = "(m.magnitude >= ? OR (m.magnitude IS NULL AND s.magnitude >= ?))"
MAGNITUDE_ORDER = "m.magnitude DESC NULLS LAST, s.magnitude DESC NULLS LAST"
SNPEDIA_MATCH_JOIN = """LEFT JOIN user_allele_matches m
          ON m.user_id = v.user_id AND m.source = 'snpedia' AND m.variant_id = v.id"""
CLINVAR_COLS = """c.clinical_significance, c.phenotype_list as clinvar_phenotype, c.gene_symbol,
               c.review_status, c.review_stars, c.last_evaluated,
               c.evidence_tier AS clinvar_tier, c.tier_rule AS clinvar_tier_rule,
               c.af_exac AS clinvar_af_exac, c.af_tgp AS clinvar_af_tgp, c.af_esp AS clinvar_af_esp,
               v.assay AS call_assay, v.strand_ambiguous AS call_strand_ambiguous,
               v.no_call_reason AS call_no_call_reason"""
CLINVAR_JOIN = """LEFT JOIN clinvar_annotations c ON v.chrom = c.chrom AND v.pos = c.pos AND v.ref = c.ref AND v.alt = c.alt"""


# Cache for expensive counts (key -> (value, timestamp))
_count_cache: dict[str, tuple[int, float]] = {}
CACHE_TTL = 300  # 5 minutes


def get_cached_count(key: str, query_fn) -> int:
    """Get count from cache or execute query."""
    now = time.time()
    if key in _count_cache:
        value, timestamp = _count_cache[key]
        if now - timestamp < CACHE_TTL:
            return value
    value = query_fn()
    _count_cache[key] = (value, now)
    return value


def _provenance(row) -> dict:
    """assay / strand_ambiguous / confirmation fields for a row (additive)."""
    keys = row.keys()
    assay = row['call_assay'] if 'call_assay' in keys else (row['assay'] if 'assay' in keys else None)
    out = {"assay": assay,
           "strand_ambiguous": (row['call_strand_ambiguous'] if 'call_strand_ambiguous' in keys
                                else (row['strand_ambiguous'] if 'strand_ambiguous' in keys else None)),
           # Why a chip site is a no-call (HUD-71 §3.2); None on a call.
           "no_call_reason": (row['call_no_call_reason'] if 'call_no_call_reason' in keys
                              else (row['no_call_reason'] if 'no_call_reason' in keys else None))}
    if 'clinical_significance' in keys and row['clinical_significance']:
        afs = [row[k] for k in ('clinvar_af_exac', 'clinvar_af_tgp', 'clinvar_af_esp') if k in keys]
        conf = confirmation_of(assay, afs)
        out["confirmation"] = conf
        out["confirmation_label"] = ARRAY_ROW_LABEL if conf != "sequenced" else None
        present = [a for a in afs if a is not None]
        out["max_af"] = max(present) if present else None
    # The call's quality (HUD-322). Depth, GQ and the bundle's confidence
    # are what the gate reads; population frequency and gene are not on
    # this row, so the rare-homozygous and region flags are left to the
    # findings and insights that have them.
    if 'depth' in keys and assay != 'array' and (row['zygosity'] if 'zygosity' in keys else None) in (
            'heterozygous', 'homozygous_alt', 'hemizygous'):
        from ..services.call_quality import assess
        q = assess({k: row[k] for k in ('depth', 'genotype_quality', 'call_confidence', 'call_origin',
                                         'allele_balance', 'zygosity', 'chrom', 'pos') if k in keys}
                   | {"popmax_af": 1.0})
        out["call_quality"] = q["grade"]
        out["call_quality_label"] = q["label"]
    return out


def _apoe_gate(conn, user_id, alias: str = "v") -> str:
    """` AND <not an APOE site>` while APOE is not shown (HUD-66), else ''.
    Goes in each list's WHERE and its count's, so totals agree."""
    return f" AND {DISC.variant_sites_sql(alias)}" if DISC.apoe_hidden(conn, user_id) else ""


def _hidden_detail(rsid: Optional[str] = None, chrom: Optional[str] = None, pos: Optional[int] = None) -> VariantDetail:
    """The detail page of an APOE site while hidden: the same whether or not
    the person has a row there."""
    return VariantDetail(id=0, chrom=chrom or "chr19", pos=int(pos or 0), rsid=rsid, ref=".", alt=".",
                         genotype="./.", zygosity=None, hidden_by_preference=True, note=DISC.HIDDEN_NOTE)


def row_to_variant(row: sqlite3.Row) -> Variant:
    """Convert database row to Variant model."""
    keys = row.keys()
    return Variant(
        **_provenance(row),
        id=row['id'],
        chrom=row['chrom'],
        pos=row['pos'],
        rsid=row['rsid'],
        ref=row['ref'],
        alt=row['alt'],
        genotype=row['genotype'],
        zygosity=row['zygosity'],
        depth=row['depth'],
        quality=row['qual'],
        magnitude=row['magnitude'] if 'magnitude' in keys else None,
        repute=row['repute'] if 'repute' in keys else None,
        summary=row['summary'] if 'summary' in keys else None,
        magnitude_source=row['magnitude_source'] if 'magnitude_source' in keys else None,
        site_magnitude=row['site_magnitude'] if 'site_magnitude' in keys else None,
        clinical_significance=row['clinical_significance'] if 'clinical_significance' in keys else None,
        clinvar_phenotype=row['clinvar_phenotype'] if 'clinvar_phenotype' in keys else None,
        gene_symbol=row['gene_symbol'] if 'gene_symbol' in keys else None,
        review_status=row['review_status'] if 'review_status' in keys else None,
        review_stars=row['review_stars'] if 'review_stars' in keys else None,
        evidence_tier=(row['clinvar_tier'] if 'clinvar_tier' in keys and row['clinvar_tier'] else
                       (_clinvar_tier(row) if 'clinical_significance' in keys else None)),
        tier_rule=row['clinvar_tier_rule'] if 'clinvar_tier_rule' in keys else None,
        last_evaluated=row['last_evaluated'] if 'last_evaluated' in keys else None,
    )


@router.get("/", response_model=VariantListResponse)
def list_variants(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(50, ge=1, le=500, description="Items per page"),
    chrom: Optional[str] = Query(None, description="Filter by chromosome"),
    zygosity: Optional[str] = Query(None, description="Filter by zygosity"),
    has_annotation: Optional[bool] = Query(None, description="Filter by annotation presence"),
    min_magnitude: Optional[float] = Query(None, ge=0, le=10, description="Minimum magnitude"),
    repute: Optional[str] = Query(None, description="Filter by repute (good/bad)"),
    sort_by: str = Query("magnitude", description="Sort field"),
    sort_order: str = Query("desc", description="Sort order (asc/desc)"),
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """List variants with filtering, pagination, and sorting."""
    # Determine if we need annotations (use INNER JOIN for much faster queries)
    needs_annotation = (
        has_annotation is True or
        min_magnitude is not None or
        repute is not None or
        sort_by == "magnitude"
    )

    # Use INNER JOIN when filtering/sorting by annotations for much faster queries
    if needs_annotation:
        snpedia_join = "INNER JOIN snpedia_annotations s ON v.rsid = s.rsid"
    else:
        snpedia_join = "LEFT JOIN snpedia_annotations s ON v.rsid = s.rsid"

    base_query = f"""
        SELECT v.id, v.chrom, v.pos, v.rsid, v.ref, v.alt, v.qual,
               v.genotype, v.zygosity, v.depth,
               {SNPEDIA_COLS},
               {CLINVAR_COLS}
        FROM variants v
        {snpedia_join}
        {SNPEDIA_MATCH_JOIN}
        {CLINVAR_JOIN}
        WHERE v.user_id = ?
    """
    count_query = f"""
        SELECT COUNT(*) as count
        FROM variants v
        {snpedia_join}
        {SNPEDIA_MATCH_JOIN}
        WHERE v.user_id = ?
    """

    has_filters = False

    params = [user.user_id]

    # Non-reference calls unless a zygosity is asked for by name (which is
    # how a reader browses the reference calls on purpose).
    if not zygosity:
        base_query += f" AND {CARRIED}"
        count_query += f" AND {CARRIED}"
    gate = _apoe_gate(conn, user.user_id)
    base_query += gate
    count_query += gate

    # Apply filters
    if chrom:
        base_query += " AND v.chrom = ?"
        count_query += " AND v.chrom = ?"
        params.append(chrom)
        has_filters = True

    if zygosity:
        base_query += " AND v.zygosity = ?"
        count_query += " AND v.zygosity = ?"
        params.append(zygosity)
        has_filters = True

    # Only add has_annotation filter if using LEFT JOIN (with INNER JOIN it's implicit)
    if has_annotation is True and not needs_annotation:
        base_query += " AND s.rsid IS NOT NULL"
        count_query += " AND s.rsid IS NOT NULL"
        has_filters = True
    elif has_annotation is False:
        base_query += " AND s.rsid IS NULL"
        count_query += " AND s.rsid IS NULL"
        has_filters = True

    if min_magnitude is not None:
        base_query += f" AND {MAGNITUDE_AT_LEAST}"
        count_query += f" AND {MAGNITUDE_AT_LEAST}"
        params.extend([min_magnitude, min_magnitude])
        has_filters = True

    if repute:
        base_query += " AND m.repute = ?"
        count_query += " AND m.repute = ?"
        params.append(repute)
        has_filters = True

    # Sorting — on the same expression the rows display.
    order = "DESC" if sort_order.lower() == "desc" else "ASC"
    nulls = "NULLS LAST" if order == "DESC" else "NULLS FIRST"
    sort_field = {
        "magnitude": f"m.magnitude {order} {nulls}, s.magnitude {order} {nulls}",
        "chrom_pos": f"v.chrom {order}, v.pos {order}",
        "rsid": f"v.rsid {order}",
        "id": f"v.id {order}",
    }.get(sort_by, f"m.magnitude {order} {nulls}, s.magnitude {order} {nulls}")
    base_query += f" ORDER BY {sort_field}, v.id"

    # Pagination
    offset = (page - 1) * page_size
    base_query += " LIMIT ? OFFSET ?"

    # Execute count query (with caching for unfiltered)
    if not has_filters:
        # Different cache key depending on whether we're using INNER JOIN
        if needs_annotation:
            cache_key = f"variants_annotated_{user.email}{'_apoe_hidden' if gate else ''}"
            total = get_cached_count(
                cache_key,
                lambda: conn.execute(
                    "SELECT COUNT(*) FROM variants v INNER JOIN snpedia_annotations s ON v.rsid = s.rsid "
                    f"WHERE v.user_id = ? AND {CARRIED}{gate}",
                    [user.user_id]
                ).fetchone()[0]
            )
        else:
            cache_key = f"variants_total_{user.email}{'_apoe_hidden' if gate else ''}"
            total = get_cached_count(
                cache_key,
                lambda: conn.execute(f"SELECT COUNT(*) FROM variants v WHERE v.user_id = ? AND {CARRIED}{gate}",
                                     [user.user_id]).fetchone()[0]
            )
    else:
        cursor = conn.execute(count_query, params)
        total = cursor.fetchone()['count']

    # Execute main query
    cursor = conn.execute(base_query, params + [page_size, offset])
    rows = cursor.fetchall()

    variants = [row_to_variant(row) for row in rows]

    return VariantListResponse(
        data=variants,
        total=total,
        page=page,
        page_size=page_size,
        has_more=(page * page_size) < total,
        apoe_hidden=bool(gate) or None,
    )


@router.get("/important", response_model=VariantListResponse)
def get_important_variants(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    min_magnitude: float = Query(2.0, ge=0, le=10),
    repute: Optional[str] = Query(None),
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get variants with high-importance SNPedia annotations, by the magnitude
    of the genotype page for the genotype carried. A site whose genotype
    page is not fetched is listed on the site's own rating with magnitude
    null and magnitude_source 'unresolved'; filter, sort and display all
    read the same pair."""
    gate = _apoe_gate(conn, user.user_id)
    query = f"""
        SELECT v.id, v.chrom, v.pos, v.rsid, v.ref, v.alt, v.qual,
               v.genotype, v.zygosity, v.depth,
               {SNPEDIA_COLS},
               {CLINVAR_COLS}
        FROM variants v
        INNER JOIN snpedia_annotations s ON v.rsid = s.rsid
        {SNPEDIA_MATCH_JOIN}
        {CLINVAR_JOIN}
        WHERE v.user_id = ? AND {CARRIED} AND {MAGNITUDE_AT_LEAST}{gate}
    """
    count_query = f"""
        SELECT COUNT(*) as count
        FROM variants v
        INNER JOIN snpedia_annotations s ON v.rsid = s.rsid
        {SNPEDIA_MATCH_JOIN}
        WHERE v.user_id = ? AND {CARRIED} AND {MAGNITUDE_AT_LEAST}{gate}
    """

    params = [user.user_id, min_magnitude, min_magnitude]

    if repute:
        query += " AND m.repute = ?"
        count_query += " AND m.repute = ?"
        params.append(repute)

    query += f" ORDER BY {MAGNITUDE_ORDER}, m.repute = 'bad' DESC, v.id"

    offset = (page - 1) * page_size
    query += " LIMIT ? OFFSET ?"

    cursor = conn.execute(count_query, params)
    total = cursor.fetchone()['count']

    cursor = conn.execute(query, params + [page_size, offset])
    rows = cursor.fetchall()

    variants = [row_to_variant(row) for row in rows]

    return VariantListResponse(
        data=variants,
        total=total,
        page=page,
        page_size=page_size,
        has_more=(page * page_size) < total,
        apoe_hidden=bool(gate) or None,
    )


@router.get("/clinical", response_model=VariantListResponse)
def get_clinical_variants(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    significance: Optional[str] = Query(None, description="Filter by significance (Pathogenic, Likely_pathogenic, etc)"),
    total_hint: Optional[int] = Query(None, description="Cached total from previous page to skip count query"),
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get variants with ClinVar clinical annotations.

    Reads the precomputed allele-exact `user_clinvar_variants` materialized view
    (via `own_clinvar()` for RLS) instead of re-running a live 4-column join
    between 5M `variants` and 4.3M `clinvar_annotations` on every request.
    """
    from ..services.genome_views import own_clinvar

    # Build significance filter
    # Note: Use %% to escape % in LIKE patterns (psycopg2 uses % for placeholders)
    sig_filter = ""
    sig_params: list = []
    if significance:
        if significance == 'Pathogenic':
            sig_filter = " AND (user_clinvar_variants.clinical_significance = 'Pathogenic' OR user_clinvar_variants.clinical_significance LIKE 'Pathogenic/%%' OR user_clinvar_variants.clinical_significance LIKE 'Pathogenic;%%')"
        elif significance == 'Likely_pathogenic':
            sig_filter = " AND user_clinvar_variants.clinical_significance LIKE '%%Likely pathogenic%%' AND user_clinvar_variants.clinical_significance NOT LIKE '%%Conflicting%%'"
        elif significance == 'Benign':
            sig_filter = " AND (user_clinvar_variants.clinical_significance = 'Benign' OR user_clinvar_variants.clinical_significance LIKE 'Benign/%%' OR user_clinvar_variants.clinical_significance LIKE 'Benign;%%')"
        elif significance == 'Likely_benign':
            sig_filter = " AND user_clinvar_variants.clinical_significance LIKE '%%Likely benign%%' AND user_clinvar_variants.clinical_significance NOT LIKE '%%Conflicting%%'"
        else:
            sig_filter = " AND user_clinvar_variants.clinical_significance LIKE ?"
            sig_params.append(f"%{significance}%")

    offset = (page - 1) * page_size
    hidden = DISC.apoe_hidden(conn, user.user_id)
    gate = (f" AND {DISC.exclude_sites_sql('user_clinvar_variants')} AND NOT {DISC.gene_sql('user_clinvar_variants.gene_symbol')}"
            if hidden else "")
    clinvar_src = own_clinvar()

    # Paginate inside user_clinvar_variants first, then PK-join variants + SNPedia
    # only for the page's <=500 rows.
    query = f"""
        WITH page_hits AS (
            SELECT user_clinvar_variants.user_id, user_clinvar_variants.variant_id,
                   user_clinvar_variants.rsid, user_clinvar_variants.chrom,
                   user_clinvar_variants.pos, user_clinvar_variants.ref,
                   user_clinvar_variants.alt, user_clinvar_variants.genotype,
                   user_clinvar_variants.zygosity, user_clinvar_variants.assay,
                   user_clinvar_variants.clinical_significance,
                   user_clinvar_variants.phenotype_list,
                   user_clinvar_variants.gene_symbol,
                   user_clinvar_variants.review_status,
                   user_clinvar_variants.review_stars,
                   user_clinvar_variants.last_evaluated,
                   user_clinvar_variants.evidence_tier,
                   user_clinvar_variants.tier_rule,
                   user_clinvar_variants.af_exac,
                   user_clinvar_variants.af_tgp,
                   user_clinvar_variants.af_esp,
                   CASE
                       WHEN user_clinvar_variants.clinical_significance LIKE '%%athogenic%%' AND user_clinvar_variants.clinical_significance NOT LIKE '%%Likely%%' THEN 0
                       WHEN user_clinvar_variants.clinical_significance LIKE '%%Likely pathogenic%%' THEN 1
                       WHEN user_clinvar_variants.clinical_significance LIKE '%%risk%%' THEN 2
                       ELSE 3
                   END AS sig_rank
            FROM {clinvar_src}
            WHERE user_clinvar_variants.user_id = ?{gate}
              {sig_filter}
            ORDER BY sig_rank, user_clinvar_variants.clinical_significance, user_clinvar_variants.variant_id
            LIMIT ? OFFSET ?
        )
        SELECT v.id, v.chrom, v.pos, v.rsid, v.ref, v.alt, v.qual,
               v.genotype, v.zygosity, v.depth,
               v.genotype_quality, v.call_confidence, v.call_origin, v.allele_balance,
               {SNPEDIA_COLS},
               c.clinical_significance, c.phenotype_list as clinvar_phenotype, c.gene_symbol,
               c.review_status, c.review_stars, c.last_evaluated,
               c.evidence_tier AS clinvar_tier, c.tier_rule AS clinvar_tier_rule,
               c.af_exac AS clinvar_af_exac, c.af_tgp AS clinvar_af_tgp, c.af_esp AS clinvar_af_esp,
               v.assay AS call_assay, v.strand_ambiguous AS call_strand_ambiguous,
               v.no_call_reason AS call_no_call_reason
        FROM page_hits c
        INNER JOIN variants v ON v.id = c.variant_id AND v.user_id = c.user_id AND {CARRIED}
        LEFT JOIN snpedia_annotations s ON v.rsid = s.rsid
        {SNPEDIA_MATCH_JOIN}
        ORDER BY c.sig_rank, c.clinical_significance, v.id
    """

    params = [user.user_id] + sig_params

    # For page 1, do a quick count directly on user_clinvar_variants. For other pages, use the hint.
    if total_hint is not None and page > 1:
        total = total_hint
    else:
        count_query = f"""
            SELECT COUNT(*) as count
            FROM {clinvar_src}
            WHERE user_clinvar_variants.user_id = ?{gate}
              {sig_filter}
        """
        try:
            cursor = conn.execute(count_query, [user.user_id] + sig_params)
            result = cursor.fetchone()
            total = result['count']
        except Exception:
            logger.exception("clinical variants: count query failed")
            raise

    try:
        cursor = conn.execute(query, params + [page_size, offset])
        rows = cursor.fetchall()
    except Exception:
        logger.exception("clinical variants: main query failed")
        raise

    variants = [row_to_variant(row) for row in rows]

    return VariantListResponse(
        data=variants,
        total=total,
        page=page,
        page_size=page_size,
        has_more=(page * page_size) < total,
        apoe_hidden=bool(gate) or None,
    )


@router.get("/traits", response_model=VariantListResponse)
def get_trait_variants(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get variants associated with physical traits (non-health characteristics)."""
    # Trait-related keywords to search for in summaries
    trait_keywords = [
        'hair', 'eye', 'skin', 'freckle', 'earwax', 'bitter', 'caffeine',
        'alcohol', 'lactose', 'muscle', 'sleep', 'height', 'taste', 'smell',
        'color', 'curly', 'straight', 'bald', 'asparagus', 'cilantro'
    ]

    # LIKE conditions for the trait keywords, as bound parameters. They used
    # to be inlined as '%%skin%%', which the connection wrapper's %-escaping
    # turned into '%%%skin' — a stray %s placeholder — for every keyword
    # starting with s, so the endpoint raised IndexError.
    like_conditions = " OR ".join("s.summary LIKE ?" for _ in trait_keywords)
    like_params = [f"%{kw}%" for kw in trait_keywords]
    gate = _apoe_gate(conn, user.user_id)

    query = f"""
        SELECT v.id, v.chrom, v.pos, v.rsid, v.ref, v.alt, v.qual,
               v.genotype, v.zygosity, v.depth,
               {SNPEDIA_COLS},
               {CLINVAR_COLS}
        FROM variants v
        INNER JOIN snpedia_annotations s ON v.rsid = s.rsid
        {SNPEDIA_MATCH_JOIN}
        {CLINVAR_JOIN}
        WHERE v.user_id = ? AND {CARRIED} AND ({like_conditions}){gate}
        ORDER BY {MAGNITUDE_ORDER}, s.rsid, v.id
    """

    count_query = f"""
        SELECT COUNT(*) as count
        FROM variants v
        INNER JOIN snpedia_annotations s ON v.rsid = s.rsid
        WHERE v.user_id = ? AND {CARRIED} AND ({like_conditions}){gate}
    """

    cursor = conn.execute(count_query, [user.user_id, *like_params])
    total = cursor.fetchone()['count']

    offset = (page - 1) * page_size
    query += " LIMIT ? OFFSET ?"

    cursor = conn.execute(query, [user.user_id, *like_params, page_size, offset])
    rows = cursor.fetchall()

    variants = [row_to_variant(row) for row in rows]

    return VariantListResponse(
        data=variants,
        total=total,
        page=page,
        page_size=page_size,
        has_more=(page * page_size) < total,
        apoe_hidden=bool(gate) or None,
    )


@router.get("/chromosome/{chrom}", response_model=VariantListResponse)
def get_by_chromosome(
    chrom: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get variants for a specific chromosome.

    Delegates to `list_variants`, which is a route handler and therefore
    declares its optional arguments as `Query(...)` objects. FastAPI resolves
    those to values when it calls the handler; calling it directly from Python
    does not, so every argument left out arrives as the Query object itself
    and `sort_order.lower()` raised `'Query' object has no attribute 'lower'`.
    They are passed explicitly here for that reason. The `await` was the other
    half — `list_variants` is a plain def.
    """
    return list_variants(
        page=page,
        page_size=page_size,
        chrom=chrom,
        zygosity=None,
        has_annotation=None,
        min_magnitude=None,
        repute=None,
        sort_by="magnitude",
        sort_order="desc",
        user=user,
        conn=conn,
    )


@router.get("/by-gene/{gene}")
def get_by_gene(
    gene: str,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Return all variants the user has where SNPedia.gene OR ClinVar.gene_symbol
    matches `gene` (case-insensitive). Powers /dna/gene/<symbol> and the
    [[gene:…]] wikilink resolver.

    Variant IDs come from the user_gene_variants cache (m038); details
    are then fetched by variant.id (PK) so this endpoint stays sub-100ms
    even when the variants table is in the millions. Cache is refreshed
    on variant upload completion and via /refresh-gene-cache."""
    gene_lc = gene.strip().lower()
    if not gene_lc:
        raise HTTPException(400, "gene required")
    hidden = DISC.apoe_hidden(conn, user.user_id)
    if hidden and gene_lc.upper() in DISC.APOE_GENES:
        # The same page whether or not the person has APOE rows (HUD-66).
        return {"gene": gene_lc.upper(), "variant_count": 0, "max_magnitude": None,
                "clinical_significance_counts": {}, "variants": [], "pharmgkb": [], "gwas": [],
                "clingen_gene_validity": [], "clingen_variants": [], "wiki_backlinks": [],
                "hidden_by_preference": True, "note": DISC.HIDDEN_NOTE, "settings_path": DISC.SETTINGS_PATH}

    # Cache lookup: gives us the canonical symbol case + the rsids/ids
    # the user has for this gene.
    id_cursor = conn.execute(
        """
        SELECT symbol, variant_id, rsid
        FROM user_gene_variants
        WHERE user_id = ? AND lower(symbol) = ?
        """,
        [user.user_id, gene_lc],
    )
    id_rows = id_cursor.fetchall()
    if not id_rows:
        raise HTTPException(404, f"No variants found for gene {gene}")

    canonical = id_rows[0]["symbol"]
    site_gate = _apoe_gate(conn, user.user_id) if hidden else ""
    variant_ids = [r["variant_id"] for r in id_rows]
    placeholders = ",".join(["?"] * len(variant_ids))

    cursor = conn.execute(
        f"""
        SELECT v.id, v.chrom, v.pos, v.rsid, v.ref, v.alt, v.qual,
               v.genotype, v.zygosity, v.depth,
               {SNPEDIA_COLS},
               {CLINVAR_COLS}
        FROM variants v
        LEFT JOIN snpedia_annotations s ON v.rsid = s.rsid
        {SNPEDIA_MATCH_JOIN}
        {CLINVAR_JOIN}
        WHERE v.user_id = ? AND {CARRIED} AND v.id IN ({placeholders}){site_gate}
        ORDER BY {MAGNITUDE_ORDER}, v.chrom, v.pos
        """,
        [user.user_id, *variant_ids],
    )
    rows = cursor.fetchall()
    if hidden and not rows:
        # Every row of this gene is at a hidden position: answer as for a
        # gene with no rows, not with an empty page (HUD-109).
        raise HTTPException(404, f"No variants found for gene {gene}")

    variants = []
    max_mag = None
    sig_counts: dict[str, int] = {}
    for row in rows:
        variants.append({
            "id": row["id"],
            "rsid": row["rsid"],
            "chrom": row["chrom"],
            "pos": row["pos"],
            "ref": row["ref"],
            "alt": row["alt"],
            "genotype": row["genotype"],
            "zygosity": row["zygosity"],
            "magnitude": row["magnitude"],
            "repute": row["repute"],
            "summary": row["summary"],
            "magnitude_source": row["magnitude_source"],
            "site_magnitude": row["site_magnitude"],
            "clinical_significance": row["clinical_significance"],
            "phenotype": row["clinvar_phenotype"],
            "review_status": row["review_status"],
            "review_stars": row["review_stars"],
        })
        if row["magnitude"] is not None:
            if max_mag is None or row["magnitude"] > max_mag:
                max_mag = row["magnitude"]
        sig = row["clinical_significance"]
        if sig:
            sig_counts[sig] = sig_counts.get(sig, 0) + 1

    # PharmGKB drug interactions for this gene that touch a variant the
    # user actually has. Joining via rsid keeps us off interactions the user
    # isn't a carrier for, which is what makes them actually relevant.
    rsids = [r["rsid"] for r in rows if r["rsid"]]
    pharmgkb: list[dict] = []
    gwas: list[dict] = []
    if rsids:
        placeholders = ",".join(["?"] * len(rsids))
        ph_cursor = conn.execute(
            f"""
            SELECT rsid, drug, phenotype_category, significance, phenotype,
                   evidence_level, summary
            FROM pharmgkb_annotations
            WHERE rsid IN ({placeholders})
               OR LOWER(gene) = ?
            ORDER BY (CASE evidence_level
                        WHEN '1A' THEN 0 WHEN '1B' THEN 1
                        WHEN '2A' THEN 2 WHEN '2B' THEN 3
                        WHEN '3'  THEN 4 ELSE 9 END),
                     drug
            """,
            [*rsids, gene_lc],
        )
        for prow in ph_cursor.fetchall():
            pharmgkb.append({
                "rsid": prow["rsid"],
                "drug": prow["drug"],
                "phenotype_category": prow["phenotype_category"],
                "significance": prow["significance"],
                "phenotype": prow["phenotype"],
                "evidence_level": prow["evidence_level"],
                "summary": prow["summary"],
            })

        gw_cursor = conn.execute(
            f"""
            SELECT rsid, trait, mapped_trait, p_value, or_beta, risk_allele,
                   risk_allele_freq, study, effect_type, effect_direction,
                   odds_ratio, beta, beta_unit, first_author, date, pubmed_id, ci_95
            FROM gwas_associations
            WHERE rsid IN ({placeholders})
               OR LOWER(gene) = ?
               OR LOWER(mapped_gene) = ?
            ORDER BY p_value NULLS LAST
            LIMIT 50
            """,
            [*rsids, gene_lc, gene_lc],
        )
        for grow in (DISC.drop_apoe(gw_cursor.fetchall()) if hidden else gw_cursor.fetchall()):
            gwas.append({
                "rsid": grow["rsid"],
                "trait": grow["trait"],
                "mapped_trait": grow["mapped_trait"],
                "p_value": grow["p_value"],
                "or_beta": grow["or_beta"],
                "risk_allele": grow["risk_allele"],
                "risk_allele_freq": grow["risk_allele_freq"],
                "study": grow["study"],
                "effect_type": grow["effect_type"],
                "effect_direction": grow["effect_direction"],
                "odds_ratio": grow["odds_ratio"],
                "beta": grow["beta"],
                "beta_unit": grow["beta_unit"],
                "first_author": grow["first_author"],
                "date": grow["date"],
                "pubmed_id": grow["pubmed_id"],
                "effect": effect_phrase(dict(grow)),
            })

    # ClinGen gene-disease validity — reference data, not user-filtered.
    # The classification tells the user how strong the gene-disease link is in
    # the literature, separately from whether his variants drive it.
    cg_cursor = conn.execute(
        """
        SELECT disease, mondo_id, moi, classification, online_report, gcep
        FROM clingen_gene_validity
        WHERE LOWER(gene_symbol) = ?
        ORDER BY classification, disease
        """,
        [gene_lc],
    )
    clingen_validity = [
        {
            "disease": r["disease"],
            "mondo_id": r["mondo_id"],
            "moi": r["moi"],
            "classification": r["classification"],
            "online_report": r["online_report"],
            "gcep": r["gcep"],
        }
        for r in cg_cursor.fetchall()
    ]

    # ClinGen variant-level classifications for the user's variants in
    # this gene (so we don't drown them in evidence for variants they
    # don't carry).
    clingen_variants: list[dict] = []
    if rsids:
        placeholders = ",".join(["?"] * len(rsids))
        cv_cursor = conn.execute(
            f"""
            SELECT rsid, disease, classification, criteria, report_link, vcep
            FROM clingen_variants
            WHERE rsid IN ({placeholders})
            ORDER BY classification
            """,
            rsids,
        )
        for cv in cv_cursor.fetchall():
            clingen_variants.append({
                "rsid": cv["rsid"],
                "disease": cv["disease"],
                "classification": cv["classification"],
                "criteria": cv["criteria"],
                "report_link": cv["report_link"],
                "vcep": cv["vcep"],
            })

    # Wiki backlinks: blocks anywhere in the user's wiki that link to this
    # gene chip, so the gene page acts as a hub for whatever he's
    # written about it. Match `[[gene:SYMBOL]]` case-insensitively via
    # the page → block join.
    bl_cursor = conn.execute(
        """
        SELECT p.title AS page_title, b.id AS block_id, b.content
        FROM wiki_blocks b
        JOIN wiki_pages p ON p.id = b.page_id
        WHERE b.user_id = ?
          AND b.content ~* ?
        ORDER BY b.updated_at DESC, b.id DESC
        LIMIT 50
        """,
        [user.user_id, r'\[\[gene:' + canonical + r'\]\]'],
    )
    wiki_backlinks = [
        {
            "page_title": r["page_title"],
            "block_id": r["block_id"],
            "content": r["content"],
        }
        for r in bl_cursor.fetchall()
    ]

    return {
        "gene": canonical,
        "variant_count": len(variants),
        "max_magnitude": max_mag,
        "clinical_significance_counts": sig_counts,
        "variants": variants,
        "pharmgkb": pharmgkb,
        "gwas": gwas,
        "clingen_gene_validity": clingen_validity,
        "clingen_variants": clingen_variants,
        "wiki_backlinks": wiki_backlinks,
        "hidden_by_preference": False,
    }


@router.post("/refresh-gene-cache")
async def refresh_gene_cache(user: User = Depends(require_auth)):
    """Rebuild the per-user gene autocomplete cache. Normally runs
    automatically after annotation completes; this endpoint is the
    escape hatch for ad-hoc rebuilds."""
    from ..services.gene_cache import refresh_user_gene_cache
    n = refresh_user_gene_cache(user.user_id)
    return {"refreshed_symbols": n}


@router.get("/rsid/{rsid}/frequency")
def get_variant_frequency(
    rsid: str,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Population frequency for one of the user's variants, from the gnomAD
    cache — fetched live (and cached) on first view. Kept off the main detail
    endpoint so a cold cache costs this call the API roundtrip, not the page."""
    from ..services.gnomad import get_frequency

    if DISC.apoe_hidden(conn, user.user_id) and DISC.rsid_is_apoe(conn, rsid):
        return {"found": False, "reason": DISC.HIDDEN, "hidden_by_preference": True}
    row = conn.execute(
        "SELECT chrom, pos, ref, alt, rsid FROM variants "
        "WHERE user_id = ? AND rsid = ? LIMIT 1",
        [user.user_id, rsid]).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Variant not found")
    if DISC.is_apoe_site(row["chrom"], row["pos"], row["rsid"], row["ref"]) and DISC.apoe_hidden(conn, user.user_id):
        return {"found": False, "reason": DISC.HIDDEN, "hidden_by_preference": True}
    if not row["ref"] or not row["alt"]:
        return {"found": False, "reason": "no ref/alt for this call"}

    result = get_frequency(conn, row["chrom"], row["pos"], row["ref"],
                           row["alt"], rsid=row["rsid"])
    return result or {"found": False, "reason": "gnomad unavailable"}


_DETAIL_SELECT = f"""
        SELECT v.*, s.gene, s.categories,
               {SNPEDIA_COLS},
               {CLINVAR_COLS},
               c.gene_symbol as clinvar_gene,
               c.origin as clinvar_origin, c.variation_id as clinvar_id
        FROM variants v
        LEFT JOIN snpedia_annotations s ON v.rsid = s.rsid
        {SNPEDIA_MATCH_JOIN}
        {CLINVAR_JOIN}
"""


def _pharmgkb_for(conn, user_id, rsid: str) -> tuple[list, list]:
    """(applies, other_genotypes) for the PharmGKB annotations at `rsid`.

    An annotation applies when a user_allele_matches row binds it to the
    genotype carried (its per-genotype text rides along; strand
    `unresolved` means the rows could not be read against the site and
    the annotation is shown at variant level), or when it has no
    per-genotype rows at all. One written for other genotypes only is
    returned apart, so the page can say so instead of presenting it as
    the person's."""
    applies: list = []
    others: list = []
    rows = conn.execute("""
        SELECT p.gene, p.drug, p.phenotype_category, p.significance, p.phenotype,
               p.evidence_level, p.clinical_annotation_id, p.pmid, p.summary,
               p.evidence_tier, p.tier_rule,
               m.id AS match_id, m.user_genotype, m.source_genotype AS pharmgkb_genotype,
               m.annotation_text AS genotype_text, m.strand,
               EXISTS (SELECT 1 FROM pharmgkb_alleles a
                       WHERE a.clinical_annotation_id = p.clinical_annotation_id
                         AND a.genotype NOT LIKE '%*%') AS has_genotype_rows
        FROM pharmgkb_annotations p
        LEFT JOIN user_allele_matches m
          ON m.user_id = ? AND m.source = 'pharmgkb' AND m.source_id = p.id
        WHERE p.rsid = ?
        ORDER BY p.evidence_level, p.drug, p.id, m.id
    """, [user_id, rsid.lower()]).fetchall()
    for prow in rows:
        ann = PharmGKBAnnotation(
            gene=prow['gene'],
            drug=prow['drug'],
            phenotype_category=prow['phenotype_category'],
            significance=prow['significance'],
            phenotype=prow['phenotype'],
            user_genotype=prow['user_genotype'],
            pharmgkb_genotype=prow['pharmgkb_genotype'],
            genotype_text=prow['genotype_text'],
            strand=prow['strand'],
            evidence_level=prow['evidence_level'],
            clinical_annotation_id=prow['clinical_annotation_id'],
            pmid=prow['pmid'],
            summary=prow['summary'],
        )
        if prow['match_id'] is not None or not prow['has_genotype_rows']:
            applies.append(ann)
        else:
            others.append(ann)
    return applies, others


def _gwas_for(conn, user_id, rsid: str) -> list:
    rows = conn.execute("""
        SELECT g.trait, g.mapped_trait, g.p_value, g.or_beta, g.ci_95, g.risk_allele,
               g.risk_allele_freq, g.gene, g.mapped_gene, g.study, g.pubmed_id, g.sample_size,
               g.effect_type, g.effect_direction, g.odds_ratio, g.beta, g.beta_unit,
               g.first_author, g.date, g.evidence_tier, g.tier_rule,
               m.source_allele AS risk_base, m.copies AS risk_copies, m.strand
        FROM gwas_associations g
        LEFT JOIN user_allele_matches m
          ON m.user_id = ? AND m.source = 'gwas' AND m.source_id = g.id
        WHERE g.rsid = ?
        ORDER BY m.copies DESC NULLS LAST, g.p_value ASC NULLS LAST, g.id
        LIMIT 50
    """, [user_id, rsid.lower()]).fetchall()
    return [GWASAnnotation(
        risk_base=grow['risk_base'],
        risk_copies=grow['risk_copies'],
        strand=grow['strand'],
        trait=grow['trait'],
        mapped_trait=grow['mapped_trait'],
        p_value=grow['p_value'],
        or_beta=grow['or_beta'],
        ci_95=grow['ci_95'],
        effect_type=grow['effect_type'],
        effect_direction=grow['effect_direction'],
        odds_ratio=grow['odds_ratio'],
        beta=grow['beta'],
        beta_unit=grow['beta_unit'],
        first_author=grow['first_author'],
        date=grow['date'],
        effect=effect_phrase(dict(grow)),
        evidence_tier=grow['evidence_tier'] or tier_gwas(grow['effect_type'], grow['effect_direction'],
                                                         grow['ci_95'], grow['sample_size'], grow['risk_allele'])[0],
        tier_rule=grow['tier_rule'],
        risk_allele=grow['risk_allele'],
        risk_allele_freq=grow['risk_allele_freq'],
        gene=grow['gene'],
        mapped_gene=grow['mapped_gene'],
        study=grow['study'],
        pubmed_id=grow['pubmed_id'],
        sample_size=grow['sample_size'],
    ) for grow in rows]


def _cited_in(conn, user_id, rsid: str, hidden: bool) -> list[CitedInsight]:
    """The person's insights whose sources cite `rsid` (HUD-367 "Cited in"):
    id, title, domain and tier, in the insights page's order. Only this
    person's rows; while APOE is not shown (hide or ask), every insight
    about APOE is dropped, exactly as /api/dna/insights drops it."""
    rsid = str(rsid or "").strip().lower()
    if not rsid:
        return []
    # A cheap text prefilter, then the exact match on each parsed source:
    # rs12 must not match rs123, and a wildcard in the text can only widen
    # the prefilter, never what is listed. Every column insight_is_apoe
    # reads is selected, or the disclosure filter would miss it.
    rows = conn.execute("""
        SELECT id, domain, title, verdict, summary, body, action, technical_detail, what_would_change,
               sources, data_refs, evidence_tier, apoe_disclosure_at_generation
        FROM dna_insights
        WHERE user_id = ? AND lower(sources) LIKE ?
        ORDER BY rank ASC, title ASC
    """, [user_id, f"%{rsid}%"]).fetchall()
    if hidden:
        rows = DISC.drop_apoe_insights(rows)
    out: list[CitedInsight] = []
    for r in rows:
        try:
            sources = json.loads(r["sources"]) if isinstance(r["sources"], str) else (r["sources"] or [])
        except (TypeError, ValueError):
            continue
        if not any(isinstance(s, dict) and str(s.get("rsid") or "").lower() == rsid for s in sources):
            continue
        out.append(CitedInsight(id=r["id"], title=r["title"], domain=r["domain"],
                                evidence_tier=r["evidence_tier"] or "T3"))
    return out


def _variant_detail(conn, user_id, where: str, params: list, label: str) -> VariantDetail:
    """The detail response for the one variant `where` selects."""
    hidden = DISC.apoe_hidden(conn, user_id)
    if hidden and DISC.rsid_is_apoe(conn, label):
        # Before the lookup: "no row" at rs429358 is an answer too.
        return _hidden_detail(rsid=str(label).lower())
    row = conn.execute(_DETAIL_SELECT + where, params).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Variant {label} not found")
    if hidden and DISC.is_apoe_site(row['chrom'], row['pos'], row['rsid'], row['ref']):
        return _hidden_detail(rsid=row['rsid'], chrom=row['chrom'], pos=row['pos'])

    categories = None
    if row['categories']:
        try:
            categories = json.loads(row['categories'])
        except json.JSONDecodeError:
            pass

    pharmgkb: list = []
    other_genotypes: list = []
    gwas: list = []
    if row['rsid']:
        # A sub-query failure is logged, never hidden: the page renders
        # without that section and the log says why.
        try:
            pharmgkb, other_genotypes = _pharmgkb_for(conn, user_id, row['rsid'])
        except Exception:
            logger.exception("PharmGKB annotations for %s failed", row['rsid'])
        try:
            gwas = _gwas_for(conn, user_id, row['rsid'])
        except Exception:
            logger.exception("GWAS annotations for %s failed", row['rsid'])

    cited: Optional[list] = None
    if row['rsid']:
        try:
            cited = _cited_in(conn, user_id, row['rsid'], hidden)
        except Exception:
            # Null, not []: "nothing cites it" would be a claim.
            logger.exception("Cited-in insights for %s failed", row['rsid'])

    detail = VariantDetail(
        **_provenance(row),
        id=row['id'],
        chrom=row['chrom'],
        pos=row['pos'],
        rsid=row['rsid'],
        ref=row['ref'],
        alt=row['alt'],
        genotype=row['genotype'],
        zygosity=row['zygosity'],
        depth=row['depth'],
        quality=row['qual'],
        allele_freq=row['allele_freq'],
        genotype_quality=row['genotype_quality'],
        filter=row['filter'],
        magnitude=row['magnitude'],
        repute=row['repute'],
        summary=row['summary'],
        magnitude_source=row['magnitude_source'],
        site_magnitude=row['site_magnitude'],
        gene=row['gene'],
        categories=categories,
        clinical_significance=row['clinical_significance'],
        clinvar_phenotype=row['clinvar_phenotype'],
        gene_symbol=row['gene_symbol'],
        review_status=row['review_status'],
        review_stars=row['review_stars'],
        last_evaluated=row['last_evaluated'],
        clinvar_gene=row['clinvar_gene'],
        clinvar_origin=row['clinvar_origin'],
        clinvar_id=row['clinvar_id'],
        pharmgkb_annotations=pharmgkb or None,
        other_genotypes=other_genotypes or None,
        gwas_annotations=gwas or None,
        cited_in=cited,
    )
    from ..services.site_calls import apoe_withheld_for, is_apoe_site
    if is_apoe_site(row['chrom'], row['pos'], row['rsid']) and apoe_withheld_for(conn, user_id):
        # APOE withheld (ε4-negative AncestryDNA file): no genotype and
        # nothing read from one — rs429358 T/T + rs7412 C/C is ε3/ε3.
        detail = detail.model_copy(update={
            "genotype": "./.", "alt": ".", "zygosity": "missing", "withheld": True,
            "magnitude": None, "repute": None, "summary": None, "magnitude_source": None,
            "clinical_significance": None, "clinvar_phenotype": None, "review_status": None,
            "review_stars": None, "pharmgkb_annotations": None, "other_genotypes": None,
            "gwas_annotations": None, "cited_in": None})
    return detail


@router.get("/rsid/{rsid}", response_model=VariantDetail)
def get_by_rsid(
    rsid: str,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get variant by rsID with full details. The lowest variant id at the
    rsID, so a multi-allelic site shows the same row every time."""
    return _variant_detail(
        conn, user.user_id,
        " WHERE v.user_id = ? AND v.rsid = ? ORDER BY v.id LIMIT 1",
        [user.user_id, rsid.lower()], rsid,
    )


@router.get("/notable")
def get_notable_findings(
    limit: int = Query(20, ge=1, le=100),
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get notable findings from all annotation sources combined.

    Takes top findings from each source to ensure diversity:
    - ClinVar pathogenic/likely pathogenic
    - SNPedia high magnitude (3.0+)
    - PharmGKB high evidence drug interactions
    - GWAS genome-wide significant associations
    """
    # Calculate per-source limits for diversity (roughly equal, with ClinVar getting priority)
    per_source = max(3, limit // 4)
    clinvar_limit = per_source + (limit % 4)  # Give remainder to ClinVar

    findings = []
    # APOE out of every source while it is not shown (HUD-66).
    hidden = DISC.apoe_hidden(conn, user.user_id)
    gate_cv = f" AND {DISC.exclude_sites_sql()} AND NOT {DISC.gene_sql('gene_symbol')}" if hidden else ""
    gate_v = _apoe_gate(conn, user.user_id) if hidden else ""
    gate_gwas = (gate_v + " AND NOT " + DISC.text_sql(("g.trait", "g.mapped_trait"))) if hidden else ""

    # 1. ClinVar Pathogenic variants (highest priority)
    from ..services.genome_views import own_clinvar
    clinvar_cursor = conn.execute("""
        -- Include exact allele matches even when the rsID is missing.
        SELECT variant_id AS id, chrom, pos, rsid, genotype, zygosity,
               clinical_significance, phenotype_list as phenotype,
               gene_symbol as gene, review_status, review_stars, last_evaluated,
               evidence_tier, tier_rule
        FROM """ + own_clinvar() + """
        WHERE user_id = ?
          AND clinical_significance LIKE '%athogenic%'
          AND clinical_significance NOT LIKE '%Conflicting%'
          AND COALESCE(zygosity, '') <> 'homozygous_ref'
          AND """ + reportable_sql() + gate_cv + """
        ORDER BY
            COALESCE(review_stars, 0) DESC,
            CASE WHEN clinical_significance LIKE '%Pathogenic%' AND clinical_significance NOT LIKE '%Likely%' THEN 0 ELSE 1 END,
            gene_symbol
        LIMIT ?
    """, [user.user_id, clinvar_limit])
    for row in clinvar_cursor:
        sig = row['clinical_significance'] or ''
        is_pathogenic = 'Pathogenic' in sig and 'Likely' not in sig
        # Evidence tier: an entry with no assertion criteria is listed, but
        # apart, and never scored like an expert-panel call.
        reviewed = (row['review_stars'] or 0) >= 1
        if reviewed:
            category = 'pathogenic' if is_pathogenic else 'likely_pathogenic'
            score = 9.5 if is_pathogenic else 8.5
        else:
            category = 'pathogenic_unreviewed'
            score = 5.0
        findings.append({
            'id': row['id'],
            'rsid': row['rsid'],
            'chrom': row['chrom'],
            'pos': row['pos'],
            'genotype': row['genotype'],
            'zygosity': row['zygosity'],
            'source': 'ClinVar',
            'category': category,
            'significance': sig,
            'review_status': row['review_status'],
            'review_stars': row['review_stars'],
            'last_evaluated': row['last_evaluated'],
            'evidence_tier': row['evidence_tier'] or tier_clinvar(sig, row['review_stars'], row['gene'])[0],
            'tier_rule': row['tier_rule'],
            'description': row['phenotype'],
            'gene': row['gene'],
            'score': score,
        })

    # 2. SNPedia high magnitude variants — the genotype page's magnitude for
    # the genotype carried; an rsID without a fetched genotype page has none.
    snpedia_cursor = conn.execute("""
        SELECT v.id, v.chrom, v.pos, v.rsid, COALESCE(m.user_genotype, v.genotype) AS genotype, v.zygosity,
               m.magnitude, m.repute, m.strand,
               COALESCE(m.summary, s.summary) AS summary, s.gene
        FROM variants v
        INNER JOIN snpedia_annotations s ON v.rsid = s.rsid
        INNER JOIN user_allele_matches m
          ON m.user_id = v.user_id AND m.source = 'snpedia' AND m.variant_id = v.id
        WHERE v.user_id = ? AND m.magnitude >= 3.0""" + gate_v + """
        ORDER BY m.magnitude DESC, m.repute = 'bad' DESC, v.id
        LIMIT ?
    """, [user.user_id, per_source])
    for row in snpedia_cursor:
        findings.append({
            'id': row['id'],
            'rsid': row['rsid'],
            'chrom': row['chrom'],
            'pos': row['pos'],
            'genotype': row['genotype'],
            'zygosity': row['zygosity'],
            'source': 'SNPedia',
            'category': row['repute'] or 'neutral',
            'significance': f"Magnitude {row['magnitude']:.1f}",
            'magnitude_source': 'genotype',
            'strand': row['strand'],
            'description': row['summary'],
            'gene': row['gene'],
            'score': row['magnitude'],
        })

    # 3. PharmGKB high-evidence drug interactions
    pharmgkb_cursor = conn.execute("""
        SELECT v.id, v.chrom, v.pos, v.rsid, COALESCE(m.user_genotype, v.genotype) AS genotype, v.zygosity,
               p.gene, p.drug, p.phenotype_category, p.evidence_level,
               COALESCE(m.annotation_text, p.phenotype) AS phenotype
        FROM variants v
        INNER JOIN pharmgkb_annotations p ON v.rsid = p.rsid
        LEFT JOIN user_allele_matches m
          ON m.user_id = v.user_id AND m.source = 'pharmgkb' AND m.source_id = p.id
        WHERE v.user_id = ? AND p.evidence_level IN ('1A', '1B', '2A', '2B')
          AND (m.id IS NOT NULL OR (""" + CARRIED + """ AND NOT EXISTS (
                SELECT 1 FROM pharmgkb_alleles a
                WHERE a.clinical_annotation_id = p.clinical_annotation_id AND a.genotype NOT LIKE '%*%')))""" + gate_v + """
        ORDER BY
            CASE p.evidence_level WHEN '1A' THEN 0 WHEN '1B' THEN 1 WHEN '2A' THEN 2 WHEN '2B' THEN 3 ELSE 4 END,
            p.drug
        LIMIT ?
    """, [user.user_id, per_source])
    for row in pharmgkb_cursor:
        level = row['evidence_level'] or ''
        score = {'1A': 9.0, '1B': 8.0, '2A': 7.0, '2B': 6.0}.get(level, 5.0)
        findings.append({
            'id': row['id'],
            'rsid': row['rsid'],
            'chrom': row['chrom'],
            'pos': row['pos'],
            'genotype': row['genotype'],
            'zygosity': row['zygosity'],
            'source': 'PharmGKB',
            'category': row['phenotype_category'] or 'drug_interaction',
            'significance': f"Level {level} - {row['drug']}",
            'description': row['phenotype'],
            'gene': row['gene'],
            'score': score,
        })

    # 4. GWAS highly significant associations (p < 5e-8 genome-wide significance)
    # Only associations whose risk allele is carried (user_allele_matches).
    gwas_cursor = conn.execute("""
        SELECT v.id, v.chrom, v.pos, v.rsid, m.user_genotype AS genotype, v.zygosity,
               m.source_allele AS risk_allele, m.copies AS risk_copies, m.strand,
               g.trait, g.mapped_trait, g.p_value, g.or_beta, g.gene, g.mapped_gene,
               g.effect_type, g.effect_direction, g.odds_ratio, g.beta, g.beta_unit,
               g.first_author, g.date, g.pubmed_id, g.ci_95
        FROM user_allele_matches m
        JOIN gwas_associations g ON g.id = m.source_id
        JOIN variants v ON v.id = m.variant_id
        WHERE m.user_id = ? AND m.source = 'gwas' AND m.copies >= 1 AND g.p_value < 5e-8""" + gate_gwas + """
        ORDER BY m.copies DESC, g.p_value ASC
        LIMIT ?
    """, [user.user_id, per_source])
    for row in gwas_cursor:
        p_val = row['p_value']
        # Score based on -log10(p_value), scaled to 0-10
        if p_val and p_val > 0:
            score = min(10.0, -math.log10(p_val) / 30 * 10)
        else:
            score = 5.0
        findings.append({
            'id': row['id'],
            'rsid': row['rsid'],
            'chrom': row['chrom'],
            'pos': row['pos'],
            'genotype': row['genotype'],
            'zygosity': row['zygosity'],
            'source': 'GWAS',
            'category': 'trait_association',
            'significance': f"p={p_val:.2e}" if p_val else None,
            'risk_allele': row['risk_allele'],
            'risk_copies': row['risk_copies'],
            'description': f"{row['mapped_trait'] or row['trait']} — "
                           f"{dosage_phrase(row['risk_copies'], row['strand'])} ({row['risk_allele']})"
                           + (f", {effect_phrase(dict(row))}" if row['or_beta'] is not None else ""),
            'gene': row['mapped_gene'] or row['gene'],
            'score': score,
        })

    # Sort all findings by score descending (already limited per source for diversity)
    findings.sort(key=lambda x: x['score'], reverse=True)
    if hidden:
        findings = DISC.drop_apoe(findings)

    return {'data': findings, 'total': len(findings), 'apoe_hidden': hidden or None}


@router.get("/pharmacogenomics/list")
def get_pharmacogenomic_variants(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    drug: Optional[str] = Query(None, description="Filter by drug name"),
    gene: Optional[str] = Query(None, description="Filter by gene name"),
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get variants with PharmGKB drug interaction annotations."""
    # Per-genotype text and the person's letters ride along from
    # user_allele_matches; an annotation that has genotype rows but none
    # for this genotype does not apply and is left out.
    applies = """
          AND (m.id IS NOT NULL OR (""" + CARRIED + """ AND NOT EXISTS (
                SELECT 1 FROM pharmgkb_alleles a
                WHERE a.clinical_annotation_id = p.clinical_annotation_id AND a.genotype NOT LIKE '%*%')))
    """
    query = """
        SELECT v.id, v.chrom, v.pos, v.rsid, v.ref, v.alt, v.qual,
               v.genotype, v.zygosity, v.depth,
               m.user_genotype, m.source_genotype AS pharmgkb_genotype,
               m.annotation_text AS genotype_text, m.strand,
               p.gene, p.drug, p.phenotype_category, p.significance,
               p.phenotype, p.evidence_level, p.summary
        FROM variants v
        INNER JOIN pharmgkb_annotations p ON v.rsid = p.rsid
        LEFT JOIN user_allele_matches m
          ON m.user_id = v.user_id AND m.source = 'pharmgkb' AND m.source_id = p.id
        WHERE v.user_id = ?
    """ + applies + _apoe_gate(conn, user.user_id)
    count_query = """
        SELECT COUNT(*) as count
        FROM variants v
        INNER JOIN pharmgkb_annotations p ON v.rsid = p.rsid
        LEFT JOIN user_allele_matches m
          ON m.user_id = v.user_id AND m.source = 'pharmgkb' AND m.source_id = p.id
        WHERE v.user_id = ?
    """ + applies + _apoe_gate(conn, user.user_id)

    params = [user.user_id]

    if drug:
        query += " AND p.drug LIKE ?"
        count_query += " AND p.drug LIKE ?"
        params.append(f"%{drug}%")

    if gene:
        query += " AND p.gene LIKE ?"
        count_query += " AND p.gene LIKE ?"
        params.append(f"%{gene}%")

    query += " ORDER BY p.evidence_level, p.drug"

    offset = (page - 1) * page_size
    query += " LIMIT ? OFFSET ?"

    cursor = conn.execute(count_query, params)
    total = cursor.fetchone()['count']

    cursor = conn.execute(query, params + [page_size, offset])
    rows = cursor.fetchall()

    data = []
    for row in rows:
        data.append({
            'id': row['id'],
            'chrom': row['chrom'],
            'pos': row['pos'],
            'rsid': row['rsid'],
            'ref': row['ref'],
            'alt': row['alt'],
            'genotype': row['genotype'],
            'zygosity': row['zygosity'],
            'gene': row['gene'],
            'drug': row['drug'],
            'phenotype_category': row['phenotype_category'],
            'significance': row['significance'],
            'phenotype': row['phenotype'],
            'evidence_level': row['evidence_level'],
            'summary': row['summary'],
            'user_genotype': row['user_genotype'],
            'pharmgkb_genotype': row['pharmgkb_genotype'],
            'genotype_text': row['genotype_text'],
            'strand': row['strand'],
        })

    return {
        'data': data,
        'total': total,
        'page': page,
        'page_size': page_size,
        'has_more': (page * page_size) < total,
    }


@router.get("/gwas/list")
def get_gwas_variants(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    trait: Optional[str] = Query(None, description="Filter by trait/disease"),
    gene: Optional[str] = Query(None, description="Filter by gene name"),
    min_p_value: Optional[float] = Query(None, description="Maximum p-value"),
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get variants with GWAS Catalog trait associations."""
    # The risk allele on the forward strand and how many copies are
    # carried come from user_allele_matches; an association whose allele
    # fits neither strand has no match row and is left out, one without a
    # reported risk allele ("rs123-?") is kept with copies unknown. That
    # "?" is spelled chr(63): the connection wrapper turns every literal
    # "?" into a bind placeholder, and this endpoint 500'd for a day
    # because of it.
    query = """
        SELECT v.id, v.chrom, v.pos, v.rsid, v.ref, v.alt, v.qual,
               v.genotype, v.zygosity, v.depth,
               m.user_genotype, m.source_allele AS risk_base, m.copies AS risk_copies, m.strand,
               g.trait, g.mapped_trait, g.p_value, g.or_beta, g.effect_type, g.effect_direction,
               g.odds_ratio, g.beta, g.beta_unit, g.first_author, g.date,
               g.risk_allele, g.gene, g.mapped_gene, g.study, g.pubmed_id
        FROM variants v
        INNER JOIN gwas_associations g ON v.rsid = g.rsid
        LEFT JOIN user_allele_matches m
          ON m.user_id = v.user_id AND m.source = 'gwas' AND m.source_id = g.id
        WHERE v.user_id = ?
          AND (m.id IS NOT NULL OR (""" + CARRIED + """ AND (g.risk_allele IS NULL OR right(g.risk_allele, 2) = ('-' || chr(63)))))
    """
    count_query = """
        SELECT COUNT(*) as count
        FROM variants v
        INNER JOIN gwas_associations g ON v.rsid = g.rsid
        LEFT JOIN user_allele_matches m
          ON m.user_id = v.user_id AND m.source = 'gwas' AND m.source_id = g.id
        WHERE v.user_id = ?
          AND (m.id IS NOT NULL OR (""" + CARRIED + """ AND (g.risk_allele IS NULL OR right(g.risk_allele, 2) = ('-' || chr(63)))))
    """

    params = [user.user_id]
    if DISC.apoe_hidden(conn, user.user_id):
        gate = _apoe_gate(conn, user.user_id) + " AND NOT " + DISC.text_sql(("g.trait", "g.mapped_trait"))
        query += gate
        count_query += gate

    if trait:
        query += " AND (g.trait LIKE ? OR g.mapped_trait LIKE ?)"
        count_query += " AND (g.trait LIKE ? OR g.mapped_trait LIKE ?)"
        params.extend([f"%{trait}%", f"%{trait}%"])

    if gene:
        query += " AND (g.gene LIKE ? OR g.mapped_gene LIKE ?)"
        count_query += " AND (g.gene LIKE ? OR g.mapped_gene LIKE ?)"
        params.extend([f"%{gene}%", f"%{gene}%"])

    if min_p_value is not None:
        query += " AND g.p_value <= ?"
        count_query += " AND g.p_value <= ?"
        params.append(min_p_value)

    query += " ORDER BY m.copies DESC NULLS LAST, g.p_value ASC NULLS LAST"

    offset = (page - 1) * page_size
    query += " LIMIT ? OFFSET ?"

    cursor = conn.execute(count_query, params)
    total = cursor.fetchone()['count']

    cursor = conn.execute(query, params + [page_size, offset])
    rows = cursor.fetchall()

    data = []
    for row in rows:
        data.append({
            'id': row['id'],
            'chrom': row['chrom'],
            'pos': row['pos'],
            'rsid': row['rsid'],
            'ref': row['ref'],
            'alt': row['alt'],
            'genotype': row['genotype'],
            'zygosity': row['zygosity'],
            'user_genotype': row['user_genotype'],
            'risk_base': row['risk_base'],
            'risk_copies': row['risk_copies'],
            'strand': row['strand'],
            'trait': row['trait'],
            'mapped_trait': row['mapped_trait'],
            'p_value': row['p_value'],
            'or_beta': row['or_beta'],
            'effect_type': row['effect_type'],
            'effect_direction': row['effect_direction'],
            'odds_ratio': row['odds_ratio'],
            'beta': row['beta'],
            'beta_unit': row['beta_unit'],
            'first_author': row['first_author'],
            'date': row['date'],
            'risk_allele': row['risk_allele'],
            'gene': row['gene'],
            'mapped_gene': row['mapped_gene'],
            'study': row['study'],
            'pubmed_id': row['pubmed_id'],
        })

    return {
        'data': data,
        'total': total,
        'page': page,
        'page_size': page_size,
        'has_more': (page * page_size) < total,
    }


# =============================================================================
# VARIANT BY ID (catch-all route - must be last!)
# =============================================================================

@router.get("/{variant_id}", response_model=VariantDetail)
def get_variant(
    variant_id: int,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Get variant by ID with full details."""
    return _variant_detail(
        conn, user.user_id,
        " WHERE v.user_id = ? AND v.id = ?",
        [user.user_id, variant_id], str(variant_id),
    )
