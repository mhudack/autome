"""WGS-only analyses: what a whole genome can say that an array cannot,
each as a stored stage with an explicit "not assessable" state.

  carrier_panel      carrier / non-carrier / not fully assessed per gene of
                     the recessive panel, from ClinVar P/LP sites in the
                     gene read through site_calls (depth-backed hom_ref).
  acmg_sf_coverage   per ACMG SF v3.2 gene: reportable finding, or "no
                     reportable finding" only when >= 95% of the gene's
                     assessable sites are called or have >= 20 reads on
                     record at the site (from the reads or a gVCF
                     reference block), else "not fully assessed". A site
                     only inferred from nearby calls is not covered: a
                     negative needs depth at the site (HUD-321). The
                     assessable sites are the ClinVar P/LP sites in the
                     gene (the sites a finding could sit at), not every
                     coding base — the statement says so.
  rare_variant_annotation
                     when AlphaGenome Variant Impact (AVI) scores are cached for
                     carried SNVs (`alphagenome_avi_scores`), status is `assessed`
                     with top predicted molecular/functional impact hits
                     (Phred >= 15.0) grouped by modality and clickable Atlas
                     deep-links (strictly research-only — never a clinical
                     diagnosis), preserving APOE disclosure gating; otherwise
                     recorded as `not_assessable` with an explicit reason.
  structural_variants, repeat_expansions, mitochondrial
                     need the aligned reads or MITOMAP vendored: recorded as
                     not_assessable with the reason until they are.

An array-only genome (QC platform 'array') records every analysis as not
assessable from array data. The concordance record for a superseded
array lives in genome_qc_reports (the concordance sample).
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Callable, Optional

from .evidence_tiers import ACMG_SF_V32, tier_clinvar
from .call_quality import (COVERED_DEPTH, EXCLUDED, MIN_GQ, UNCONFIRMED_LABEL, apply_to_tier, assess,
                           low_mappability)
from .site_calls import INFERRED_LABEL, MIN_DEPTH, site_calls

logger = logging.getLogger(__name__)
Log = Callable[[str], None]

# Common recessive carrier panel (ACMG-recommended and common conditions).
CARRIER_PANEL: dict[str, str] = {
    "CFTR": "cystic fibrosis", "HBB": "sickle cell disease / beta-thalassaemia", "HEXA": "Tay-Sachs disease",
    "GBA1": "Gaucher disease", "GBA": "Gaucher disease", "ASPA": "Canavan disease", "SMN1": "spinal muscular atrophy",
    "PAH": "phenylketonuria", "GALT": "galactosaemia", "MMACHC": "cobalamin C deficiency", "ACADM": "MCAD deficiency",
    "GJB2": "non-syndromic hearing loss", "FANCC": "Fanconi anaemia C", "BLM": "Bloom syndrome",
    "IKBKAP": "familial dysautonomia", "ELP1": "familial dysautonomia", "DHCR7": "Smith-Lemli-Opitz syndrome",
    "ATP7B": "Wilson disease", "HFE": "hereditary haemochromatosis", "SERPINA1": "alpha-1 antitrypsin deficiency",
    "G6PD": "G6PD deficiency", "MCOLN1": "mucolipidosis IV", "PMM2": "PMM2-CDG", "ABCC8": "familial hyperinsulinism",
    "SLC26A4": "Pendred syndrome", "TMEM216": "Joubert syndrome", "NPC1": "Niemann-Pick type C",
}
NOT_CALLABLE_FROM_SNV = {"SMN1", "CYP2D6", "HLA-A", "HLA-B"}
COVERAGE_FRACTION = 0.95


def _gene_sites(conn, gene: str) -> list[dict]:
    """ClinVar P/LP sites in the gene (the sites a finding could sit at)."""
    from .clinvar_rules import PATHOGENIC_SQL
    from .site_calls import _is_postgres_conn

    g = gene.upper()
    g_like = g.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    if _is_postgres_conn(conn):
        # Use ILIKE so Postgres uses idx_clinvar_gene_trgm (GIN gin_trgm_ops)
        # instead of 108 sequential scans of 4.3M clinvar_annotations rows (HUD-517).
        rows = conn.execute(f"""
            SELECT DISTINCT chrom, pos, ref, alt, rsid, clinical_significance, review_stars, gene_symbol,
                   af_exac, af_tgp, af_esp
            FROM clinvar_annotations
            WHERE {PATHOGENIC_SQL} AND chrom IS NOT NULL AND pos IS NOT NULL
              AND (gene_symbol ILIKE ? OR gene_symbol ILIKE ? OR gene_symbol ILIKE ? OR gene_symbol ILIKE ?)
        """, [g_like, f"{g_like};%", f"%;{g_like}", f"%;{g_like};%"]).fetchall()
    else:
        rows = conn.execute(f"""
            SELECT DISTINCT chrom, pos, ref, alt, rsid, clinical_significance, review_stars, gene_symbol,
                   af_exac, af_tgp, af_esp
            FROM clinvar_annotations
            WHERE {PATHOGENIC_SQL} AND chrom IS NOT NULL AND pos IS NOT NULL
              AND (upper(gene_symbol) = ? OR upper(gene_symbol) LIKE ? ESCAPE '\\' OR upper(gene_symbol) LIKE ? ESCAPE '\\' OR upper(gene_symbol) LIKE ? ESCAPE '\\')
        """, [g, f"{g_like};%", f"%;{g_like}", f"%;{g_like};%"]).fetchall()
    return [dict(r) for r in rows]


def assess_gene(conn, user_id, gene: str, panel: str, condition: Optional[str] = None) -> dict[str, Any]:
    """One gene: findings carried (allele-exact), and whether the absence
    of others is depth-backed enough to say so."""
    if gene.upper() in NOT_CALLABLE_FROM_SNV:
        return {"gene": gene, "panel": panel, "status": "not_assessable", "n_sites": 0, "n_sites_covered": 0,
                "n_variant": 0, "findings": [], "evidence_tier": None,
                "statement": f"{gene}: not callable from SNV data (copy number / paralog); needs read-based calling",
                "basis": "gene requires read-based analysis"}
    sites = _gene_sites(conn, gene)
    if not sites:
        return {"gene": gene, "panel": panel, "status": "not_assessable", "n_sites": 0, "n_sites_covered": 0,
                "n_variant": 0, "findings": [], "evidence_tier": None,
                "statement": f"{gene}: no ClinVar pathogenic sites on record to assess against",
                "basis": "no assessable sites"}
    calls = site_calls(conn, user_id, [(s["chrom"], s["pos"]) for s in sites])
    findings = []
    covered = n_called = n_ref = n_inferred = n_shallow = 0
    region = low_mappability(gene=gene)
    if region is None:
        # A gene capped only at some exons (CHEK2, PKD1, NEB, HUD-399) still can't state a negative
        # when a site it checks sits in the capped span: that site reads no_call, and the rest could pass 95%.
        region = next((r for r in (low_mappability(s["chrom"], s["pos"]) for s in sites) if r), None)
    from .site_calls import _is_postgres_conn
    variant_sites = [
        s for s in sites
        if calls[(s["chrom"] if s["chrom"].startswith("chr") else f"chr{s['chrom']}", int(s["pos"]))]["status"] == "variant"
    ]
    exact_rows: dict[tuple[str, int, str, str], dict] = {}
    if variant_sites and _is_postgres_conn(conn):
        unique_vs = list(dict.fromkeys((s["chrom"], int(s["pos"]), s["ref"], s["alt"]) for s in variant_sites))
        chroms = [x[0] for x in unique_vs]
        positions = [x[1] for x in unique_vs]
        refs = [x[2] for x in unique_vs]
        alts = [x[3] for x in unique_vs]
        for r in conn.execute(
            "SELECT DISTINCT ON (v.chrom, v.pos, v.ref, v.alt) "
            "       v.chrom, v.pos, v.ref, v.alt, v.genotype, v.zygosity, v.depth, "
            "       v.genotype_quality, v.call_confidence, v.call_origin, v.allele_balance "
            "FROM UNNEST(CAST(? AS text[]), CAST(? AS bigint[]), CAST(? AS text[]), CAST(? AS text[])) "
            "     AS q(chrom, pos, ref, alt) "
            "JOIN variants v ON v.user_id = ? AND v.chrom = q.chrom AND v.pos = q.pos "
            "               AND v.ref = q.ref AND v.alt = q.alt "
            "WHERE v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous') "
            "ORDER BY v.chrom, v.pos, v.ref, v.alt, v.id",
            [chroms, positions, refs, alts, user_id],
        ).fetchall():
            exact_rows[(r["chrom"], int(r["pos"]), r["ref"], r["alt"])] = dict(r)
    for s in sites:
        c = calls[(s["chrom"] if s["chrom"].startswith("chr") else f"chr{s['chrom']}", int(s["pos"]))]
        if c.get("inferred"):
            n_inferred += 1
        elif c["status"] == "hom_ref":
            covered += 1
            n_ref += 1
        elif c["status"] == "variant":
            # A call is a covered site only at DP >= 20 and GQ >= 20: a
            # DP 10-19 call is "called, not covered" (HUD-322).
            if (c.get("call_quality") or {}).get("covered", True):
                covered += 1
                n_called += 1
            else:
                n_shallow += 1
        if c["status"] == "variant":
            # allele-exact: the row's alt must be the ClinVar alt
            if _is_postgres_conn(conn):
                row = exact_rows.get((s["chrom"], int(s["pos"]), s["ref"], s["alt"]))
            else:
                row = conn.execute("SELECT genotype, zygosity, depth, alt, genotype_quality, call_confidence, call_origin, "
                                   "allele_balance FROM variants WHERE user_id = ? AND chrom = ? AND pos = ? "
                                   "AND ref = ? AND alt = ? "
                                   "AND zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous') LIMIT 1",
                                   [user_id, s["chrom"], s["pos"], s["ref"], s["alt"]]).fetchone()
            if row:
                finding = _finding(conn, s, dict(row))
                if finding is not None:
                    findings.append(finding)
    n = len(sites)
    frac = covered / n if n else 0
    shallow = (f"; {n_shallow} more called below depth {COVERED_DEPTH} or GQ {MIN_GQ}, not counted as covered"
               if n_shallow else "")
    best_tier = min((f["evidence_tier"] for f in findings), default=None)
    if findings:
        zyg = {f["zygosity"] for f in findings}
        if panel == "carrier":
            # Two copies, or one on a haploid chromosome (male X), is not carrier status.
            status = "affected_genotype" if zyg & {"homozygous_alt", "hemizygous"} else "carrier"
            statement = (f"{gene}: carrier — {len(findings)} pathogenic variant(s) carried"
                         + (f" ({condition})" if condition else ""))
        else:
            status = "reportable_finding"
            statement = f"{gene}: {len(findings)} reportable ClinVar finding(s) carried"
        if any(f.get("confirmation") for f in findings):
            statement += f" ({UNCONFIRMED_LABEL})"
        basis = f"allele-exact ClinVar match at {len(findings)} site(s); {covered}/{n} assessable sites covered"
    elif region:
        # No negatives where reads mis-map: a 0/0 in PMS2 or GBA1 can be the
        # pseudogene's reads (HUD-322).
        status = "not_fully_assessed"
        statement = (f"{gene}: not assessed for absence — a low-mappability gene, where reads from a "
                     "paralog can mis-map; a negative needs a targeted test")
        basis = f"{covered}/{n} assessable sites covered; {region} is a low-mappability region" + shallow
    elif frac >= COVERAGE_FRACTION:
        status = "non_carrier" if panel == "carrier" else "no_reportable_finding"
        statement = (f"{gene}: no {'pathogenic variant' if panel == 'carrier' else 'reportable finding'} at "
                     f"{covered} of {n} ClinVar pathogenic sites ({_coverage_parts(n_called, n_ref)})")
        basis = (f"{covered}/{n} assessable sites covered (≥{COVERAGE_FRACTION:.0%}); assessed at ClinVar "
                 f"pathogenic sites, not every coding base" + _inferred_note(n_inferred) + shallow)
    else:
        status = "not_fully_assessed"
        statement = (f"{gene}: not fully assessed — {covered} of {n} ClinVar pathogenic sites are called or "
                     f"reference with ≥{MIN_DEPTH} reads at the site; the rest are not")
        basis = (f"{covered}/{n} assessable sites covered (<{COVERAGE_FRACTION:.0%})"
                 + _inferred_note(n_inferred) + shallow)
    return {"gene": gene, "panel": panel, "status": status, "statement": statement, "n_sites": n,
            "n_sites_covered": covered, "n_variant": len(findings), "findings": findings,
            "evidence_tier": best_tier, "basis": basis}


def _finding(conn, site: dict, row: dict) -> Optional[dict[str, Any]]:
    """One allele-exact ClinVar P/LP call as a finding, gated by its call
    quality (HUD-322): excluded calls are none; a demoted call drops one
    tier; a rare one is unconfirmed until clinically confirmed."""
    from .gnomad import cached_grpmax_af
    afs = [site.get(k) for k in ("af_exac", "af_tgp", "af_esp") if site.get(k) is not None]
    af = cached_grpmax_af(conn, site["chrom"], int(site["pos"]), site["ref"], site["alt"],
                          fallback=max(afs) if afs else None)
    q = assess({**row, "chrom": site["chrom"], "pos": site["pos"], "gene": site.get("gene_symbol"),
                "rsid": site.get("rsid"),
                "popmax_af": af, "pathogenic": True})
    if q["grade"] == EXCLUDED:
        return None
    tier, rule = tier_clinvar(site["clinical_significance"], site["review_stars"], site["gene_symbol"])
    tier, rule = apply_to_tier(tier, rule, q)
    return {"rsid": site["rsid"], "position": f"{site['chrom']}:{site['pos']}", "ref": site["ref"], "alt": site["alt"],
            "genotype": row["genotype"], "zygosity": row["zygosity"], "depth": row["depth"],
            "genotype_quality": row.get("genotype_quality"),
            "significance": site["clinical_significance"], "review_stars": site["review_stars"],
            "evidence_tier": tier, "tier_rule": rule, "call_quality": q["grade"],
            "quality_label": q["label"], "population_af": af,
            "confirmation": UNCONFIRMED_LABEL if q["unconfirmed"] else None}


def _coverage_parts(n_called: int, n_ref: int) -> str:
    parts = []
    if n_called:
        parts.append(f"{n_called} called")
    if n_ref:
        parts.append(f"{n_ref} homozygous reference with depth on record at the site")
    return ", ".join(parts) or "none"


def _inferred_note(n_inferred: int) -> str:
    if not n_inferred:
        return ""
    return (f"; {n_inferred} more site(s) {INFERRED_LABEL}, with no depth at the site, "
            "not counted as covered")


def run_stage(conn, user_id, *, log: Optional[Log] = None) -> dict[str, Any]:
    log = log or (lambda _m: None)
    run_id = f"wgs-{uuid.uuid4().hex[:10]}"
    qc = conn.execute("SELECT platform FROM genome_qc_reports WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
                      [user_id]).fetchone()
    platform = (qc["platform"] if qc else None) or "wgs"
    reads = conn.execute("SELECT path, format, sha256 FROM genome_reads WHERE user_id = ? ORDER BY registered_at DESC LIMIT 1",
                         [user_id]).fetchone()
    summary: dict[str, Any] = {"run_id": run_id, "platform": platform, "genes": {}}

    def record(analysis, status, reason=None, detail=None, tool=None, tool_version=None):
        conn.execute("""
            INSERT INTO wgs_analyses (user_id, analysis, status, reason, platform, detail, tool, tool_version, run_id, computed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, now())
            ON CONFLICT (user_id, analysis) DO UPDATE SET status = EXCLUDED.status, reason = EXCLUDED.reason,
                platform = EXCLUDED.platform, detail = EXCLUDED.detail, tool = EXCLUDED.tool,
                tool_version = EXCLUDED.tool_version, run_id = EXCLUDED.run_id, computed_at = now()
        """, [user_id, analysis, status, reason, platform, json.dumps(detail) if detail is not None else None,
              tool, tool_version, run_id])
        summary[analysis] = status

    if platform == "array":
        for a in ("carrier_panel", "acmg_sf_coverage", "rare_variant_annotation", "structural_variants",
                  "repeat_expansions", "mitochondrial"):
            record(a, "not_assessable", "not assessable from array data")
        conn.commit()
        log("array genome: every WGS-only analysis recorded as not assessable")
        return summary

    # Per-gene assessments: the carrier panel and the ACMG SF genes.
    counts: dict[str, int] = {}
    for gene, condition in CARRIER_PANEL.items():
        a = assess_gene(conn, user_id, gene, "carrier", condition)
        _store_gene(conn, user_id, a, run_id)
        counts[a["status"]] = counts.get(a["status"], 0) + 1
    record("carrier_panel", "assessed", f"{len(CARRIER_PANEL)} genes at ClinVar pathogenic sites", counts, "site_calls")
    counts = {}
    for gene in sorted(ACMG_SF_V32):
        a = assess_gene(conn, user_id, gene, "acmg_sf")
        _store_gene(conn, user_id, a, run_id)
        counts[a["status"]] = counts.get(a["status"], 0) + 1
    record("acmg_sf_coverage", "assessed", "81 ACMG SF v3.2 genes at ClinVar pathogenic sites", counts, "site_calls")
    summary["genes"] = counts

    no_reads = "no aligned reads registered (genome_reads); the CRAM/BAM is not on the server"
    rva_status, rva_reason, rva_detail, rva_tool, rva_ver = _assess_rare_variant_annotation(conn, user_id)
    record("rare_variant_annotation", rva_status, rva_reason, rva_detail, rva_tool, rva_ver)
    record("structural_variants", "not_assessable", no_reads if not reads else "SV callers (Manta/DELLY) not installed")
    record("repeat_expansions", "not_assessable", no_reads if not reads else "ExpansionHunter not installed")
    has_chrm = _has_chrm(conn, user_id)
    record("mitochondrial", "partial" if has_chrm else "not_assessable",
           "haplogroup from chrM calls (user_haplogroups); heteroplasmy needs the reads and MITOMAP" if has_chrm
           else no_reads)
    conn.commit()
    log(f"wgs stages: {summary}")
    return summary


def _has_chrm(conn, user_id) -> bool:
    r = conn.execute("SELECT 1 FROM variants WHERE user_id = ? AND chrom IN ('chrM', 'MT', 'chrMT') LIMIT 1", [user_id]).fetchone()
    return r is not None


_RVA_UNASSESSED_REASON = (
    "no AlphaGenome AVI scores cached for carried variants yet (and gnomAD v4 / VEP / REVEL / "
    "SpliceAI not vendored); ClinVar allele-exact findings are the assessed subset"
)


def _group_avi_by_modality(hits: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for h in hits:
        mod = h.get("top_modality") or "Other"
        bucket = grouped.setdefault(mod, {"count": 0, "max_phred": None, "variants": []})
        bucket["count"] += 1
        phred = h.get("avi_phred")
        if phred is not None and (bucket["max_phred"] is None or float(phred) > bucket["max_phred"]):
            bucket["max_phred"] = float(phred)
        bucket["variants"].append({
            "variant": f"{h['chrom']}:{h['pos']}:{h['ref']}>{h['alt']}",
            "rsid": h.get("rsid"),
            "gene_symbol": h.get("gene_symbol"),
            "avi_phred": phred,
            "atlas_url": h.get("atlas_url"),
        })
    return grouped


def _assess_rare_variant_annotation(
    conn,
    user_id,
) -> tuple[str, str, Optional[dict[str, Any]], Optional[str], Optional[str]]:
    """Build the `rare_variant_annotation` WGS stage from cached AlphaGenome AVI
    scores for the user's high-confidence carried SNVs (`DP >= 20`, `GQ >= 20`).

    Strictly framed as predicted molecular/functional impact for SNVs only
    (research tool — not a clinical diagnosis; does not assess indels or
    structural variants). Returns `not_assessable` when no AVI scores are
    cached for this user yet.
    """
    from .alphagenome import (
        AVI_HIGH_IMPACT_PHRED,
        DEFAULT_MODEL_VERSION,
        RESEARCH_DISCLAIMER,
        build_atlas_url,
        compute_top_percentile,
    )
    from .disclosure import row_is_apoe
    from .site_calls import _query_with_savepoint

    rows = _query_with_savepoint(
        conn,
        "sp_rva_avi",
        lambda: conn.execute(
            """
            SELECT DISTINCT
                   v.chrom, v.pos, v.ref, v.alt, v.rsid, v.genotype, v.zygosity,
                   v.depth, v.genotype_quality,
                   a.avi_phred, a.avi_raw, a.avi_quantile, a.top_percentile,
                   a.top_modality, a.top_feature_importance, a.atlas_url, a.model_version
            FROM variants v
            JOIN alphagenome_avi_scores a
              ON v.chrom = a.chrom AND v.pos = a.pos AND v.ref = a.ref AND v.alt = a.alt
            WHERE v.user_id = ?
              AND LENGTH(v.ref) = 1 AND LENGTH(v.alt) = 1
              AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
              AND COALESCE(v.depth, 0) >= ?
              AND COALESCE(v.genotype_quality, 0) >= ?
              AND a.found = TRUE
              AND a.avi_phred IS NOT NULL
            ORDER BY a.avi_phred DESC, v.chrom, v.pos, v.ref, v.alt
            """,
            [user_id, COVERED_DEPTH, MIN_GQ],
        ).fetchall(),
    )

    if not rows:
        return ("not_assessable", _RVA_UNASSESSED_REASON, None, None, None)

    from pipeline.gencode_client import annotate_variant_genomic_context

    n_scored = len(rows)
    n_scored_non_apoe = 0
    all_hits: list[dict[str, Any]] = []
    non_apoe_hits: list[dict[str, Any]] = []
    model_version = DEFAULT_MODEL_VERSION

    for r in rows:
        d = dict(r)
        if d.get("model_version"):
            model_version = d["model_version"]

        ctx = annotate_variant_genomic_context(conn, d["chrom"], int(d["pos"]))
        gene_symbol = ctx.get("gene_symbol") if ctx else None
        region_type = ctx.get("region_type") if ctx else None

        clinvar_sig = None
        cv = _query_with_savepoint(
            conn,
            "sp_rva_cv",
            lambda _d=d: conn.execute(
                """
                SELECT clinical_significance, gene_symbol
                FROM clinvar_annotations
                WHERE chrom = ? AND pos = ? AND ref = ? AND alt = ?
                ORDER BY review_stars DESC NULLS LAST
                LIMIT 1
                """,
                [_d["chrom"], _d["pos"], _d["ref"], _d["alt"]],
            ).fetchone(),
        )
        if cv:
            clinvar_sig = cv["clinical_significance"]
            if not gene_symbol and cv["gene_symbol"]:
                gene_symbol = cv["gene_symbol"]

        probe_row = {
            "chrom": d["chrom"],
            "pos": d["pos"],
            "ref": d["ref"],
            "rsid": d.get("rsid"),
            "gene_symbol": gene_symbol,
        }
        is_apoe_row = row_is_apoe(probe_row)
        if not is_apoe_row:
            n_scored_non_apoe += 1

        phred = float(d["avi_phred"])
        if phred < AVI_HIGH_IMPACT_PHRED:
            continue

        top_pct = d.get("top_percentile")
        if top_pct is None:
            top_pct = compute_top_percentile(avi_phred=phred, avi_quantile=d.get("avi_quantile"))

        atlas_url = d.get("atlas_url") or build_atlas_url(
            d["chrom"], int(d["pos"]), d["ref"], d["alt"], top_modality=d.get("top_modality")
        )
        hit = {
            "chrom": d["chrom"],
            "pos": int(d["pos"]),
            "ref": d["ref"],
            "alt": d["alt"],
            "rsid": d.get("rsid"),
            "genotype": d.get("genotype"),
            "zygosity": d.get("zygosity"),
            "depth": int(d["depth"]) if d.get("depth") is not None else None,
            "genotype_quality": int(d["genotype_quality"]) if d.get("genotype_quality") is not None else None,
            "gene_symbol": gene_symbol,
            "region_type": region_type,
            "clinvar_significance": clinvar_sig,
            "avi_phred": phred,
            "avi_raw": float(d["avi_raw"]) if d.get("avi_raw") is not None else None,
            "top_percentile": float(top_pct) if top_pct is not None else None,
            "top_modality": d.get("top_modality"),
            "top_feature_importance": (
                float(d["top_feature_importance"])
                if d.get("top_feature_importance") is not None
                else None
            ),
            "atlas_url": atlas_url,
            "research_only": True,
        }
        all_hits.append(hit)
        if not is_apoe_row:
            non_apoe_hits.append(hit)

    top_hits_capped = all_hits[:50]
    non_apoe_top_hits_capped = non_apoe_hits[:50]
    by_modality = _group_avi_by_modality(top_hits_capped)
    scope_note = (
        "Evaluates high-confidence carried SNVs only (DP >= 20, GQ >= 20); "
        "does not assess indels or structural variants."
    )
    detail: dict[str, Any] = {
        "n_scored": n_scored,
        "n_high_impact": len(all_hits),
        "phred_threshold": AVI_HIGH_IMPACT_PHRED,
        "top_hits": top_hits_capped,
        "by_modality": by_modality,
        "research_only": True,
        "scope": scope_note,
        "framing": f"{RESEARCH_DISCLAIMER} {scope_note}",
        "_non_apoe_scored": n_scored_non_apoe,
        "_non_apoe_high_impact": len(non_apoe_hits),
        "_non_apoe_top_hits": non_apoe_top_hits_capped,
    }
    reason = (
        f"{n_scored} carried SNV(s) scored with AlphaGenome AVI; {len(all_hits)} predicted "
        f"molecular/functional impact hit(s) at Phred >= {AVI_HIGH_IMPACT_PHRED:.1f} "
        f"(SNVs only; research tool — not a clinical diagnosis)"
    )
    return ("assessed", reason, detail, "alphagenome_avi", model_version)


def _store_gene(conn, user_id, a: dict, run_id: str) -> None:
    conn.execute("""
        INSERT INTO gene_assessments (user_id, gene, panel, status, statement, n_sites, n_sites_covered, n_variant,
                                      findings, evidence_tier, basis, run_id, computed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())
        ON CONFLICT (user_id, gene, panel) DO UPDATE SET status = EXCLUDED.status, statement = EXCLUDED.statement,
            n_sites = EXCLUDED.n_sites, n_sites_covered = EXCLUDED.n_sites_covered, n_variant = EXCLUDED.n_variant,
            findings = EXCLUDED.findings, evidence_tier = EXCLUDED.evidence_tier, basis = EXCLUDED.basis,
            run_id = EXCLUDED.run_id, computed_at = now()
    """, [user_id, a["gene"], a["panel"], a["status"], a["statement"], a["n_sites"], a["n_sites_covered"],
          a["n_variant"], json.dumps(a["findings"]), a["evidence_tier"], a["basis"], run_id])


def load(conn, user_id) -> dict[str, Any]:
    analyses = []
    for r in conn.execute("SELECT * FROM wgs_analyses WHERE user_id = ? ORDER BY analysis", [user_id]).fetchall():
        d = dict(r)
        if isinstance(d.get("detail"), str):
            try:
                d["detail"] = json.loads(d["detail"])
            except Exception:
                pass
        d["computed_at"] = str(d.get("computed_at"))
        analyses.append(d)
    genes = []
    for r in conn.execute("SELECT * FROM gene_assessments WHERE user_id = ? ORDER BY panel, gene", [user_id]).fetchall():
        d = dict(r)
        if isinstance(d.get("findings"), str):
            try:
                d["findings"] = json.loads(d["findings"])
            except Exception:
                pass
        d["computed_at"] = str(d.get("computed_at"))
        genes.append(d)
    # A gene assessment counts every row of its gene: hidden for APOE and
    # every gene with a position on the APOE list (HUD-109). Rare-variant AVI
    # hits and counts also strip APOE sites when APOE is hidden so twin genomes
    # differing only at APOE remain indistinguishable.
    from .disclosure import apoe_hidden, drop_apoe, drop_apoe_aggregates
    hide = apoe_hidden(conn, user_id)
    if genes and hide:
        genes = drop_apoe_aggregates(genes)
    for a in analyses:
        if a.get("analysis") != "rare_variant_annotation" or not isinstance(a.get("detail"), dict):
            continue
        detail = dict(a["detail"])
        non_apoe_scored = detail.pop("_non_apoe_scored", None)
        non_apoe_high_impact = detail.pop("_non_apoe_high_impact", None)
        non_apoe_top_hits = detail.pop("_non_apoe_top_hits", None)
        if hide:
            raw_hits = non_apoe_top_hits if isinstance(non_apoe_top_hits, list) else (detail.get("top_hits") or [])
            hits = drop_apoe(raw_hits)
            visible_scored = (
                int(non_apoe_scored)
                if non_apoe_scored is not None
                else max(0, int(detail.get("n_scored") or 0) - (len(detail.get("top_hits") or []) - len(hits)))
            )
            if visible_scored <= 0:
                a["status"] = "not_assessable"
                a["reason"] = _RVA_UNASSESSED_REASON
                a["detail"] = None
                a["tool"] = None
                a["tool_version"] = None
                continue
            visible_high = (
                int(non_apoe_high_impact)
                if non_apoe_high_impact is not None
                else len(hits)
            )
            detail["n_scored"] = visible_scored
            detail["top_hits"] = hits
            detail["n_high_impact"] = visible_high
            detail["by_modality"] = _group_avi_by_modality(hits)
            thresh = float(detail.get("phred_threshold") or 15.0)
            a["reason"] = (
                f"{visible_scored} carried SNV(s) scored with AlphaGenome AVI; {visible_high} predicted "
                f"molecular/functional impact hit(s) at Phred >= {thresh:.1f} "
                f"(SNVs only; research tool — not a clinical diagnosis)"
            )
        a["detail"] = detail
    return {"analyses": analyses, "genes": genes}
