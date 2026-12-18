"""Whole-genome overview API for the /genome karyotype view (#50).

Two read endpoints, both GRCh38 (the build the WGS call set + ClinVar import
use). Positions for the highlight layer always come from the user's own
`variants` rows (authoritative for what they actually carry) joined to the
annotation tables on rsid — never from the annotation tables' own coordinates.
"""

import json
import logging

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..database import get_db_context
from ..auth.dependencies import require_auth, require_operator, User
from ..utils.http_cache import private_etag_response
from ..services.clinvar_rules import ARRAY_ROW_LABEL, PATHOGENIC_SQL, UNCONFIRMED_HEADER
from ..services.genome_sources import carries_alt_sql
from ..services.genome_views import own_clinvar, own_density

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/genome", tags=["genome"])

# The 24 primary assemblies — everything else (alt/random/unplaced contigs like
# chr14_GL000225v1_random) is excluded from the karyotype.
PRIMARY_CHROMS = [f"chr{i}" for i in range(1, 23)] + ["chrX", "chrY"]

# ClinVar significance strings that count as the "pathogenic" highlight layer.
#
# Applied against `user_clinvar_variants`, which materialises the whole
# variant/ClinVar intersection (m069) so the 5M-row join happens once at refresh
# rather than per request. The filter itself is still applied here, so changing
# this list takes effect without a rebuild.
PATHOGENIC_SIGNIFICANCE = (
    "Pathogenic",
    "Likely pathogenic",
    "Pathogenic/Likely pathogenic",
)

# Always-on curated set so the view is immediately meaningful regardless of the
# magnitude threshold. Only variants identified by a specific rsID can be placed
# as a point marker; gene-level seeds without a single rsID (COL5A1, FKBP5, …)
# are surfaced through the magnitude/ClinVar layers instead.
CURATED_SEED = {
    "rs225014": "DIO2 Thr92Ala",
    "rs1006737": "CACNA1C",
    "rs6265": "BDNF Val66Met",
    "rs10149470": "BAG5 region",
    "rs10141157": "BAG5 region",
}

DEFAULT_MAGNITUDE = 3.0

# What a primary genome is, on every genome response (spec §5). Additive:
# existing keys stay as they were.
SOURCE_FIELDS = ("id", "kind", "vendor", "chip", "build_in", "build_out", "counts", "coverage",
                 "concordance", "sex_inferred", "is_primary", "imported_at", "superseded_at", "job_id")


def _genome(conn, user_id) -> dict:
    """The `genome` object for a response; never raises (a response without
    provenance is better than no response)."""
    from ..services.genome_sources import genome_field
    try:
        return genome_field(conn, user_id)
    except Exception:  # noqa: BLE001
        logger.debug("genome field unavailable", exc_info=True)
        return {"source": None, "vendor": None, "chip": None, "build_original": None,
                "sites_assayed": None, "primary": False, "label": None}


def _with_genome(payload, user_id):
    """Add `genome` to a dict response (lists and other shapes pass through)."""
    if isinstance(payload, dict) and "genome" not in payload:
        with get_db_context() as conn:
            payload = {**payload, "genome": _genome(conn, user_id)}
    return payload


def _hidden_rows(conn, user_id) -> dict:
    """While APOE is not shown, what the person's rows at hidden positions
    add to a stored count: their number by call kind, and by (chrom, 1 Mb
    bin) over the carried calls (HUD-109 review: counts). Every hidden row
    is on chr19, so the scan is the APOE neighborhood, not the genome."""
    from ..services.disclosure import site_sql
    gate = site_sql("v", ref=True)
    r = conn.execute(f"""
        SELECT COUNT(*) AS rows,
               COUNT(*) FILTER (WHERE {carries_alt_sql('v')}) AS variant_calls,
               COUNT(*) FILTER (WHERE v.zygosity = 'homozygous_ref') AS reference_calls,
               COUNT(*) FILTER (WHERE v.zygosity = 'missing' OR v.genotype LIKE '%.%') AS no_calls
        FROM variants v WHERE v.user_id = ? AND v.chrom IN ('chr19', '19') AND {gate}""", [user_id]).fetchone()
    bins = {(b["chrom"], int(b["bin_start"])): int(b["n"]) for b in conn.execute(f"""
        SELECT v.chrom, (v.pos / 1000000) * 1000000 AS bin_start, COUNT(*) AS n
        FROM variants v WHERE v.user_id = ? AND v.chrom IN ('chr19', '19') AND {carries_alt_sql('v')} AND {gate}
        GROUP BY v.chrom, (v.pos / 1000000) * 1000000""", [user_id]).fetchall()}
    return {"calls": {k: int(v or 0) for k, v in dict(r).items()} if r else {}, "bins": bins}


def _json(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def _marked(v) -> bool:
    """A stored count or concordance computed without the hidden positions."""
    v = _json(v)
    return isinstance(v, dict) and bool(v.get("apoe_excluded"))


def _withhold(counts: Optional[dict], keys) -> Optional[dict]:
    if not isinstance(counts, dict):
        return counts
    return {**counts, **{k: None for k in keys if k in counts}}


def _less(counts: Optional[dict], hidden: dict, mapping: dict) -> Optional[dict]:
    """A stored count dict with the hidden rows taken out."""
    if not isinstance(counts, dict):
        return counts
    out = dict(counts)
    for key, src in mapping.items():
        if isinstance(out.get(key), (int, float)) and not isinstance(out.get(key), bool):
            out[key] = max(0, int(out[key]) - int(hidden.get(src) or 0))
    return out


def _public_source(row: dict) -> dict:
    """A genome_sources row as the API returns it: no file paths or hashes
    beyond what identifies the import (sha256 is kept; it is not a path).
    The AncestryDNA APOE marker is taken out: it says the result is
    ε4-negative (HUD-66, disclosure.scrub_source)."""
    from ..services.disclosure import scrub_source
    row = scrub_source(row)
    out = {k: row.get(k) for k in SOURCE_FIELDS}
    out["file_sha256"] = row.get("file_sha256")
    return out


def _source_call_counts(conn, user_id, primary: dict) -> Optional[dict]:
    """The primary genome's {rows, variant_calls, reference_calls, no_calls}:
    stored on the source row at load time (genome_store.CallTally). A
    source loaded before m159 (or a legacy genome with no source row) has
    none; it is counted once here and, when there is a row to hold it,
    stored, so the scan happens once per genome rather than per request."""
    stored = primary.get("call_counts")
    if isinstance(stored, str):
        try:
            stored = json.loads(stored)
        except ValueError:
            stored = None
    if stored:
        return dict(stored)
    # Counted, like every stored count since HUD-109, without the rows at
    # the positions hidden with APOE, and marked so.
    from ..services.disclosure import exclude_sites_sql
    r = conn.execute(
        f"""SELECT COUNT(*) AS rows,
                   COUNT(*) FILTER (WHERE {carries_alt_sql()}) AS variant_calls,
                   COUNT(*) FILTER (WHERE zygosity = 'homozygous_ref') AS reference_calls,
                   COUNT(*) FILTER (WHERE zygosity = 'missing' OR genotype LIKE '%.%') AS no_calls
            FROM variants WHERE user_id = ? AND {exclude_sites_sql(ref=True)}""", [user_id]).fetchone()
    counts = {k: int(v or 0) for k, v in dict(r).items()} if r else None
    if counts:
        counts["apoe_excluded"] = True
    if counts and primary.get("id"):
        try:
            conn.execute("UPDATE genome_sources SET call_counts = ? WHERE id = ? AND user_id = ? "
                         "AND call_counts IS NULL", [json.dumps(counts), primary["id"], user_id])
            conn.commit()
        except Exception:  # noqa: BLE001 — a cache write must not fail the read
            logger.debug("call_counts backfill failed", exc_info=True)
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
    return counts


@router.get("/source")
def get_genome_source(user: User = Depends(require_auth)) -> dict:
    """The person's primary genome and every import behind it (genome_sources):
    kind, vendor, chip, the build it arrived on and the one stored, the
    import's counts, coverage and concordance. `coverage` summarizes the
    primary genome: for an array, the sites assayed; for whole-genome data,
    the calls on record."""
    from ..services.genome_sources import list_sources, primary_source
    with get_db_context() as conn:
        primary = primary_source(conn, user.user_id)
        sources = list_sources(conn, user.user_id)
        genome = _genome(conn, user.user_id)
        counts = _source_call_counts(conn, user.user_id, primary) if primary else None
        # Counts stored before HUD-109 include the rows at hidden positions
        # (no `apoe_excluded` marker). While APOE is not shown: the primary
        # genome's are corrected from its rows (the call kinds too — on a
        # chip an ε4 site is a variant call for one person and a reference
        # call for another); an earlier import's, whose rows are gone, are
        # withheld, and so is an unmarked concordance.
        from ..services.disclosure import apoe_hidden
        if primary and apoe_hidden(conn, user.user_id):
            h = None
            if not _marked(counts):
                h = h or _hidden_rows(conn, user.user_id)["calls"]
                counts = _less(counts, h, {k: k for k in ("rows", "variant_calls", "reference_calls", "no_calls")})
            fixed = []
            for src in [primary] + list(sources):
                src = dict(src)
                if not _marked(src.get("counts")):
                    if src.get("is_primary"):
                        h = h or _hidden_rows(conn, user.user_id)["calls"]
                        src["counts"] = _less(_json(src.get("counts")), h, {"stored": "rows"})
                    else:
                        src["counts"] = _withhold(_json(src.get("counts")), ("stored",))
                if src.get("concordance") and not _marked(src.get("concordance")):
                    src["concordance"] = None
                fixed.append(src)
            primary, sources = fixed[0], fixed[1:]
    coverage = None
    if primary:
        c = dict(counts) if counts else {}
        coverage = {
            "assay": "array" if primary.get("kind") == "array" else "wgs",
            "sites_assayed": genome.get("sites_assayed"),
            "rows": c.get("rows"),
            "variant_calls": c.get("variant_calls"),
            "reference_calls": c.get("reference_calls"),
            "no_calls": c.get("no_calls"),
            **({k: v for k, v in (primary.get("coverage") or {}).items()
                if k not in ("rows", "variant_calls", "reference_calls", "no_calls", "apoe_withheld")}),
        }
    return {
        "genome": genome,
        "primary": _public_source(primary) if primary else None,
        "sources": [_public_source(r) for r in sources],
        "coverage": coverage,
    }


@router.get("/clinvar-coverage")
def get_clinvar_coverage(user: User = Depends(require_auth)) -> dict:
    """For the ClinicalFindings page: on an array genome, how many ClinVar
    P/LP sites the chip assayed, and the P/LP chip calls that fail the
    frequency gate ("Unconfirmed chip calls", spec §4.6). On whole-genome
    data, `assay` is 'wgs' and the rest is empty."""
    from ..services.genome_sources import clinvar_coverage, is_array, primary_source
    with get_db_context() as conn:
        primary = primary_source(conn, user.user_id)
        genome = _genome(conn, user.user_id)
        if not is_array(primary):
            return {"genome": genome, "assay": "wgs" if primary else None, "assayed": None, "total": None,
                    "label": None, "unconfirmed_chip_calls": [], "unconfirmed_header": None,
                    "row_label": None}
        cov = clinvar_coverage(conn, user.user_id)
        rows = conn.execute(
            """
            SELECT rsid, chrom, pos, ref, alt, genotype, zygosity, clinical_significance,
                   review_stars, gene_symbol, phenotype_list, max_af
            FROM """ + own_clinvar() + """
            WHERE user_id = %s AND confirmation = 'array_unconfirmed' AND review_stars >= 1
              AND """ + PATHOGENIC_SQL + """
            ORDER BY chrom, pos
            """, (user.user_id,)).fetchall()
    unconfirmed = [dict(r, gene=r["gene_symbol"], confirmation="array_unconfirmed",
                        confirmation_label=ARRAY_ROW_LABEL) for r in rows]
    from ..services.disclosure import apoe_hidden, drop_apoe
    with get_db_context() as conn:
        if apoe_hidden(conn, user.user_id):
            unconfirmed = drop_apoe(unconfirmed)
    return {"genome": genome, "assay": "array", **cov, "unconfirmed_chip_calls": unconfirmed,
            "unconfirmed_header": UNCONFIRMED_HEADER, "row_label": ARRAY_ROW_LABEL}


@router.get("/density")
def get_density(
    request: Request = None,
    bin: int = Query(1_000_000, ge=1_000_000, le=25_000_000,
                     description="Bin width in bp (multiple of 1 Mb)"),
    user: User = Depends(require_auth),
):
    """Per-chromosome variant density, pre-aggregated into 1 Mb bins by the
    `variant_density_1mb` materialized view. Wider bins are rolled up from the
    1 Mb buckets in-query so the full table is never scanned live."""
    factor = max(1, bin // 1_000_000)
    width = factor * 1_000_000
    with get_db_context() as conn:
        rows = conn.execute(
            """
            SELECT chrom,
                   (bin_start / %s) * %s AS bin_start,
                   SUM(count)::int AS count
            FROM """ + own_density() + """
            WHERE user_id = %s AND chrom = ANY(%s)
            GROUP BY chrom, (bin_start / %s) * %s
            ORDER BY chrom, bin_start
            """,
            (width, width, user.user_id, PRIMARY_CHROMS, width, width),
        ).fetchall()
        genome = _genome(conn, user.user_id)
        # The 1 Mb bins around APOE count the hidden rows too: take them out
        # while APOE is not shown (HUD-109), so the shading is the same for
        # an ε4/ε4 genome as for an ε3/ε3 one.
        from ..services.disclosure import apoe_hidden
        less: dict = {}
        hidden = apoe_hidden(conn, user.user_id)
        if hidden:
            for (chrom, b), n in _hidden_rows(conn, user.user_id)["bins"].items():
                key = (chrom, (b // width) * width)
                less[key] = less.get(key, 0) + n
    payload = {
        "bin": width,
        "bins": [
            {"chrom": r["chrom"], "bin_start": r["bin_start"],
             "count": max(0, r["count"] - less.get((r["chrom"], int(r["bin_start"])), 0))}
            for r in rows
        ],
        "genome": genome,
    }
    return private_etag_response(
        request,
        payload,
        scope=("genome_density", user.user_id, width, hidden),
    )


def _tier(magnitude) -> int:
    """Marker-size tier from SNPedia magnitude (1–4)."""
    if magnitude is None:
        return 1
    if magnitude >= 4:
        return 4
    if magnitude >= 3:
        return 3
    if magnitude >= 2:
        return 2
    return 1


@router.get("/highlights")
def get_highlights(
    request: Request = None,
    min_magnitude: float = Query(DEFAULT_MAGNITUDE, ge=0,
                                 description="SNPedia magnitude floor for the high-impact layer"),
    user: User = Depends(require_auth),
):
    """The 'variants that matter' layer: ClinVar pathogenic calls the user
    carries, high-magnitude SNPedia hits, and the always-on curated seed set —
    merged by rsID, positioned from the user's own variant rows."""
    owner_id = user.user_id
    merged: dict[str, dict] = {}

    def _slot(rsid, chrom, pos, zygosity) -> dict:
        m = merged.get(rsid)
        if m is None:
            m = {
                "rsid": rsid, "chrom": chrom, "pos": pos, "zygosity": zygosity,
                "sources": [], "category": None, "color": "grey", "tier": 1,
                "magnitude": None, "repute": None, "clinical_significance": None,
                "gene": None, "summary": None, "label": None,
                "magnitude_source": None,
            }
            merged[rsid] = m
        return m

    with get_db_context() as conn:
        # ClinVar pathogenic layer (red), read from the materialized view,
        # which matches on the exact allele (m124) — and only entries with
        # assertion criteria: a no-criteria 2001 submission is not a red pin.
        # Avoid scanning every variant on each request.
        # genome_clinvar_hits holds the same rows precomputed; refresh it after
        # a genome import via POST /api/genome/refresh. See m068.
        # Only calls that carry the allele are in the view (m156). A chip
        # call that fails the frequency gate (confirmation =
        # 'array_unconfirmed', spec §4.6) is not a pin: it goes to
        # `unconfirmed_chip_calls` under its own header.
        unconfirmed: list[dict] = []
        for r in conn.execute(
            """
            SELECT rsid, chrom, pos, ref, alt, genotype, zygosity,
                   clinical_significance, review_stars, gene_symbol, phenotype_list,
                   confirmation, max_af
            FROM """ + own_clinvar() + """
            WHERE user_id = %s AND chrom = ANY(%s)
              AND review_stars >= 1
              AND """ + PATHOGENIC_SQL + """
            """,
            (owner_id, PRIMARY_CHROMS),
        ).fetchall():
            if r.get("confirmation") == "array_unconfirmed":
                unconfirmed.append({
                    "rsid": r["rsid"], "chrom": r["chrom"], "pos": r["pos"], "ref": r["ref"],
                    "alt": r["alt"], "genotype": r["genotype"], "zygosity": r["zygosity"],
                    "clinical_significance": r["clinical_significance"],
                    "review_stars": r["review_stars"], "gene": r["gene_symbol"],
                    "max_af": r.get("max_af"), "confirmation": "array_unconfirmed",
                    "confirmation_label": ARRAY_ROW_LABEL,
                })
                continue
            if not r["rsid"]:
                continue
            m = _slot(r["rsid"], r["chrom"], r["pos"], r["zygosity"])
            if r.get("confirmation") == "array":
                m["confirmation"] = "array"
                m["confirmation_label"] = ARRAY_ROW_LABEL
            m["sources"].append("clinvar")
            m["category"] = "pathogenic"
            m["color"] = "red"
            m["tier"] = max(m["tier"], 3)
            m["clinical_significance"] = r["clinical_significance"]
            m["gene"] = m["gene"] or r["gene_symbol"]
            m["summary"] = m["summary"] or r["phenotype_list"]

        # High-magnitude SNPedia layer (repute → color). The magnitude is the
        # genotype-specific one from user_allele_matches when the binding
        # layer has it; the rsID-level snpedia_annotations value is a
        # fallback on its way out (audit H6: it is one genotype's number
        # stored at the rsID), and the row says which one it used.
        for r in conn.execute(
            """
            SELECT v.rsid, v.chrom, v.pos, v.zygosity,
                   m.magnitude AS magnitude,
                   CASE WHEN m.magnitude IS NOT NULL THEN 'match'
                        WHEN s.magnitude IS NOT NULL THEN 'annotation' END AS magnitude_source,
                   m.repute AS repute,
                   COALESCE(m.summary, s.summary) AS summary, s.gene
            FROM variants v
            JOIN snpedia_annotations s ON v.rsid = s.rsid
            LEFT JOIN user_allele_matches m
              ON m.user_id = v.user_id AND m.source = 'snpedia' AND m.variant_id = v.id
            WHERE v.user_id = %s AND v.chrom = ANY(%s)
              AND m.magnitude >= %s
              AND """ + carries_alt_sql("v") + """
            """,
            (owner_id, PRIMARY_CHROMS, min_magnitude),
        ).fetchall():
            if not r["rsid"]:
                continue
            m = _slot(r["rsid"], r["chrom"], r["pos"], r["zygosity"])
            m["sources"].append("snpedia")
            m["magnitude"] = r["magnitude"]
            m["magnitude_source"] = r["magnitude_source"]
            m["repute"] = r["repute"]
            m["gene"] = m["gene"] or r["gene"]
            m["summary"] = m["summary"] or r["summary"]
            m["tier"] = max(m["tier"], _tier(r["magnitude"]))
            if m["category"] != "pathogenic":
                m["category"] = "high_magnitude"
                m["color"] = {"good": "green", "bad": "red"}.get(
                    (r["repute"] or "").lower(), "grey"
                )

        # Curated seed set — always included, even below the magnitude floor.
        # Same magnitude rule as the layer above: the genotype-specific
        # match first, the rsID-level annotation only as a flagged fallback.
        for r in conn.execute(
            """
            SELECT v.rsid, v.chrom, v.pos, v.zygosity,
                   m.magnitude AS magnitude,
                   CASE WHEN m.magnitude IS NOT NULL THEN 'match'
                        WHEN s.magnitude IS NOT NULL THEN 'annotation' END AS magnitude_source,
                   m.repute AS repute,
                   COALESCE(m.summary, s.summary) AS summary, s.gene,
                   c.clinical_significance, c.gene_symbol
            FROM variants v
            LEFT JOIN snpedia_annotations s ON v.rsid = s.rsid
            LEFT JOIN user_allele_matches m
              ON m.user_id = v.user_id AND m.source = 'snpedia' AND m.variant_id = v.id
            LEFT JOIN clinvar_annotations c ON v.chrom = c.chrom AND v.pos = c.pos AND v.ref = c.ref AND v.alt = c.alt
            WHERE v.user_id = %s AND v.rsid = ANY(%s)
              AND """ + carries_alt_sql("v") + """
            """,
            (owner_id, list(CURATED_SEED.keys())),
        ).fetchall():
            if not r["rsid"]:
                continue
            m = _slot(r["rsid"], r["chrom"], r["pos"], r["zygosity"])
            m["sources"].append("curated")
            m["label"] = CURATED_SEED.get(r["rsid"])
            if r["magnitude"] is not None:
                if m["magnitude"] is None:
                    m["magnitude"] = r["magnitude"]
                    m["magnitude_source"] = r["magnitude_source"]
                m["repute"] = m["repute"] or r["repute"]
                m["tier"] = max(m["tier"], _tier(r["magnitude"]))
            m["gene"] = m["gene"] or r["gene"] or r["gene_symbol"]
            m["summary"] = m["summary"] or r["summary"]
            m["clinical_significance"] = m["clinical_significance"] or r["clinical_significance"]
            if m["category"] is None:
                m["category"] = "curated"
                m["color"] = "purple"

        genome = _genome(conn, owner_id)
        from ..services.disclosure import apoe_hidden, drop_apoe
        hidden = apoe_hidden(conn, owner_id)

    highlights = sorted(merged.values(), key=lambda h: (h["chrom"], h["pos"]))
    if hidden:
        highlights, unconfirmed = drop_apoe(highlights), drop_apoe(unconfirmed)
    unconfirmed.sort(key=lambda h: (h["chrom"], h["pos"]))
    payload = {
        "count": len(highlights),
        "min_magnitude": min_magnitude,
        "highlights": highlights,
        "unconfirmed_chip_calls": unconfirmed,
        "unconfirmed_header": UNCONFIRMED_HEADER if unconfirmed else None,
        "genome": genome,
    }
    return private_etag_response(
        request,
        payload,
        scope=("genome_highlights", owner_id, min_magnitude, hidden),
    )


@router.get("/prs")
def get_prs(user: User = Depends(require_auth), panel: str = "all", include_superseded: bool = False) -> dict:
    """The stored polygenic score panel (prs_scores, written by the `prs`
    pipeline stage): per score the raw value, z, ancestry-adjusted
    percentile, the method that calibrated it, reference and score
    versions, coverage and its flag, portability against the training
    ancestry, the evidence tier and a histogram of the reference with the
    person's bin. When the stage has not run for this genome yet it runs
    now, so a genome never shows the previous genome's scores."""
    from ..services import prs_stage
    with get_db_context() as conn:
        why = prs_stage.needs_rerun(conn, user.user_id)
        has_genome = conn.execute("SELECT 1 FROM variants WHERE user_id = ? LIMIT 1", [user.user_id]).fetchone()
        if why and has_genome:
            prs_stage.run_prs_stage(conn, user.user_id, reason=why)
        panels = None if panel == "all" else tuple(p.strip() for p in panel.split(",") if p.strip())
        stored = prs_stage.load_scores(conn, user.user_id, panels=panels, include_superseded=include_superseded)
        genome = _genome(conn, user.user_id)
        if stored is None:
            from ..services import prs_scoring
            stored = prs_scoring.compute_all(conn, user.user_id)
        if isinstance(stored, dict):
            stored = {**stored, "genome": genome}
        return stored


@router.get("/prs/context")
def get_prs_context(user: User = Depends(require_auth)) -> dict:
    """HUD-330: for each served polygenic score at or above the 90th
    percentile, the absolute risk beside it, what the percentile does not
    mean, the modifiable factors with the person's own values, and one
    routine action. Keyed by PGS id; empty when nothing qualifies."""
    from ..services import percentile_context
    with get_db_context() as conn:
        return percentile_context.build(conn, user.user_id)


@router.post("/prs/refresh")
def refresh_prs(user: User = Depends(require_operator)) -> dict:
    """Re-run the `prs` stage for this person now (operator)."""
    from ..services import prs_stage
    from ..services.genome_brief import invalidate_inputs_hash_cache
    with get_db_context() as conn:
        out = prs_stage.run_prs_stage(conn, user.user_id, reason="manual refresh")
    invalidate_inputs_hash_cache(user.user_id)
    return out


@router.post("/refresh")
def refresh_density(user: User = Depends(require_operator)) -> dict:
    """Manually rebuild the views derived from `variants`.

    The importers call this themselves now, so this is a repair hatch — for a
    genome loaded before the refresh was wired in, or one imported by a route
    that bypasses the pipeline.
    """
    from ..services.genome_brief import invalidate_inputs_hash_cache
    from ..services.genome_views import refresh_genome_views
    results = refresh_genome_views()
    invalidate_inputs_hash_cache()
    return {"success": all(v is not None for v in results.values()), "refreshed": results}


@router.get("/haplogroups")
def get_haplogroups(
    user: User = Depends(require_auth),
):
    """Maternal (mtDNA, Haplogrep3) and paternal (chrY, yhaplo) haplogroups,
    called by pipeline/genome_tools.py from the variants table. `quality`
    is Haplogrep3's 0–1 score for the maternal line and null for the
    paternal one (yhaplo emits none); the paternal row carries the YCC
    long form and the number of derived sites behind the call instead."""
    with get_db_context() as conn:
        rows = conn.execute(
            "SELECT lineage, haplogroup, quality, method, generated_at, "
            "long_form, n_sites_lifted, n_informative "
            "FROM user_haplogroups WHERE user_id = ?",
            [user.user_id]).fetchall()
    out = {}
    for r in rows:
        d = dict(r)
        q = d.get("quality")
        try:
            d["quality"] = float(q) if q not in (None, "") else None
        except (TypeError, ValueError):
            d["quality"] = None
        if d.get("generated_at") is not None and hasattr(d["generated_at"], "isoformat"):
            d["generated_at"] = d["generated_at"].isoformat()
        out[d["lineage"]] = d
    return out


@router.get("/pharmcat")
def get_pharmcat(
    user: User = Depends(require_auth),
):
    """PharmCAT star-allele diplotypes and CPIC/DPWG drug guidance.

    Every gene PharmCAT reports has a row with a `status`: `called` (one
    diplotype), `ambiguous` (several candidates, joined with ' | '),
    `unknown` (PharmCAT could not resolve it) or `not_callable` (a gene
    PharmCAT cannot type from an SNV VCF — CYP2D6, the HLA genes — or
    G6PD without a known sex). `bundle_diplotype` is the imported bundle's
    own call for the gene where one exists. `counts.genes` counts called
    genes only, and `not_callable` names the rest so the page can say so.

    HUD-112, additive: `genotype_label` is a called single-variant gene's
    genotype ("−1639 G/A" for VKORC1, which PharmCAT gives no phenotype),
    else null; `confirmation` ('array_unconfirmed') and `confirmation_label`
    mark a positive RYR1 or CACNA1S call from a genotyping chip, else null.
    A guidance entry carries its `genes` and, when it rests on such a call,
    the same two confirmation fields."""
    from ..services.pgx_display import display_fields as pgx_display_fields, guidance_fields
    with get_db_context() as conn:
        genes = [dict(r) for r in conn.execute(
            "SELECT * FROM pharmcat_diplotypes WHERE user_id = ? ORDER BY gene",
            [user.user_id]).fetchall()]
        recs = [dict(r) for r in conn.execute(
            "SELECT drug, source, genes, classification, recommendation, implications, coverage_note "
            "FROM pharmcat_recommendations WHERE user_id = ? "
            "ORDER BY CASE WHEN classification = 'Strong' THEN 0 "
            "              WHEN classification = 'Moderate' THEN 1 ELSE 2 END, drug",
            [user.user_id]).fetchall()]
    # PharmCAT has no APOE; this keeps the rows and the report picker from
    # ever listing it if a source adds it later (HUD-367 review, as
    # doctor_summary.load_pgx does).
    from ..services import disclosure as DISC
    genes = DISC.drop_apoe(genes)
    generated_at = None
    input_source = None
    for g in genes:
        # `id` stays: it is what a support report references a gene result
        # by (HUD-68). The owner's id and the raw position list don't.
        for k in ("user_id", "missing_positions"):
            g.pop(k, None)
        # Rows written before m129 carry no status; they were single,
        # non-Unknown calls by construction, so that is what they are.
        g["status"] = g.get("status") or "called"
        # HUD-112: a single-variant gene's genotype (VKORC1 has no
        # phenotype) and the chip label on a positive RYR1/CACNA1S call.
        g.update(pgx_display_fields(g))
        g["bundle_agrees"] = (
            None if not g.get("bundle_diplotype") or g["status"] != "called"
            else g["bundle_diplotype"] == g["diplotype"])
        ts = g.pop("generated_at", None)
        if ts is not None:
            ts = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
            generated_at = max(generated_at, ts) if generated_at else ts
        input_source = input_source or g.get("input_source")
    for r in recs:
        r.update(guidance_fields(r.get("genes"), genes))
    not_callable = [g["gene"] for g in genes if g["status"] == "not_callable"]
    called = [g for g in genes if g["status"] == "called"]
    try:
        from pipeline.pgx_export import coverage_from_stored
        coverage = coverage_from_stored(genes)
    except Exception:  # noqa: BLE001
        coverage = None
    return {"genes": genes, "recommendations": recs,
            "genome": _with_genome({}, user.user_id)["genome"],
            "coverage": coverage,
            "not_callable": not_callable,
            "generated_at": generated_at,
            "input_source": input_source,
            "counts": {"genes": len(called), "reported": len(genes),
                       "ambiguous": sum(1 for g in genes if g["status"] == "ambiguous"),
                       "unknown": sum(1 for g in genes if g["status"] == "unknown"),
                       "not_callable": len(not_callable),
                       "recommendations": len(recs)}}


@router.get("/prior-phenotype")
def get_prior_phenotype(entry: Optional[str] = None, biomarker: Optional[str] = None,
                        pgs_id: Optional[str] = None, user: User = Depends(require_auth)):
    """Every genetic prior evaluated against the measurements it predicts
    (prior_phenotype_status): the prior (percentile and tier, or the
    variant sites with genotype and depth), the last observations and
    trend, and the status — concordant, discordant-high (monitor),
    discordant-low (not the genes), insufficient-data — with the rule.
    Filter to one entry, to the entries that read a biomarker
    (canonical id), or to the entries whose prior is a PGS id."""
    from ..services.prior_phenotype import entries_for_biomarker, entries_for_pgs, load_status
    with get_db_context() as conn:
        rows = load_status(conn, user.user_id, entry)
    if biomarker:
        keys = {e["key"] for e in entries_for_biomarker(biomarker)}
        rows = [r for r in rows if r["entry_key"] in keys]
    if pgs_id:
        keys = {e["key"] for e in entries_for_pgs(pgs_id)}
        rows = [r for r in rows if r["entry_key"] in keys]
    return {"entries": rows, "count": len(rows)}


@router.post("/prior-phenotype/run")
def run_prior_phenotype(user: User = Depends(require_operator)):
    """Re-evaluate every map entry now (operator)."""
    from ..services.prior_phenotype import run_stage
    with get_db_context() as conn:
        return run_stage(conn, user.user_id)


@router.get("/absolute-risk")
def get_absolute_risk(condition: Optional[str] = None, user: User = Depends(require_auth)):
    """Absolute risk per (condition, model, horizon) from the absolute_risk
    stage: the estimate as a range with the population baseline for the
    same age and sex, with and without the PRS overlay, the family-history
    multiplier and its source, the model version, the inputs used and the
    inputs missing. A row whose calculator has no vendored coefficients,
    or whose required input is missing, carries a status saying so and
    no number."""
    from ..services.absolute_risk import load_risk
    with get_db_context() as conn:
        rows = load_risk(conn, user.user_id, condition)
    return {"rows": rows, "count": len(rows)}


@router.post("/absolute-risk/run")
def run_absolute_risk(user: User = Depends(require_operator)):
    from ..services.absolute_risk import run_stage
    with get_db_context() as conn:
        return run_stage(conn, user.user_id)


@router.get("/wgs-analyses")
def get_wgs_analyses(user: User = Depends(require_auth)):
    """The WGS-only analyses (wgs_analyses) with their status and reason,
    and the per-gene carrier / ACMG SF assessments (gene_assessments):
    carrier, non-carrier or not fully assessed, each with the sites and
    depths it rests on. `not_assessable` names what is missing (aligned
    reads, a vendored resource, or an array-only genome)."""
    from ..services.wgs_stages import load
    with get_db_context() as conn:
        return load(conn, user.user_id)


@router.post("/wgs-analyses/run")
def run_wgs_analyses(user: User = Depends(require_operator)):
    from ..services.genome_brief import invalidate_inputs_hash_cache
    from ..services.wgs_stages import run_stage
    with get_db_context() as conn:
        out = run_stage(conn, user.user_id)
    invalidate_inputs_hash_cache(user.user_id)
    return out


@router.get("/qc")
def get_qc(user: User = Depends(require_auth)):
    """The latest genotype QC report for this genome (genome_qc_reports):
    header facts, build, counts, Ti/Tv, het/hom, call rate, depth, the
    sex check, concordance with the previous genome, and the status with
    its reasons. `fail` means the downstream stages were not run."""
    from ..services.disclosure import apoe_hidden, gate_qc
    from ..services.genome_qc import latest_qc
    with get_db_context() as conn:
        q = latest_qc(conn, user.user_id)
        if q and apoe_hidden(conn, user.user_id):
            q = gate_qc(q)
        genome = _genome(conn, user.user_id)
    return {**(q or {"status": "none", "failures": [], "warnings": []}), "genome": genome}


@router.post("/qc/run")
def run_qc_now(user: User = Depends(require_operator)):
    """Compute a QC report for the loaded genome now (operator)."""
    from ..services.genome_qc import run_qc
    with get_db_context() as conn:
        return run_qc(conn, user.user_id)


@router.get("/provenance")
def get_provenance(user: User = Depends(require_auth)):
    """What the annotations came from: the latest run of every source
    (release, date, checksum, rows) and the annotation-set hash insights
    carry; the pipeline rule versions in force."""
    from ..services.annotation_runs import annotation_set_hash, reference_runs
    from ..services.evidence_tiers import TIER_RULES_VERSION
    from ..services.prs_stage import config_hash
    with get_db_context() as conn:
        runs = reference_runs(conn)
        aset = annotation_set_hash(conn)
        versions = {}
        try:
            for r in conn.execute("SELECT key, value, updated_at FROM pipeline_versions").fetchall():
                versions[r["key"]] = {"value": r["value"], "updated_at": str(r["updated_at"])}
        except Exception:
            pass
        genome = _genome(conn, user.user_id)
    return {"annotation_runs": runs, "annotation_set": aset,
            "tier_rules_version": TIER_RULES_VERSION, "prs_config_hash": config_hash(),
            "stored_versions": versions, "genome": genome}


@router.post("/reads/register")
def register_reads(body: dict, user: User = Depends(require_operator)):
    """Register the aligned reads (CRAM/BAM) for this genome by path on
    the volume; the file is checksummed. The depth, SV, repeat and mtDNA
    stages read from it."""
    import os
    from ..services.annotation_runs import sha256_of
    path = str(body.get("path") or "")
    if not path or not os.path.exists(path):
        raise HTTPException(400, "path does not exist on the server")
    fmt = "cram" if path.endswith(".cram") else "bam" if path.endswith(".bam") else "other"
    with get_db_context() as conn:
        conn.execute("INSERT INTO genome_reads (user_id, path, format, sha256, size_bytes, reference) "
                     "VALUES (?, ?, ?, ?, ?, ?)",
                     [user.user_id, path, fmt, sha256_of(path), os.path.getsize(path), body.get("reference")])
        conn.commit()
    return {"registered": path, "format": fmt}


@router.get("/assertion-sites.bed")
def get_assertion_sites(user: User = Depends(require_auth)):
    """The sites the product makes negative statements about — APOE,
    ClinVar pathogenic sites, PharmCAT positions, polygenic-score sites —
    as a 0-based BED for `samtools depth -b` / `mosdepth --by`. Reference
    data, the same for everyone."""
    import io
    from fastapi.responses import PlainTextResponse
    from pipeline.depth import assertion_sites, write_bed
    with get_db_context() as conn:
        sites = assertion_sites(conn)
    buf = io.StringIO()
    write_bed(sites, buf)
    return PlainTextResponse(buf.getvalue(), media_type="text/plain",
                             headers={"Content-Disposition": "attachment; filename=assertion-sites.bed"})


@router.get("/apoe")
def get_apoe(user: User = Depends(require_auth)):
    """The APOE ε diplotype called from rs429358 and rs7412, with each
    site's genotype, read depth and the basis of the call. `status` is
    `called` or `not_determined`; an absent variant is homozygous
    reference only with read depth on record at the site (≥ 20).

    Unless the person has chosen to see APOE (`genome.apoe_disclosure` =
    "show"), `status` and `state` are `hidden_by_preference` and every
    result field is null (HUD-66). Checked on every request; nothing is
    cached past a change."""
    from ..services.apoe import apoe_state, call_apoe, load_apoe, refresh_apoe, summary_text, withhold_if_needed
    from ..services.disclosure import apoe_disclosure, hidden_apoe
    with get_db_context() as conn:
        genome = _genome(conn, user.user_id)
        choice = apoe_disclosure(conn, user.user_id)
        if choice != "show":
            # Before anything is read: hidden looks the same with or without
            # a genome row at the sites.
            return hidden_apoe(genome, choice)
        apoe = load_apoe(conn, user.user_id)
        if apoe is None:
            has_genome = conn.execute("SELECT 1 FROM variants WHERE user_id = ? LIMIT 1",
                                      [user.user_id]).fetchone() is not None
            if not has_genome:
                return {"status": "no_genome", "diplotype": None, "sites": {}, "note": None, "summary": None,
                        "state": "not_determined", "genome": genome, "genotypes_withheld": False,
                        "called_at": None, "hidden_by_preference": False, "disclosure": choice}
            refresh_apoe(conn, user.user_id)
            apoe = load_apoe(conn, user.user_id)
        # The stored row keeps genotypes and bases; the per-site status
        # (variant / hom_ref / no_call / not_assayed) is recomputed — two
        # rows — so `state` can say which of them it is.
        try:
            live = call_apoe(conn, user.user_id)
        except Exception:  # noqa: BLE001
            live = None
    out = {**apoe, "summary": summary_text(apoe), "genome": genome,
           "state": apoe_state(live) if live else ("called" if apoe.get("status") == "called" else "not_determined")}
    if live:
        for rsid, site in (out.get("sites") or {}).items():
            st = ((live.get("sites") or {}).get(rsid) or {}).get("status")
            if st:
                out["sites"][rsid] = {**site, "status": st}
    out = withhold_if_needed(out, live)
    out.update(hidden_by_preference=False, disclosure=choice)
    return out


@router.get("/ancestry")
def get_ancestry(
    user: User = Depends(require_auth),
):
    """Whole-genome ancestry placement: the user's genome projected onto the
    1000 Genomes PCA panel (887 ancestry-informative markers) that the PRS
    engine already uses to pick reference distributions. Returns the user's
    principal components, the reference superpopulation centroids, distances,
    26-population regional affinity, curated Neanderthal/Denisovan archaic
    loci, and classic human evolutionary adaptation stories — the honest
    version of an ancestry view: similarity to reference populations and
    evolutionary markers, never percentages of identity."""
    import math
    from ..services.ancestry_deep import compute_deep_ancestry
    from ..services.prs_scoring import _ancestry_panel, infer_ancestry

    panel = _ancestry_panel()
    with get_db_context() as conn:
        result = infer_ancestry(conn, user.user_id)
        genome = _genome(conn, user.user_id)
        if not result or not panel:
            return {"available": False, "genome": genome}
        user_pcs_full = list(result.get("pcs_full") or result["pcs"])
        deep = compute_deep_ancestry(
            conn,
            user.user_id,
            user_pcs_full,
            matched_superpopulation=result.get("superpopulation"),
            absent_as_homref=result.get("absent_as_homref"),
        )

    centroids = {sp: c[:2] for sp, c in panel["centroids"].items()}
    full = panel["centroids"]
    # infer_ancestry assigns the superpopulation in all k PCs but returns
    # only the first four, rounded. Distances here are computed in however
    # many it exposes (`pcs_used`) against the same leading PCs of each
    # centroid, and `assignment_pcs` says how many the assignment itself
    # used, so a ranking that differs from the assignment is explicable.
    n_used = len(user_pcs_full)
    distances = {
        sp: round(math.dist(user_pcs_full[: len(c)], c[:n_used]), 2)
        for sp, c in full.items()
    }
    return {
        "available": True,
        "pcs": result["pcs"][:2],
        "pcs_full": user_pcs_full,
        "pcs_used": n_used,
        "assignment_pcs": panel.get("k", n_used),
        "superpopulation": result["superpopulation"],
        "confidence": result["confidence"],
        "confident": result["confident"],
        "centroids": centroids,
        "distances": dict(sorted(distances.items(), key=lambda kv: kv[1])),
        "n_markers": len(panel["markers"]),
        "reference": "1000 Genomes high-coverage (3,202 genomes)",
        "genome": genome,
        **{k: result[k] for k in ("markers_resolved", "markers_imputed", "markers_total",
                                  "markers_not_assayed", "absent_as_homref") if k in result},
        "regional_affinity": deep.get("regional_affinity"),
        "archaic_markers": deep.get("archaic_markers"),
        "evolutionary_adaptations": deep.get("evolutionary_adaptations"),
    }


@router.get("/bundle")
def get_bundle(
    user: User = Depends(require_auth),
):
    """Provenance of the newest imported .genome bundle: what generated it,
    when, under which annotation snapshot, and the diplotypes, polygenic
    scores and findings it shipped with. Empty when the genome came in as a
    VCF, which recorded none of this."""
    with get_db_context() as conn:
        row = conn.execute(
            "SELECT id, filename, sha256, schema_version, pipeline_version, "
            "genome_build, generated_at, normalization, annotation_sources, "
            "consensus_definitions, variant_count, pgx_calls, prs_scores, "
            "findings, imported_at "
            "FROM genome_bundles WHERE user_id = ? "
            "ORDER BY imported_at DESC LIMIT 1",
            [user.user_id]).fetchone()
        genome = _genome(conn, user.user_id)
        from ..services.disclosure import apoe_hidden, drop_apoe, insight_is_apoe, withheld_score
        hidden = apoe_hidden(conn, user.user_id)
    if not row:
        return {"bundle": None, "genome": genome}
    d = dict(row)
    if hidden:
        # What the bundle's producer computed about APOE stays out (HUD-66).
        for k in ("pgx_calls", "prs_scores", "findings"):
            v = d.get(k)
            if isinstance(v, str):
                try:
                    v = json.loads(v)
                except ValueError:
                    continue
            if isinstance(v, list):
                d[k] = [x for x in drop_apoe(v) if not (isinstance(x, dict) and insight_is_apoe(x))]
                if k == "prs_scores":
                    # The producer's scores were never checked for their
                    # APOE share: withheld, like pgsc_calc rows (HUD-109 S1).
                    d[k] = [withheld_score(x) if isinstance(x, dict) else x for x in d[k]]
    for k in ("generated_at", "imported_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat() if hasattr(d[k], "isoformat") else str(d[k])
    return {"bundle": d, "genome": genome}
