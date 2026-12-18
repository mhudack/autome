"""Evidence tiers, assigned deterministically from source fields.

A tier is a property of an annotation, set at annotation time and carried
by everything downstream — the insight generator receives it as input and
cannot change it, the action extractor may only draw on T1, the UI hides
T3 by default. "Preliminary" was a word the generator chose; a tier is a
rule, named on the row (`tier_rule`), so any tier can be audited.

  T1  PRS from a GWAS of n >= 100k with published external validation;
      ClinVar P/LP with >= 2 review stars in an ACMG SF v3.2 gene
      (allele-exact match); PharmGKB 1A/1B; a PharmCAT (CPIC) diplotype
      call whose reference-filled positions are depth-confirmed.
  T2  A single-variant finding with a typed effect, its interval and
      n >= 10k; ClinVar 1-star P/LP, or >= 2-star P/LP outside the ACMG
      SF genes; PharmGKB 2A/2B; a PharmCAT call whose reference-filled
      positions are unconfirmed; a called APOE diplotype.
  T3  SNPedia magnitude alone; zero-star or conflicting ClinVar; an
      association with no typed effect, no interval or a small study;
      any count- or load-based statement; PharmGKB 3/4; an allele that
      could not be verified.

TIER_RULES_VERSION changes whenever a rule here changes; the stored
version is compared at startup and every genome is re-tiered when it
differs (backend/services/pipeline_versions.py).
"""

from __future__ import annotations

import re
from typing import Any, Optional

TIER_RULES_VERSION = "2026-09-26.1"

# ACMG SF v3.2 (Miller et al., Genet Med 2023): the genes for which the
# ACMG recommends reporting secondary findings. 81 genes.
ACMG_SF_V32: frozenset[str] = frozenset("""
APC RET BRCA1 BRCA2 PALB2 SDHD SDHAF2 SDHC SDHB MAX TMEM127 BMPR1A SMAD4 TP53
MLH1 MSH2 MSH6 PMS2 MEN1 MUTYH NF2 STK11 PTEN RB1 TSC1 TSC2 VHL WT1
ACTA2 MYH11 FBN1 TGFBR1 TGFBR2 SMAD3 TTN COL3A1 BAG3 DES LMNA MYH7 PLN RBM20
SCN5A TNNC1 TNNT2 TPM1 DSP PKP2 DSG2 DSC2 TMEM43 CASQ2 RYR2 TRDN KCNQ1 KCNH2
ACTC1 MYBPC3 MYL2 MYL3 PRKAG2 CALM1 CALM2 CALM3 FLNC LDLR APOB PCSK9
BTD GAA OTC GLA HFE ACVRL1 ENG RYR1 CACNA1S ATP7B TTR HNF1A RPE65
""".split())

TIERS = ("T1", "T2", "T3")
_RANK = {"T1": 0, "T2": 1, "T3": 2}

# Risk language a T3 verdict may not use.
RISK_LANGUAGE = re.compile(
    r"\b(risk|risks|risky|elevated|increased|higher (?:chance|likelihood|odds|risk)|"
    r"lower (?:chance|likelihood|odds|risk)|predispos\w*|susceptib\w*|protective|"
    r"protects?|carrier|pathogenic|likely to develop)\b", re.IGNORECASE)

# What a verdict may say, per tier. T3 is descriptive only.
VERDICT_VOCABULARY: dict[str, str] = {
    "T1": "any short clause about this person, including risk, carrier status and drug response",
    "T2": "a measured tilt (\"modestly higher than average\", \"typical\", \"carrier — one copy\"), never a diagnosis",
    "T3": "descriptive only — \"association reported\", \"variant present\", \"typical genotype\"; "
          "no risk, protective, carrier or predisposition language",
}


def best(*tiers: Optional[str]) -> str:
    """The strongest tier among those given (T1 beats T3); T3 when none."""
    present = [t for t in tiers if t in _RANK]
    return min(present, key=lambda t: _RANK[t]) if present else "T3"


def is_pathogenic(sig: Optional[str]) -> bool:
    s = (sig or "").strip()
    return (s.startswith("Pathogenic") or s.startswith("Likely pathogenic")) and "onflicting" not in s


def tier_clinvar(clinical_significance: Optional[str], review_stars: Optional[int],
                 gene_symbol: Optional[str], allele_exact: bool = True) -> tuple[str, str]:
    """ClinVar entry → (tier, rule)."""
    if not allele_exact:
        return "T3", "clinvar: allele not verified"
    if not is_pathogenic(clinical_significance):
        if "onflicting" in (clinical_significance or ""):
            return "T3", "clinvar: conflicting classification"
        return "T3", "clinvar: not P/LP"
    stars = review_stars or 0
    genes = {g.strip().upper() for g in re.split(r"[;,|/ ]+", gene_symbol or "") if g.strip()}
    if stars >= 2 and genes & ACMG_SF_V32:
        return "T1", "clinvar: P/LP, >= 2 stars, ACMG SF v3.2 gene, allele-exact"
    if stars >= 2:
        return "T2", "clinvar: P/LP, >= 2 stars, outside ACMG SF genes"
    if stars == 1:
        return "T2", "clinvar: P/LP, 1 star"
    return "T3", "clinvar: P/LP with no assertion criteria (0 stars)"


def tier_pharmgkb(evidence_level: Optional[str]) -> tuple[str, str]:
    lvl = (evidence_level or "").strip().upper()
    if lvl in ("1A", "1B"):
        return "T1", f"pharmgkb: level {lvl}"
    if lvl in ("2A", "2B"):
        return "T2", f"pharmgkb: level {lvl}"
    if lvl:
        return "T3", f"pharmgkb: level {lvl}"
    return "T3", "pharmgkb: no evidence level"


def tier_snpedia() -> tuple[str, str]:
    return "T3", "snpedia: magnitude-only"


def parse_n(sample_size: Optional[str]) -> Optional[int]:
    """The first integer in a GWAS Catalog sample-size string."""
    m = re.search(r"\d[\d,]*", sample_size or "")
    return int(m.group(0).replace(",", "")) if m else None


def tier_gwas(effect_type: Optional[str], effect_direction: Optional[str], ci_95: Optional[str],
              sample_size: Optional[str], risk_allele: Optional[str] = "x") -> tuple[str, str]:
    """A GWAS Catalog association → (tier, rule). T2 needs a typed,
    directional effect with a numeric interval from n >= 10k; the catalog
    row cannot show replication on its own, so T1 is never assigned here."""
    if not risk_allele:
        return "T3", "gwas: no effect allele reported"
    n = parse_n(sample_size)
    has_ci = bool(re.search(r"\[[^\]]*\d[^\]]*\]", ci_95 or ""))
    if effect_type in ("or", "beta") and effect_direction and has_ci and n is not None and n >= 10_000:
        return "T2", f"gwas: typed {effect_type} with interval, n={n:,}"
    if effect_type is None:
        return "T3", "gwas: effect not typed"
    if not has_ci:
        return "T3", "gwas: no interval reported"
    if n is None or n < 10_000:
        return "T3", f"gwas: n={n if n is not None else 'unknown'} below 10,000"
    return "T3", "gwas: direction not reported"


def tier_prs(n_gwas: Optional[int], external_validation: Optional[bool],
             eval_count: Optional[int] = None) -> tuple[str, str]:
    """T1: training n >= 100k and validated outside the development
    study. With `eval_count` (the PGS Catalog's count of evaluation
    sample sets) validation means at least two sample sets, since the
    first is normally the developers' own; without it, the panel's
    hand-kept external_validation flag decides."""
    big = (n_gwas or 0) >= 100_000
    if eval_count is not None:
        external_validation = eval_count >= 2
        basis = f"evaluated in {eval_count} catalog sample set{'s' if eval_count != 1 else ''}"
    else:
        basis = "externally validated" if external_validation else "validation not recorded"
    if big and external_validation:
        return "T1", f"prs: n={n_gwas:,}, {basis}"
    if big or external_validation:
        return "T2", f"prs: n={n_gwas or 0:,}, {basis}"
    return "T3", f"prs: n={n_gwas or 0:,}, {basis}"


def tier_pharmcat(status: Optional[str], reference_positions_confirmed: Optional[bool]) -> tuple[str, str]:
    if status != "called":
        return "T3", f"pharmcat: status {status or 'unknown'}"
    if reference_positions_confirmed:
        return "T1", "pharmcat: CPIC diplotype, reference positions depth-confirmed"
    return "T2", "pharmcat: CPIC diplotype, reference-filled positions unconfirmed"


def tier_apoe(status: Optional[str]) -> tuple[str, str]:
    if status == "called":
        return "T2", "apoe: diplotype called from both sites"
    return "T3", "apoe: not determined"


def tier_for_item(item: dict[str, Any]) -> tuple[str, str]:
    """The tier of one insight-signal item, from its source and fields —
    the same rules as the stored columns, so an item built before a
    re-tier gets the same answer."""
    if item.get("evidence_tier") in _RANK and item.get("tier_rule"):
        return item["evidence_tier"], item["tier_rule"]
    src = item.get("source") or ""
    if src.startswith("ClinVar"):
        return tier_clinvar(item.get("significance") or item.get("clinical_significance"),
                            item.get("review_stars"), item.get("gene"))
    if src == "PharmGKB":
        return tier_pharmgkb(item.get("evidence_level"))
    if src == "SNPedia":
        return tier_snpedia()
    if src == "GWAS":
        return "T3", "gwas: per-trait aggregate (loci present)"
    if src == "PRS":
        return tier_prs(item.get("n_gwas"), item.get("external_validation"))
    if src == "PharmCAT":
        return tier_pharmcat("called" if item.get("diplotype") else None,
                             item.get("reference_positions_depth_confirmed"))
    if src == "APOE":
        return tier_apoe(item.get("status"))
    if src == "ClinGen":
        c = (item.get("classification") or "").lower()
        if c.startswith(("pathogenic", "likely pathogenic")):
            return "T2", "clingen: expert-reviewed P/LP"
        return "T3", "clingen: not P/LP"
    return "T3", "unknown source"


def verdict_allowed(tier: str, verdict: Optional[str]) -> bool:
    """T3 may not use risk language in its verdict."""
    if tier != "T3":
        return True
    return not RISK_LANGUAGE.search(verdict or "")


def constrain_verdict(tier: str, verdict: Optional[str]) -> str:
    """The verdict as the tier allows it: a T3 verdict with risk language
    is replaced by a neutral one, so the constraint is enforced rather
    than requested."""
    if verdict_allowed(tier, verdict):
        return verdict or ""
    return "association reported; not established for you"


def tier_from_confidence(confidence: Optional[str]) -> str:
    """A backfill for insights written before tiers were stored."""
    return {"established": "T1", "likely": "T2"}.get(confidence or "", "T3")


# ------------------------------------------------------------ SQL retier --

ACMG_SQL_LIST = ", ".join(f"'{g}'" for g in sorted(ACMG_SF_V32))

# Deterministic SQL for the stored columns, the same rules as above. The
# ClinVar gene test splits gene_symbol on the catalog's separators.
RETIER_SQL: dict[str, str] = {
    "clinvar_annotations": f"""
        UPDATE clinvar_annotations SET
          evidence_tier = CASE
            WHEN NOT ((clinical_significance LIKE 'Pathogenic%%' OR clinical_significance LIKE 'Likely pathogenic%%')
                      AND clinical_significance NOT LIKE '%%onflicting%%') THEN 'T3'
            WHEN COALESCE(review_stars, 0) >= 2 AND EXISTS (
                 SELECT 1 FROM regexp_split_to_table(UPPER(COALESCE(gene_symbol, '')), '[;,|/ ]+') g
                 WHERE g IN ({ACMG_SQL_LIST})) THEN 'T1'
            WHEN COALESCE(review_stars, 0) >= 1 THEN 'T2'
            ELSE 'T3' END,
          tier_rule = CASE
            WHEN clinical_significance LIKE '%%onflicting%%' THEN 'clinvar: conflicting classification'
            WHEN NOT (clinical_significance LIKE 'Pathogenic%%' OR clinical_significance LIKE 'Likely pathogenic%%') THEN 'clinvar: not P/LP'
            WHEN COALESCE(review_stars, 0) >= 2 AND EXISTS (
                 SELECT 1 FROM regexp_split_to_table(UPPER(COALESCE(gene_symbol, '')), '[;,|/ ]+') g
                 WHERE g IN ({ACMG_SQL_LIST})) THEN 'clinvar: P/LP, >= 2 stars, ACMG SF v3.2 gene, allele-exact'
            WHEN COALESCE(review_stars, 0) >= 2 THEN 'clinvar: P/LP, >= 2 stars, outside ACMG SF genes'
            WHEN COALESCE(review_stars, 0) = 1 THEN 'clinvar: P/LP, 1 star'
            ELSE 'clinvar: P/LP with no assertion criteria (0 stars)' END
    """,
    "pharmgkb_annotations": """
        UPDATE pharmgkb_annotations SET
          evidence_tier = CASE UPPER(COALESCE(evidence_level, ''))
            WHEN '1A' THEN 'T1' WHEN '1B' THEN 'T1' WHEN '2A' THEN 'T2' WHEN '2B' THEN 'T2' ELSE 'T3' END,
          tier_rule = CASE WHEN COALESCE(evidence_level, '') = '' THEN 'pharmgkb: no evidence level'
                           ELSE 'pharmgkb: level ' || UPPER(evidence_level) END
    """,
    "snpedia_annotations": """
        UPDATE snpedia_annotations SET evidence_tier = 'T3', tier_rule = 'snpedia: magnitude-only'
    """,
    "gwas_associations": """
        UPDATE gwas_associations SET
          evidence_tier = CASE
            WHEN risk_allele IS NULL THEN 'T3'
            WHEN effect_type IN ('or', 'beta') AND effect_direction IS NOT NULL
                 AND ci_95 ~ '\\[[^\\]]*[0-9][^\\]]*\\]'
                 AND COALESCE(NULLIF(REPLACE(substring(sample_size from '[0-9][0-9,]*'), ',', ''), '')::bigint, 0) >= 10000
              THEN 'T2'
            ELSE 'T3' END,
          tier_rule = CASE
            WHEN risk_allele IS NULL THEN 'gwas: no effect allele reported'
            WHEN effect_type IS NULL THEN 'gwas: effect not typed'
            WHEN NOT (ci_95 ~ '\\[[^\\]]*[0-9][^\\]]*\\]') THEN 'gwas: no interval reported'
            WHEN COALESCE(NULLIF(REPLACE(substring(sample_size from '[0-9][0-9,]*'), ',', ''), '')::bigint, 0) < 10000
              THEN 'gwas: n below 10,000'
            WHEN effect_direction IS NULL THEN 'gwas: direction not reported'
            ELSE 'gwas: typed ' || effect_type || ' with interval, n>=10,000' END
    """,
}


BATCH_ROWS = 100_000


def retier_annotations(conn, log=None, batch: int = BATCH_ROWS) -> dict[str, int]:
    """Re-tier every annotation table from its own fields. Returns row counts.

    The big tables (ClinVar 4.3M rows, GWAS 1M) are updated in id-range
    batches with a commit each, and rows already carrying the right tier
    are skipped: one UPDATE over 4.3M rows rewrote every tuple, filled the
    Postgres volume past 90% and put the database into read-only mode on
    Sep 26, 2026."""
    log = log or (lambda _m: None)
    out: dict[str, int] = {}
    for table, sql in RETIER_SQL.items():
        bounds = conn.execute(f"SELECT MIN(id) AS lo, MAX(id) AS hi FROM {table}").fetchone()
        lo, hi = bounds["lo"], bounds["hi"]
        if lo is None:
            out[table] = 0
            continue
        # Only rows whose tier is missing or would change: the CASE is
        # recomputed in the WHERE so an unchanged row is not rewritten.
        total = 0
        start = lo
        while start <= hi:
            end = start + batch - 1
            cur = conn.execute(sql + f" WHERE id BETWEEN {int(start)} AND {int(end)} AND evidence_tier IS DISTINCT FROM ("
                               + _tier_case(sql) + ")")
            n = getattr(cur, "rowcount", 0) or 0
            total += n
            conn.commit()
            start = end + 1
        out[table] = total
        log(f"re-tiered {table}: {total:,} rows changed")
    return out


def _tier_case(update_sql: str) -> str:
    """The evidence_tier CASE expression of an UPDATE statement, for use
    as a change predicate."""
    body = update_sql.split("evidence_tier = ", 1)[1]
    if not body.lstrip().startswith("CASE"):
        return body.split(",", 1)[0].strip()          # a literal, e.g. 'T3'
    depth = 0
    for i, ch in enumerate(body):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if depth == 0 and body[i:i + 4] == " END":
            return body[:i + 4]
    return body.split(",\n")[0]
