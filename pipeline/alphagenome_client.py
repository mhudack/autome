"""Pre-filtered AlphaGenome Variant Impact (AVI) candidate selection & batch
seeder (HUD-510).

Instead of attempting to score millions of WGS variants, this module selects
at most `limit` (default 1,500) highest-value uncached carried SNVs per user:

  Tier 1 (highest priority):
    - Carried high-confidence SNVs (`DP >= 20`, `GQ >= 20`, alt carrier) that
      match a ClinVar VUS / Uncertain significance / Conflicting entry.

  Tier 2 (rare SNVs — not ClinVar Benign/Likely benign, ClinVar AF < 0.01, and
  absent from `gnomad_frequencies`, `found = FALSE`, or `COALESCE(popmax_af, af) < 0.01`):
    - 2a: Strand-aware canonical intronic ±2 bp splice-site SNVs genome-wide
      (against GENCODE v46 exon `donor_pos` / `acceptor_pos` in `gencode_features`;
      never exonic bases).
    - 2b: AlphaMissense `ambiguous`, `likely_pathogenic`, or `pathogenic` SNVs
      (when `alphamissense_scores` is populated).
    - 2c: Rare SNVs hitting GENCODE v46 splice regions (±20 bp of exon
      boundaries), CDS/exons, UTRs, or TSS promoters (clamped to never spill
      past the 3' end of short genes) inside the priority gene panel:
      ACMG SF v3.2 + CARRIER_PANEL + lab/biomarker-linked genes
      (`prior_phenotype_map.json`). Confirmed-rare SNVs are prioritized ahead
      of unknown-AF SNVs, and splice/CDS ahead of UTR/promoter.

Already-cached variants in `alphagenome_avi_scores` are excluded BEFORE
applying `limit`, making re-runs resumable and idempotent. When
`ALPHAGENOME_API_KEY` is unset or no live runner/SDK is available, batch
seeding skips/fails fast cleanly (never spinning 1,500 iterations and never
failing an import).
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

from backend.services.alphagenome import (
    Fetcher,
    InvalidVariantError,
    MissingApiKeyError,
    SdkUnavailableError,
    api_key_configured,
    create_atlas_client,
    fetch_batch_via_uv,
    find_avi_runner_script,
    get_avi_score,
    normalize_chrom,
    store_avi_score,
    validate_variant,
)
from backend.services.db_context import NoDbContext, PrincipalChanged, PrincipalConflict
from backend.services.disclosure import apoe_hidden, row_is_apoe
from backend.services.evidence_tiers import ACMG_SF_V32
from backend.services.site_calls import _query_with_savepoint
from backend.services.wgs_stages import CARRIER_PANEL

_TENANCY_ERRORS = (NoDbContext, PrincipalChanged, PrincipalConflict)

logger = logging.getLogger(__name__)
Log = Callable[[str], None]

DEFAULT_CANDIDATE_LIMIT = 1500
MIN_DEPTH = 20
MIN_GQ = 20
RARE_AF_THRESHOLD = 0.01
SPLICE_CANONICAL_BP = 2
SPLICE_REGION_BP = 20
PROMOTER_WINDOW_BP = 2000
UV_BATCH_SIZE = 25

# Baseline lab/biomarker-linked genes paired with prior_phenotype_map.json.
_LAB_BIOMARKER_GENES_BASE: frozenset[str] = frozenset({
    "UGT1A1", "SLCO1B1", "LPA", "MTHFR", "PNPLA3", "TM6SF2", "MBOAT7",
    "HSD17B13", "GC", "HFE", "F5", "F2", "PCSK9", "LDLR", "APOB", "CETP",
    "GCKR", "TCF7L2", "SERPINA1", "G6PD",
})

_TIER2C_FEATURE_RANK = {
    "splice_region": 0,
    "cds": 1,
    "five_prime_utr": 2,
    "three_prime_utr": 2,
    "exon": 3,
    "transcript": 4,  # promoter match
}


def load_lab_biomarker_genes() -> frozenset[str]:
    """Load lab/biomarker-linked gene symbols from `prior_phenotype_map.json`
    plus baseline clinical biomarker genes."""
    genes = set(_LAB_BIOMARKER_GENES_BASE)
    map_path = (
        Path(__file__).resolve().parent.parent
        / "backend" / "data" / "prior_phenotype_map.json"
    )
    try:
        payload = json.loads(map_path.read_text(encoding="utf-8"))
        for entry in payload.get("entries") or []:
            prior = entry.get("prior") or {}
            pgx_gene = prior.get("pgx_gene")
            if pgx_gene:
                genes.add(str(pgx_gene).strip().upper())
            for site in prior.get("sites") or []:
                name = str(site.get("name") or "")
                m = re.match(r"^([A-Z][A-Z0-9]{1,10})\b", name)
                if m and m.group(1) not in ("C677T", "C282Y", "H63D"):
                    genes.add(m.group(1))
    except Exception as e:  # noqa: BLE001
        logger.debug("could not parse prior_phenotype_map.json: %s", type(e).__name__)
    return frozenset(genes)


def priority_panel_genes() -> frozenset[str]:
    """ACMG SF v3.2 + recessive carrier panel + lab/biomarker-linked genes."""
    return (
        {g.upper() for g in ACMG_SF_V32}
        | {g.upper() for g in CARRIER_PANEL}
        | load_lab_biomarker_genes()
    )


def _safe_fetchall(conn, name: str, sql: str, params: list[Any]) -> list[dict[str, Any]]:
    rows = _query_with_savepoint(conn, name, lambda: conn.execute(sql, params).fetchall())
    return [dict(r) for r in rows] if rows else []


def _load_cached_keys(conn) -> set[tuple[str, int, str, str]]:
    rows = _safe_fetchall(
        conn,
        "sp_ag_cached",
        "SELECT chrom, pos, ref, alt FROM alphagenome_avi_scores",
        [],
    )
    return {
        (normalize_chrom(r["chrom"]), int(r["pos"]), str(r["ref"]).upper(), str(r["alt"]).upper())
        for r in rows
    }


def _load_gnomad_map(conn) -> dict[tuple[str, int, str, str], Optional[float]]:
    """Map `(chrom, pos, ref, alt) -> effective AF` (0.0 when `found = FALSE`)."""
    rows = _safe_fetchall(
        conn,
        "sp_ag_gnomad",
        "SELECT chrom, pos, ref, alt, found, popmax_af, af FROM gnomad_frequencies",
        [],
    )
    out: dict[tuple[str, int, str, str], Optional[float]] = {}
    for r in rows:
        key = (normalize_chrom(r["chrom"]), int(r["pos"]), str(r["ref"]).upper(), str(r["alt"]).upper())
        if not r.get("found"):
            out[key] = 0.0
        elif r.get("popmax_af") is not None:
            out[key] = float(r["popmax_af"])
        elif r.get("af") is not None:
            out[key] = float(r["af"])
        else:
            out[key] = None
    return out


def _load_clinvar_tier2_exclusions(conn, user_id: int) -> set[tuple[str, int, str, str]]:
    """Carried SNVs that are ClinVar Benign/Likely benign (without VUS/Conflicting)
    or have ClinVar population AF >= 0.01 — excluded from Tier 2 so common
    polymorphisms do not starve rare candidate slots."""
    uid = int(user_id)
    rows: Optional[list[dict[str, Any]]] = None
    try:
        from backend.services.genome_views import own_clinvar
        table_expr = own_clinvar()
        mv_raw = _query_with_savepoint(
            conn,
            "sp_ag_cv_excl_mv",
            lambda: conn.execute(
                f"""
                SELECT DISTINCT chrom, pos, ref, alt,
                       clinical_significance, af_exac, af_tgp, af_esp
                FROM {table_expr}
                WHERE user_id = ?
                  AND allele_match = TRUE
                  AND LENGTH(ref) = 1 AND LENGTH(alt) = 1
                  AND zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
                """,
                [uid],
            ).fetchall(),
        )
        if mv_raw is not None:
            rows = [dict(r) for r in mv_raw]
    except _TENANCY_ERRORS:
        raise
    except Exception:  # noqa: BLE001
        rows = None
    if rows is None:
        rows = _safe_fetchall(
            conn,
            "sp_ag_cv_excl",
            """
            SELECT DISTINCT v.chrom, v.pos, v.ref, v.alt,
                   c.clinical_significance, c.af_exac, c.af_tgp, c.af_esp
            FROM variants v
            JOIN clinvar_annotations c
              ON v.chrom = c.chrom AND v.pos = c.pos AND v.ref = c.ref AND v.alt = c.alt
            WHERE v.user_id = ?
              AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
            """,
            [uid],
        )
    excluded: set[tuple[str, int, str, str]] = set()
    for r in rows:
        ref = str(r.get("ref") or "").upper()
        alt = str(r.get("alt") or "").upper()
        if len(ref) != 1 or len(alt) != 1:
            continue
        key = (normalize_chrom(r["chrom"]), int(r["pos"]), ref, alt)
        sig = str(r.get("clinical_significance") or "").lower()
        is_benign_only = (
            ("benign" in sig)
            and ("uncertain" not in sig)
            and ("conflicting" not in sig)
            and ("pathogenic" not in sig)
            and ("vus" not in sig)
        )
        afs = [float(r[k]) for k in ("af_exac", "af_tgp", "af_esp") if r.get(k) is not None]
        is_common_cv = bool(afs and max(afs) >= RARE_AF_THRESHOLD)
        if is_benign_only or is_common_cv:
            excluded.add(key)
    return excluded


def _af_rarity_status(
    key: tuple[str, int, str, str],
    gnomad_map: dict[tuple[str, int, str, str], Optional[float]],
    clinvar_excluded: set[tuple[str, int, str, str]],
) -> tuple[bool, int]:
    """Return `(eligible_rare, rank)` where `rank=0` is confirmed-rare in gnomAD
    (`found=FALSE` or `af < 0.01`) and `rank=1` is unknown AF."""
    if key in clinvar_excluded:
        return False, 2
    if key not in gnomad_map:
        return True, 1
    af = gnomad_map[key]
    if af is None:
        return True, 1
    if af < RARE_AF_THRESHOLD:
        return True, 0
    return False, 2


def select_avi_candidates(
    conn,
    user_id: int,
    limit: int = DEFAULT_CANDIDATE_LIMIT,
) -> list[dict[str, Any]]:
    """Select up to `limit` uncached high-priority carried SNVs for AVI scoring.

    Excludes variants already cached in `alphagenome_avi_scores` before
    counting toward `limit`, and excludes hidden APOE sites/genes when the
    user has not opted into APOE disclosure.
    """
    if limit <= 0:
        return []

    from backend.services.app_rls import set_local_timeouts
    set_local_timeouts(conn, statement="5min")

    cached = _load_cached_keys(conn)
    hide_apoe = apoe_hidden(conn, user_id)
    gnomad_map = _load_gnomad_map(conn)
    clinvar_excluded = _load_clinvar_tier2_exclusions(conn, user_id)

    selected: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str, str]] = set()

    def _add(
        chrom: str,
        pos: int,
        ref: str,
        alt: str,
        rsid: Optional[str],
        tier: int,
        reason: str,
        gene_symbol: Optional[str] = None,
    ) -> bool:
        try:
            key = validate_variant(chrom, pos, ref, alt)
        except InvalidVariantError:
            return False
        if key in cached or key in seen:
            return False
        if key[0] == "chrM":
            return False
        if len(key[2]) != 1 or len(key[3]) != 1:
            return False
        if hide_apoe and row_is_apoe({
            "chrom": key[0],
            "pos": key[1],
            "ref": key[2],
            "rsid": rsid,
            "gene_symbol": gene_symbol,
        }):
            return False
        seen.add(key)
        selected.append({
            "chrom": key[0],
            "pos": key[1],
            "ref": key[2],
            "alt": key[3],
            "rsid": rsid,
            "tier": tier,
            "reason": reason,
            "gene_symbol": gene_symbol,
        })
        return len(selected) >= limit

    uid = int(user_id)

    # ── Tier 1: Carried ClinVar VUS / Uncertain / Conflicting SNVs ─────────
    # Read `own_clinvar()` (pre-joined materialized view on Postgres) joined to
    # `variants` by PK so we avoid a 5M × 4.3M Nested Loop; fall back to direct
    # join on minimal SQLite test schemas without the matview (HUD-517).
    tier1_rows: Optional[list[dict[str, Any]]] = None
    try:
        from backend.services.genome_views import own_clinvar
        table_expr = own_clinvar()
        mv_t1 = _query_with_savepoint(
            conn,
            "sp_ag_tier1_mv",
            lambda: conn.execute(
                f"""
                SELECT DISTINCT user_clinvar_variants.chrom, user_clinvar_variants.pos,
                       user_clinvar_variants.ref, user_clinvar_variants.alt,
                       user_clinvar_variants.rsid, user_clinvar_variants.gene_symbol,
                       user_clinvar_variants.clinical_significance
                FROM {table_expr}
                JOIN variants v ON v.id = user_clinvar_variants.variant_id AND v.user_id = ?
                WHERE user_clinvar_variants.user_id = ?
                  AND user_clinvar_variants.allele_match = TRUE
                  AND LENGTH(user_clinvar_variants.ref) = 1
                  AND LENGTH(user_clinvar_variants.alt) = 1
                  AND user_clinvar_variants.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
                  AND v.depth >= ?
                  AND v.genotype_quality >= ?
                  AND (
                      LOWER(COALESCE(user_clinvar_variants.clinical_significance, '')) LIKE '%uncertain%'
                      OR LOWER(COALESCE(user_clinvar_variants.clinical_significance, '')) LIKE '%conflicting%'
                      OR LOWER(COALESCE(user_clinvar_variants.clinical_significance, '')) LIKE '%vus%'
                  )
                ORDER BY user_clinvar_variants.chrom, user_clinvar_variants.pos,
                         user_clinvar_variants.ref, user_clinvar_variants.alt
                """,
                [uid, uid, MIN_DEPTH, MIN_GQ],
            ).fetchall(),
        )
        if mv_t1 is not None:
            tier1_rows = [dict(r) for r in mv_t1]
    except _TENANCY_ERRORS:
        raise
    except Exception:  # noqa: BLE001
        tier1_rows = None
    if tier1_rows is None:
        tier1_rows = _safe_fetchall(
            conn,
            "sp_ag_tier1",
            """
            SELECT DISTINCT v.chrom, v.pos, v.ref, v.alt, v.rsid, c.gene_symbol, c.clinical_significance
            FROM variants v
            JOIN clinvar_annotations c
              ON v.chrom = c.chrom AND v.pos = c.pos AND v.ref = c.ref AND v.alt = c.alt
            WHERE v.user_id = ?
              AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
              AND v.depth >= ?
              AND v.genotype_quality >= ?
              AND (
                  LOWER(COALESCE(c.clinical_significance, '')) LIKE '%uncertain%'
                  OR LOWER(COALESCE(c.clinical_significance, '')) LIKE '%conflicting%'
                  OR LOWER(COALESCE(c.clinical_significance, '')) LIKE '%vus%'
              )
            ORDER BY v.chrom, v.pos, v.ref, v.alt
            """,
            [uid, MIN_DEPTH, MIN_GQ],
        )
    for r in tier1_rows:
        if _add(r["chrom"], r["pos"], r["ref"], r["alt"], r.get("rsid"), 1, "clinvar_vus_or_conflicting", r.get("gene_symbol")):
            return selected

    # ── Tier 2a: Genome-wide strand-aware canonical intronic ±2 bp splice SNVs
    # Expand each exon's canonical donor/acceptor offsets in a single pass over
    # `gencode_features` and join on exact `(chrom, pos)` equality so Postgres
    # uses `idx_variants_chrom_pos` instead of a 40B-pair 4-way OR nested loop
    # (HUD-517). Omit `COALESCE(...)` and `LENGTH(...)` from `variants` predicates
    # so the planner uses real column stats; `_add()` enforces SNV alleles.
    offset_union = " UNION ALL ".join(
        f"SELECT '{kind}' AS kind, {d} AS d"
        for kind in ("d", "a")
        for d in range(1, SPLICE_CANONICAL_BP + 1)
    )
    splice_rows = _safe_fetchall(
        conn,
        "sp_ag_tier2a",
        f"""
        SELECT DISTINCT v.chrom, v.pos, v.ref, v.alt, v.rsid, s.gene_symbol
        FROM variants v
        JOIN (
            SELECT g.chrom,
                   CASE
                       WHEN o.kind = 'd' AND COALESCE(g.strand, '+') <> '-' THEN g.donor_pos + o.d
                       WHEN o.kind = 'd' THEN g.donor_pos - o.d
                       WHEN o.kind = 'a' AND COALESCE(g.strand, '+') <> '-' THEN g.acceptor_pos - o.d
                       ELSE g.acceptor_pos + o.d
                   END AS pos,
                   g.gene_symbol
            FROM gencode_features g
            JOIN ({offset_union}) o
              ON (o.kind = 'd' AND g.donor_pos IS NOT NULL)
              OR (o.kind = 'a' AND g.acceptor_pos IS NOT NULL)
            WHERE g.feature_type = 'exon'
        ) s
          ON v.chrom = s.chrom AND v.pos = s.pos
        WHERE v.user_id = ?
          AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
          AND v.depth >= ?
          AND v.genotype_quality >= ?
        ORDER BY v.chrom, v.pos, v.ref, v.alt
        """,
        [uid, MIN_DEPTH, MIN_GQ],
    )
    for r in splice_rows:
        if len(str(r.get("ref") or "")) != 1 or len(str(r.get("alt") or "")) != 1:
            continue
        key = (normalize_chrom(r["chrom"]), int(r["pos"]), str(r["ref"]).upper(), str(r["alt"]).upper())
        rare_ok, _ = _af_rarity_status(key, gnomad_map, clinvar_excluded)
        if not rare_ok:
            continue
        if _add(r["chrom"], r["pos"], r["ref"], r["alt"], r.get("rsid"), 2, "canonical_splice_site", r.get("gene_symbol")):
            return selected

    # ── Tier 2b: AlphaMissense ambiguous / pathogenic rare SNVs ────────────
    am_rows = _safe_fetchall(
        conn,
        "sp_ag_tier2b",
        """
        SELECT DISTINCT v.chrom, v.pos, v.ref, v.alt, v.rsid, am.am_class, am.am_pathogenicity
        FROM variants v
        JOIN alphamissense_scores am
          ON v.chrom = am.chrom AND v.pos = am.pos AND v.ref = am.ref AND v.alt = am.alt
        WHERE v.user_id = ?
          AND v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
          AND v.depth >= ?
          AND v.genotype_quality >= ?
          AND LOWER(COALESCE(am.am_class, '')) IN ('ambiguous', 'pathogenic', 'likely_pathogenic')
        ORDER BY am.am_pathogenicity DESC, v.chrom, v.pos
        """,
        [uid, MIN_DEPTH, MIN_GQ],
    )
    for r in am_rows:
        if len(str(r.get("ref") or "")) != 1 or len(str(r.get("alt") or "")) != 1:
            continue
        key = (normalize_chrom(r["chrom"]), int(r["pos"]), str(r["ref"]).upper(), str(r["alt"]).upper())
        rare_ok, _ = _af_rarity_status(key, gnomad_map, clinvar_excluded)
        if not rare_ok:
            continue
        reason = f"alphamissense_{str(r.get('am_class') or 'flagged').lower()}"
        if _add(r["chrom"], r["pos"], r["ref"], r["alt"], r.get("rsid"), 2, reason):
            return selected

    # ── Tier 2c: Priority panel genes (ACMG SF v3.2 + Carrier + Lab genes) ─
    # Fetch GENCODE features for the ~120 panel genes first (uses
    # idx_gencode_features_gene_upper), merge into compact per-chromosome spans,
    # query `variants` per span via `idx_variants_chrom_pos`, and classify
    # splice regions (±20 bp), CDS/exons, UTRs, and clamped promoters in Python.
    panel = sorted(priority_panel_genes())
    if panel:
        marks = ", ".join("?" for _ in panel)
        feat_rows = _safe_fetchall(
            conn,
            "sp_ag_tier2c_feats",
            f"""
            SELECT chrom, start_pos, end_pos, strand, feature_type, gene_symbol,
                   donor_pos, acceptor_pos
            FROM gencode_features
            WHERE UPPER(gene_symbol) IN ({marks})
              AND feature_type IN ('cds', 'five_prime_utr', 'three_prime_utr', 'exon', 'transcript')
            """,
            [*panel],
        )
        by_chrom_feats: dict[str, list[dict[str, Any]]] = {}
        raw_spans: dict[str, list[tuple[int, int]]] = {}
        for f in feat_rows:
            chrom = str(f["chrom"])
            by_chrom_feats.setdefault(chrom, []).append(f)
            ft = f["feature_type"]
            st = int(f["start_pos"])
            en = int(f["end_pos"])
            if ft == "transcript":
                if (f.get("strand") or "+") != "-":
                    lo, hi = max(1, st - PROMOTER_WINDOW_BP), min(en, st + PROMOTER_WINDOW_BP)
                else:
                    lo, hi = max(st, en - PROMOTER_WINDOW_BP), en + PROMOTER_WINDOW_BP
            elif ft == "exon":
                lo = max(1, st - SPLICE_REGION_BP)
                hi = en + SPLICE_REGION_BP
                for sp in (f.get("donor_pos"), f.get("acceptor_pos")):
                    if sp is not None:
                        lo = min(lo, max(1, int(sp) - SPLICE_REGION_BP))
                        hi = max(hi, int(sp) + SPLICE_REGION_BP)
            else:
                lo, hi = st, en
            if hi >= lo:
                raw_spans.setdefault(chrom, []).append((lo, hi))

        panel_rows: list[dict[str, Any]] = []
        seen_panel_hits: set[tuple[str, int, str, str, str, str]] = set()
        for chrom in sorted(raw_spans):
            spans = sorted(raw_spans[chrom])
            merged: list[tuple[int, int]] = []
            for lo, hi in spans:
                if merged and lo <= merged[-1][1] + 1:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
                else:
                    merged.append((lo, hi))
            feats = by_chrom_feats[chrom]
            for lo, hi in merged:
                vrows = _safe_fetchall(
                    conn,
                    "sp_ag_tier2c_vars",
                    """
                    SELECT DISTINCT chrom, pos, ref, alt, rsid
                    FROM variants
                    WHERE user_id = ?
                      AND chrom = ?
                      AND pos BETWEEN ? AND ?
                      AND zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous')
                      AND depth >= ?
                      AND genotype_quality >= ?
                    """,
                    [uid, chrom, lo, hi, MIN_DEPTH, MIN_GQ],
                )
                for vr in vrows:
                    ref_s = str(vr.get("ref") or "")
                    alt_s = str(vr.get("alt") or "")
                    if len(ref_s) != 1 or len(alt_s) != 1:
                        continue
                    vpos = int(vr["pos"])
                    for f in feats:
                        ft = f["feature_type"]
                        st = int(f["start_pos"])
                        en = int(f["end_pos"])
                        matched: Optional[str] = None
                        if ft == "exon":
                            donor = f.get("donor_pos")
                            acceptor = f.get("acceptor_pos")
                            if (donor is not None and abs(vpos - int(donor)) <= SPLICE_REGION_BP) or (
                                acceptor is not None and abs(vpos - int(acceptor)) <= SPLICE_REGION_BP
                            ):
                                matched = "splice_region"
                            elif st <= vpos <= en:
                                matched = "exon"
                        elif ft in ("cds", "five_prime_utr", "three_prime_utr"):
                            if st <= vpos <= en:
                                matched = ft
                        elif ft == "transcript":
                            if (f.get("strand") or "+") != "-":
                                if (st - PROMOTER_WINDOW_BP) <= vpos <= en and vpos <= st + PROMOTER_WINDOW_BP:
                                    matched = "transcript"
                            else:
                                if st <= vpos <= (en + PROMOTER_WINDOW_BP) and vpos >= en - PROMOTER_WINDOW_BP:
                                    matched = "transcript"
                        if matched is not None:
                            gene_sym = str(f.get("gene_symbol") or "")
                            dedup_k = (chrom, vpos, ref_s.upper(), alt_s.upper(), gene_sym, matched)
                            if dedup_k not in seen_panel_hits:
                                seen_panel_hits.add(dedup_k)
                                panel_rows.append({
                                    "chrom": chrom,
                                    "pos": vpos,
                                    "ref": ref_s,
                                    "alt": alt_s,
                                    "rsid": vr.get("rsid"),
                                    "gene_symbol": f.get("gene_symbol"),
                                    "feature_type": ft,
                                    "matched_region": matched,
                                })

        # Prioritize confirmed-rare ahead of unknown-AF, and splice/CDS ahead of UTR/promoter.
        ranked_panel: list[tuple[tuple, dict[str, Any]]] = []
        for r in panel_rows:
            key = (normalize_chrom(r["chrom"]), int(r["pos"]), str(r["ref"]).upper(), str(r["alt"]).upper())
            rare_ok, af_rank = _af_rarity_status(key, gnomad_map, clinvar_excluded)
            if not rare_ok:
                continue
            region = str(r.get("matched_region") or r.get("feature_type") or "region")
            feat_rank = _TIER2C_FEATURE_RANK.get(region, 5)
            ranked_panel.append(((af_rank, feat_rank, key[0], key[1], key[2], key[3]), r))
        ranked_panel.sort(key=lambda item: item[0])

        for _, r in ranked_panel:
            region = str(r.get("matched_region") or r.get("feature_type") or "region")
            reason = f"panel_{region}"
            if _add(r["chrom"], r["pos"], r["ref"], r["alt"], r.get("rsid"), 2, reason, r.get("gene_symbol")):
                return selected

    return selected


def seed_alphagenome_avi(
    conn,
    user_id: int,
    *,
    limit: int = DEFAULT_CANDIDATE_LIMIT,
    rate_limit_s: float = 0.1,
    fetcher: Optional[Fetcher] = None,
    log: Log = print,
) -> dict[str, Any]:
    """Score prioritized uncached variants for `user_id` into `alphagenome_avi_scores`.

    Skips cleanly without failing when `ALPHAGENOME_API_KEY` is unset (unless
    a custom `fetcher` is passed). Reuses a single gRPC client when the
    in-process `alphagenome` SDK is installed, or batches through `uv run` in
    chunks of 25 when the genomics plugin runner is available. Fails fast
    immediately (0 sleeps) when neither live backend is installed.
    """
    if fetcher is None and not api_key_configured():
        log("AlphaGenome AVI scoring skipped: ALPHAGENOME_API_KEY is not set")
        return {
            "skipped": True,
            "reason": "ALPHAGENOME_API_KEY not set",
            "candidates": 0,
            "scored": 0,
            "found": 0,
            "not_found": 0,
            "errors": 0,
        }

    # Resolve live backend BEFORE pulling/looping candidates so we fail fast
    # instead of spinning across 1,500 variants when no SDK/runner exists.
    sdk_client = None
    use_uv_batches = False
    if fetcher is None:
        try:
            sdk_client = create_atlas_client()
        except MissingApiKeyError:
            log("AlphaGenome AVI scoring skipped: ALPHAGENOME_API_KEY is not set")
            return {
                "skipped": True,
                "reason": "ALPHAGENOME_API_KEY not set",
                "candidates": 0,
                "scored": 0,
                "found": 0,
                "not_found": 0,
                "errors": 0,
            }
        except SdkUnavailableError:
            import shutil
            if shutil.which("uv") and find_avi_runner_script() is not None:
                use_uv_batches = True
            else:
                log("AlphaGenome AVI scoring skipped: neither alphagenome SDK nor uv runner is available")
                return {
                    "skipped": True,
                    "reason": "alphagenome SDK / uv runner unavailable",
                    "candidates": 0,
                    "scored": 0,
                    "found": 0,
                    "not_found": 0,
                    "errors": 0,
                }

    candidates = select_avi_candidates(conn, user_id, limit=limit)
    # Release the read transaction before running multi-minute uv/gRPC fetches
    # so the connection never sits idle in transaction past hh_app's timeout.
    conn.rollback()
    log(f"AlphaGenome AVI seed: {len(candidates)} uncached candidate SNVs (cap={limit})")
    stats: dict[str, Any] = {
        "skipped": False,
        "candidates": len(candidates),
        "scored": 0,
        "found": 0,
        "not_found": 0,
        "errors": 0,
    }
    if not candidates:
        return stats

    if use_uv_batches:
        for i in range(0, len(candidates), UV_BATCH_SIZE):
            chunk = candidates[i:i + UV_BATCH_SIZE]
            keys = [(c["chrom"], int(c["pos"]), c["ref"], c["alt"]) for c in chunk]
            try:
                batch_res = fetch_batch_via_uv(keys)
            except (MissingApiKeyError, SdkUnavailableError) as exc:
                log(f"AlphaGenome AVI batch aborted ({type(exc).__name__})")
                stats["errors"] += len(candidates) - i
                break
            except Exception as exc:  # noqa: BLE001
                log(f"AlphaGenome AVI batch error ({type(exc).__name__})")
                stats["errors"] += len(chunk)
                continue
            for key in keys:
                try:
                    stored = store_avi_score(conn, *key, batch_res.get(key))
                    stats["scored"] += 1
                    if stored.get("found"):
                        stats["found"] += 1
                    else:
                        stats["not_found"] += 1
                except Exception as exc:  # noqa: BLE001
                    stats["errors"] += 1
                    log(f"AlphaGenome AVI cache write error ({type(exc).__name__})")
            log(f"  AlphaGenome AVI progress: {min(i + len(chunk), len(candidates))}/{len(candidates)} ({stats['found']} found)")
        log(f"AlphaGenome AVI seed done: {stats}")
        return stats

    for idx, c in enumerate(candidates, start=1):
        try:
            res = get_avi_score(
                conn,
                c["chrom"],
                c["pos"],
                c["ref"],
                c["alt"],
                allow_fetch=True,
                fetcher=fetcher,
                client=sdk_client,
            )
            if res is None:
                stats["errors"] += 1
            else:
                stats["scored"] += 1
                if res.get("found"):
                    stats["found"] += 1
                else:
                    stats["not_found"] += 1
        except Exception as exc:  # noqa: BLE001
            stats["errors"] += 1
            log(f"  AlphaGenome AVI error ({type(exc).__name__})")
        if idx % 100 == 0:
            log(f"  AlphaGenome AVI progress: {idx}/{len(candidates)} ({stats['found']} found)")
        if rate_limit_s > 0 and idx < len(candidates):
            time.sleep(rate_limit_s)

    log(f"AlphaGenome AVI seed done: {stats}")
    return stats
