"""Topic clustering, two-stage partitioning, and live phenotype overlays for DNA insights.

Three usability upgrades kept isolated and pure-testable:
  1. Topic clustering before chunking: keeps ClinVar, PharmCAT, PharmGKB, PRS,
     AbsoluteRisk, PriorPhenotype, SNPedia, and GWAS items for the same
     condition or drug inside one LLM batch instead of scattering by gene name.
  2. Two-stage partitioning: separates high-signal (T1/T2, CPIC, ClinVar, APOE,
     AbsoluteRisk, PriorPhenotype) chunks from T3-only early-research chunks so
     actionable findings publish first on initial runs while T3 finishes in stage 2.
  3. Live phenotype overlays: matches stored insights to the user's current
     latest blood test results at read time (no full LLM regeneration needed)
     and builds deep-link URLs to `/blood?biomarker=<name>`.
"""

from __future__ import annotations

from datetime import date, timedelta
import re
from typing import Any, Iterable, Optional
from urllib.parse import quote


# ── 1. Topic clustering before chunking ──────────────────────────────────────

# Ordered canonical clinical/biological topic rules. Earlier rules win when an
# item's trait/condition/gene/detail matches multiple broad words.
# Note: `(?-i:...)` keeps liver enzyme acronyms (ALT/AST/GGT) case-sensitive so
# lowercase "alt" (alternate allele) never triggers the liver cluster.
_TOPIC_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("topic:apoe_alzheimer", re.compile(r"\b(apoe|alzheimer\w*|dementia)\b", re.I)),
    ("topic:cad", re.compile(r"\b(coronary|myocardial|heart attack|9p21|cad|ischemic heart|angina|atherosclerosis|coronary calcium)\b", re.I)),
    ("topic:lipids", re.compile(r"(?:lp\s*\(a\)|lipoprotein\s*\(?a\)?|\b(?:ldl|hdl|apob|apolipoprotein|lpa|cholesterols?|triglycerides?|pcsk9|ldlr|hypercholesterol\w*|lipids?)\b)", re.I)),
    ("topic:t2d_glucose", re.compile(r"\b(diabetes|hba1c|glycated|glucose|insulin|hyperinsulin\w*|tcf7l2|glycemic|metabolic syndrome)\b", re.I)),
    ("topic:bp", re.compile(r"\b(hypertension|blood pressure|systolic|diastolic|arterial stiffness|pulse wave)\b", re.I)),
    ("topic:afib", re.compile(r"\b(atrial fibrillation|afib|arrhythmia|qt interval)\b", re.I)),
    ("topic:vte", re.compile(r"\b(venous thrombo\w*|deep vein|pulmonary embolism|factor v|f5|prothrombin|f2|clotting|thrombosis)\b", re.I)),
    ("topic:iron", re.compile(r"\b(hemochromatosis|hfe|ferritin|transferrin|iron overload|iron deficiency|anemia)\b", re.I)),
    ("topic:bilirubin_liver", re.compile(r"(?-i:\b(?:ALT|AST|GGT)\b)|\b(?:gilbert|ugt1a1|bilirubin|nafld|masld|pnpla3|fatty liver|cirrhosis)\b", re.I)),
    ("topic:thyroid", re.compile(r"\b(thyroid|tsh|hypothyroid\w*|hyperthyroid\w*|graves|hashimoto)\b", re.I)),
    ("topic:cancer_breast", re.compile(r"\b(breast cancer|brca1|brca2|palb2|chek2|atm)\b", re.I)),
    ("topic:cancer_prostate", re.compile(r"\b(prostate cancer|hoxb13|psa)\b", re.I)),
    ("topic:cancer_colorectal", re.compile(r"\b(colorectal|colon cancer|lynch|mlh1|msh2|msh6|pms2|apc)\b", re.I)),
    ("topic:cancer_skin", re.compile(r"\b(melanoma|basal cell|squamous cell|mc1r|skin cancer|sunburn)\b", re.I)),
    ("topic:vitamin_d", re.compile(r"\b(vitamin d|25-oh|gc|cyp2r1|dhcr7)\b", re.I)),
    ("topic:b12_folate", re.compile(r"\b(mthfr|homocysteine|folate|folic acid|vitamin b12|fut2)\b", re.I)),
    ("topic:urate_gout", re.compile(r"\b(gout|urate|uric acid|slc2a9|abcg2)\b", re.I)),
    ("topic:kidney", re.compile(r"\b(chronic kidney|egfr|creatinine|kidney stones?|nephro\w*)\b", re.I)),
    ("topic:sleep_circadian", re.compile(r"\b(chronotype|circadian|insomnia|sleep duration|sleep apnea|morning person|per2|per3|clock)\b", re.I)),
    ("topic:caffeine", re.compile(r"\b(caffeine|coffee|cyp1a2|adora2a)\b", re.I)),
    ("topic:mood_brain", re.compile(r"\b(depression|anxiety|bipolar|schizophrenia|adhd|neuroticism|phq-9|gad-7|migraine|parkinson\w*)\b", re.I)),
    ("topic:autoimmune", re.compile(r"\b(celiac|rheumatoid|lupus|crohn\w*|ulcerative colitis|inflammatory bowel|psoriasis|multiple sclerosis|type 1 diabetes|hla-\w*)\b", re.I)),
    ("topic:eye", re.compile(r"\b(glaucoma|macular degeneration|intraocular|myopia|cataract\w*)\b", re.I)),
    ("topic:body_weight", re.compile(r"\b(body mass index|bmi|obesity|fto|mc4r|waist|adiposity)\b", re.I)),
    ("topic:alcohol", re.compile(r"\b(alcohol|adh1b|aldh2|ethanol)\b", re.I)),
    ("topic:bone", re.compile(r"\b(osteoporosis|bone mineral density|fracture\w*)\b", re.I)),
)

_HIGH_SIGNAL_SOURCES = frozenset({"PharmCAT", "ClinVar", "ClinGen", "APOE", "AbsoluteRisk", "PriorPhenotype"})


def _is_high_signal_item(item: dict[str, Any]) -> bool:
    tier = str(item.get("evidence_tier") or "T3")
    return tier in ("T1", "T2") or str(item.get("source") or "") in _HIGH_SIGNAL_SOURCES


def topic_cluster_key(item: dict[str, Any]) -> str:
    """Assign one deterministic topic cluster key to a DNA signal item."""
    source = str(item.get("source") or "")
    gene = str(item.get("gene") or "").strip().upper()
    drug = str(item.get("drug") or "").strip().lower()

    # Keep PGx drug/gene calls grouped together by pharmacogene so CPIC
    # diplotypes and PharmGKB drug rows for the same gene share a batch.
    if source in ("PharmCAT", "PharmGKB"):
        if gene:
            return f"pgx:{gene}"
        if drug:
            return f"pgx_drug:{drug.split(',')[0].strip()}"
        return "pgx:summary"

    # Build a compact text blob from structured topic fields. For T3 early-research
    # items, exclude `untrusted_text` so free-form SNPedia blurbs cannot pull a T3
    # item into a Stage 1 clinical topic cluster.
    parts = [
        item.get("trait"),
        item.get("condition"),
        item.get("prior_label"),
        item.get("prior"),
        item.get("gene"),
        item.get("detail"),
    ]
    if _is_high_signal_item(item):
        parts.append(item.get("untrusted_text"))
    blob = " ".join(str(p) for p in parts if p)
    for topic, pat in _TOPIC_PATTERNS:
        if pat.search(blob):
            return topic

    # Fall back to normalized trait/condition, then gene, then source.
    for key in ("trait", "condition", "prior_label", "prior"):
        val = str(item.get(key) or "").strip().lower()
        if val:
            norm = re.sub(r"[^a-z0-9]+", "_", val).strip("_")[:48]
            if norm:
                return f"trait:{norm}"
    if gene:
        return f"gene:{gene}"
    return f"misc:{source.lower() or 'other'}"


def _item_priority(item: dict[str, Any]) -> tuple:
    """Order stronger evidence first inside a topic cluster."""
    tier = str(item.get("evidence_tier") or "T3")
    tier_rank = {"T1": 0, "T2": 1, "T3": 2}.get(tier, 2)
    src_rank = 0 if item.get("source") in _HIGH_SIGNAL_SOURCES else 1
    return (tier_rank, src_rank, str(item.get("gene") or "~"), str(item.get("source") or ""), str(item.get("rsid") or ""), str(item.get("trait") or ""))


def cluster_and_chunk(items: list[dict[str, Any]], size: int = 25) -> list[list[dict[str, Any]]]:
    """Group items by clinical/biological topic, then pack whole topic groups
    into chunks of up to `size` so all evidence for one topic stays together.

    High-signal topics (containing T1/T2 or clinical/PGx/prior/risk items) are
    ordered before T3-only topics, enabling two-stage generation.
    """
    if size < 1:
        raise ValueError("chunk size must be positive")
    if not items:
        return []

    groups: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        groups.setdefault(topic_cluster_key(it), []).append(it)

    for grp in groups.values():
        grp.sort(key=_item_priority)

    # Sort topic groups: high-signal groups first, then strongest tier, then
    # larger multi-source groups first (better bin-packing), then key name.
    def group_sort_key(kv: tuple[str, list[dict[str, Any]]]) -> tuple:
        k, grp = kv
        has_hi = any(_is_high_signal_item(it) for it in grp)
        best_tier = min({"T1": 0, "T2": 1, "T3": 2}.get(str(it.get("evidence_tier") or "T3"), 2) for it in grp)
        return (0 if has_hi else 1, best_tier, -len(grp), k)

    ordered_groups = [grp for _, grp in sorted(groups.items(), key=group_sort_key)]

    # Pack whole topic groups into chunks without mixing high-signal groups
    # with T3-only groups (so Stage 1 stays lean and fast).
    chunks: list[list[dict[str, Any]]] = []

    def pack_bucket(bucket_groups: list[list[dict[str, Any]]]) -> None:
        current: list[dict[str, Any]] = []
        for grp in bucket_groups:
            if len(grp) > size:
                # Flush current first, then slice the oversized group cleanly.
                if current:
                    chunks.append(current)
                    current = []
                for i in range(0, len(grp), size):
                    chunks.append(grp[i:i + size])
                continue
            if len(current) + len(grp) > size:
                chunks.append(current)
                current = list(grp)
            else:
                current.extend(grp)
        if current:
            chunks.append(current)

    hi_groups = [g for g in ordered_groups if any(_is_high_signal_item(it) for it in g)]
    lo_groups = [g for g in ordered_groups if not any(_is_high_signal_item(it) for it in g)]
    pack_bucket(hi_groups)
    pack_bucket(lo_groups)
    return chunks


def partition_stage_chunks(chunks: list[list[dict[str, Any]]]) -> tuple[list[list[dict[str, Any]]], list[list[dict[str, Any]]]]:
    """Split chunks into (stage1_high_signal, stage2_early_research)."""
    stage1: list[list[dict[str, Any]]] = []
    stage2: list[list[dict[str, Any]]] = []
    for ch in chunks:
        if any(_is_high_signal_item(it) for it in ch):
            stage1.append(ch)
        else:
            stage2.append(ch)
    return stage1, stage2


# ── 3. Live phenotype overlays & biomarker deep-links ────────────────────────

LAB_STALE_DAYS = 730

# Canonical biomarker matcher: (canonical_key, insight_text_regex, lab_name_regex)
_BIOMARKER_MATCHERS: tuple[tuple[str, re.Pattern, re.Pattern], ...] = (
    ("ldl", re.compile(r"\b(ldl|low[- ]density lipoprotein|total cholesterol|high cholesterol|familial hypercholesterol\w*|hypercholesterol\w*|ldlr|pcsk9|statins?|slco1b1)\b", re.I),
     re.compile(r"\bldl\b", re.I)),
    ("apob", re.compile(r"\b(apob|apolipoprotein\s*b|ldl|total cholesterol|high cholesterol|coronary|cardiovascular)\b", re.I),
     re.compile(r"\b(apob|apolipoprotein\s*b)\b", re.I)),
    ("lpa", re.compile(r"(?:lp\s*\(a\)|lipoprotein\s*\(?a\)?|\blpa\b)", re.I),
     re.compile(r"(?:lp\s*\(a\)|lipoprotein\s*\(?a\)?)", re.I)),
    ("hdl", re.compile(r"(?<!non[- ])\bhdl\b|\bhigh[- ]density lipoprotein\b", re.I),
     re.compile(r"(?<!non[- ])\bhdl\b", re.I)),
    ("triglycerides", re.compile(r"\btriglycerides?\b", re.I),
     re.compile(r"\btriglycerides?\b", re.I)),
    ("hba1c", re.compile(r"\b(hba1c|type 2 diabetes|diabetes|glycemic|blood sugar|glucose|tcf7l2)\b", re.I),
     re.compile(r"\b(hba1c|haemoglobin a1c|hemoglobin a1c)\b", re.I)),
    ("glucose", re.compile(r"\b(fasting glucose|blood glucose|blood sugar|diabetes|insulin)\b", re.I),
     re.compile(r"\bglucose\b", re.I)),
    ("insulin", re.compile(r"\b(insulin resistance|fasting insulin|hyperinsulin\w*)\b", re.I),
     re.compile(r"\binsulin\b", re.I)),
    ("ferritin", re.compile(r"\b(ferritin|iron|hemochromatosis|hfe|transferrin)\b", re.I),
     re.compile(r"\bferritin\b", re.I)),
    ("tsat", re.compile(r"\b(transferrin saturation|hemochromatosis|hfe|iron overload)\b", re.I),
     re.compile(r"\btransferrin saturation\b", re.I)),
    ("bilirubin", re.compile(r"\b(bilirubin|gilbert|ugt1a1)\b", re.I),
     re.compile(r"\bbilirubin\b", re.I)),
    ("alt", re.compile(r"(?-i:\bALT\b)|\b(?:fatty liver|nafld|masld|pnpla3|liver enzymes?|alanine aminotransferase)\b", re.I),
     re.compile(r"(?-i:\bALT\b)|\balanine aminotransferase\b", re.I)),
    ("ggt", re.compile(r"(?-i:\bGGT\b)|\b(?:gamma[- ]glutamyl|fatty liver|alcohol)\b", re.I),
     re.compile(r"(?-i:\bGGT\b)|\bgamma[- ]glutamyl\b", re.I)),
    ("tsh", re.compile(r"\b(thyroid|tsh|hypothyroid\w*|hyperthyroid\w*)\b", re.I),
     re.compile(r"\b(tsh|thyroid stimulating)\b", re.I)),
    ("vitamin_d", re.compile(r"\b(vitamin d|25-hydroxy)\b", re.I),
     re.compile(r"\bvitamin d\b", re.I)),
    ("vitamin_b12", re.compile(r"\b(vitamin b12|b12|cobalamin|fut2)\b", re.I),
     re.compile(r"\b(vitamin b12|b12)\b", re.I)),
    ("folate", re.compile(r"\b(folate|folic acid|mthfr)\b", re.I),
     re.compile(r"\bfolate\b", re.I)),
    ("homocysteine", re.compile(r"\b(homocysteine|mthfr)\b", re.I),
     re.compile(r"\bhomocysteine\b", re.I)),
    ("crp", re.compile(r"\b(hs-?crp|c-reactive protein|crp|systemic inflammation)\b", re.I),
     re.compile(r"\b(hs-?crp|c-reactive protein|crp)\b", re.I)),
    ("urate", re.compile(r"\b(gout|urate|uric acid|slc2a9|abcg2)\b", re.I),
     re.compile(r"\b(urate|uric acid)\b", re.I)),
    ("egfr", re.compile(r"\b(kidney|egfr|creatinine|nephro\w*)\b", re.I),
     re.compile(r"\b(egfr|creatinine)\b", re.I)),
    ("testosterone", re.compile(r"\b(testosterone|shbg)\b", re.I),
     re.compile(r"\btestosterone\b", re.I)),
    ("psa", re.compile(r"\b(prostate|psa)\b", re.I),
     re.compile(r"\bpsa\b", re.I)),
    ("calcium_score", re.compile(r"\b(coronary calcium|cac|coronary artery)\b", re.I),
     re.compile(r"\bcoronary calcium\b", re.I)),
)


def _date_day(ts: Optional[str]) -> Optional[str]:
    if not ts:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(ts).strip())
    return m.group(1) if m else None


def _is_stale(day_str: Optional[str], *, today: Optional[date] = None) -> bool:
    """Return True when a YYYY-MM-DD lab date is older than LAB_STALE_DAYS."""
    if not day_str:
        return False
    try:
        parsed = date.fromisoformat(day_str)
    except ValueError:
        return False
    ref = today or date.today()
    return parsed < (ref - timedelta(days=LAB_STALE_DAYS))


def _with_savepoint(conn, name: str, fn):
    """Run `fn()` inside a SQL SAVEPOINT so any error rolls back cleanly without
    aborting an outer Postgres transaction."""
    try:
        conn.execute(f"SAVEPOINT {name}")
    except Exception:
        return fn()
    try:
        res = fn()
        conn.execute(f"RELEASE SAVEPOINT {name}")
        return res
    except Exception:
        try:
            conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
            conn.execute(f"RELEASE SAVEPOINT {name}")
        except Exception:
            pass
        raise


def _history_summary(
    latest_val: Any,
    prior_points: list[tuple[Optional[str], float]],
) -> dict[str, Any]:
    """Compute compact prior/baseline comparison metadata from chronological
    resolved readings strictly older than the latest reading."""
    if not prior_points:
        return {}
    try:
        cur = float(latest_val)
    except (TypeError, ValueError):
        return {}
    prior_vals = [v for _, v in prior_points]
    prev_day, prev_val = prior_points[-1]
    sorted_vals = sorted(prior_vals)
    mid = len(sorted_vals) // 2
    baseline_ref = (
        sorted_vals[mid]
        if len(sorted_vals) % 2 == 1
        else (sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0
    )
    trend = "stable"
    if baseline_ref != 0:
        rel = (cur - baseline_ref) / abs(baseline_ref)
        if rel > 0.10:
            trend = "rising"
        elif rel < -0.10:
            trend = "falling"
    return {
        "previous_value": round(prev_val, 3),
        "previous_date": prev_day,
        "prior_count": len(prior_vals),
        "baseline_min": round(min(prior_vals), 3),
        "baseline_max": round(max(prior_vals), 3),
        "trend": trend,
    }


def fetch_latest_biomarkers(
    conn,
    user_id: str,
    *,
    apoe_hidden: bool = False,
    today: Optional[date] = None,
    include_history: bool = False,
) -> list[dict[str, Any]]:
    """Fetch the user's newest resolved numeric value per blood biomarker
    within LAB_STALE_DAYS, matching `/blood` display names and user unit prefs.

    When `include_history=True`, attaches compact prior/baseline metadata
    (`previous_value`, `previous_date`, `prior_count`, `baseline_min`,
    `baseline_max`, `trend`) when at least one earlier resolved reading exists.

    Uses SAVEPOINTs so a missing table or column in a test fixture never aborts
    an outer Postgres transaction. Unresolved rows (stored as printed without a
    trusted unit) are always excluded.
    """
    from .disclosure import mentions_apoe

    # Preferred path: reuse /blood's load_trends + lab_units preference so
    # biomarker names, units, and values match the Blood Tests page 1:1.
    out: list[dict[str, Any]] = []
    loaded_from_trends = False
    try:
        def _load_via_trends():
            from ..routers.blood_tests import load_trends
            from . import lab_units
            from .units import units_for
            trends = load_trends(conn, user_id)
            try:
                labs_pref = _with_savepoint(
                    conn, "dna_live_units",
                    lambda: units_for(conn, user_id).get("units.labs", "si"),
                )
            except Exception:
                labs_pref = "si"
            return lab_units.apply_to_trends(trends, labs_pref)

        trends = _with_savepoint(conn, "dna_live_trends", _load_via_trends)
        loaded_from_trends = True
        for t in trends:
            if t.get("unresolved"):
                continue
            pts = t.get("data_points") or []
            if not pts:
                continue
            latest = pts[-1]
            name = str(t.get("biomarker_name") or "").strip()
            if not name or latest.get("value") is None:
                continue
            if apoe_hidden and mentions_apoe(name):
                continue
            day = _date_day(str(latest.get("date")) if latest.get("date") else None)
            if _is_stale(day, today=today):
                continue
            entry: dict[str, Any] = {
                "marker": name,
                "value": latest["value"],
                "unit": latest.get("unit") or t.get("unit"),
                "reference_low": latest.get("range_low"),
                "reference_high": latest.get("range_high"),
                "flag": latest.get("flag"),
                "date": day,
            }
            if include_history and len(pts) >= 2:
                prior_pts: list[tuple[Optional[str], float]] = []
                for p in pts[:-1]:
                    if p.get("value") is None:
                        continue
                    try:
                        prior_pts.append((_date_day(str(p.get("date")) if p.get("date") else None), float(p["value"])))
                    except (TypeError, ValueError):
                        continue
                entry.update(_history_summary(latest["value"], prior_pts))
            out.append(entry)
    except Exception:
        loaded_from_trends = False

    if loaded_from_trends:
        return out

    # Fallback for minimal SQLite test schemas that lack full blood_tests columns.
    try:
        rows = _with_savepoint(
            conn,
            "dna_live_labs",
            lambda: conn.execute("""
                SELECT res.biomarker_name, res.value, res.unit,
                       res.reference_low, res.reference_high, res.flag,
                       rep.test_date
                FROM blood_test_results res
                JOIN blood_test_reports rep ON rep.id = res.report_id
                WHERE rep.user_id = ? AND res.unresolved IS NULL AND res.value IS NOT NULL
                ORDER BY rep.test_date DESC, res.id DESC
            """, [user_id]).fetchall(),
        )
    except Exception:
        return []

    grouped: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for r in rows:
        name = str(r["biomarker_name"] or "").strip()
        key = name.lower()
        if not name:
            continue
        if apoe_hidden and mentions_apoe(name):
            continue
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(dict(r))

    for key in order:
        series = grouped[key]
        newest = series[0]
        day = _date_day(str(newest["test_date"]) if newest["test_date"] else None)
        if _is_stale(day, today=today):
            continue
        entry = {
            "marker": str(newest["biomarker_name"]).strip(),
            "value": newest["value"],
            "unit": newest["unit"],
            "reference_low": newest["reference_low"],
            "reference_high": newest["reference_high"],
            "flag": newest["flag"],
            "date": day,
        }
        if include_history and len(series) >= 2:
            newest_unit = str(newest.get("unit") or "").strip().lower()
            prior_pts = []
            for older in reversed(series[1:]):
                older_unit = str(older.get("unit") or "").strip().lower()
                if newest_unit and older_unit and older_unit != newest_unit:
                    continue
                try:
                    prior_pts.append((
                        _date_day(str(older["test_date"]) if older["test_date"] else None),
                        float(older["value"]),
                    ))
                except (TypeError, ValueError):
                    continue
            entry.update(_history_summary(newest["value"], prior_pts))
        out.append(entry)
    return out


def _index_labs_by_matcher(
    labs: list[dict[str, Any]],
) -> list[tuple[re.Pattern, list[tuple[str, str, dict[str, Any], Optional[str], str]]]]:
    """Pre-match labs against each biomarker matcher once per request so
    `attach_live_overlays` skips matchers with no available labs and avoids
    re-running `lab_pat.search` for every insight (HUD-546)."""
    if not labs:
        return []
    prepared = [
        (lab["marker"], lab["marker"].lower(), lab, _date_day(lab.get("date")), f"/blood?biomarker={quote(lab['marker'], safe='')}")
        for lab in labs
    ]
    indexed: list[tuple[re.Pattern, list[tuple[str, str, dict[str, Any], Optional[str], str]]]] = []
    for _key, insight_pat, lab_pat in _BIOMARKER_MATCHERS:
        hits = [row for row in prepared if lab_pat.search(row[0])]
        if hits:
            indexed.append((insight_pat, hits))
    return indexed


def _match_with_index(
    insight: dict[str, Any],
    indexed_matchers: list[tuple[re.Pattern, list[tuple[str, str, dict[str, Any], Optional[str], str]]]],
    *,
    max_items: int = 3,
) -> list[dict[str, Any]]:
    if not indexed_matchers:
        return []
    haystack = " ".join(
        str(insight.get(k) or "")
        for k in ("title", "verdict", "summary", "body", "technical_detail")
    )
    if not haystack.strip():
        return []

    gen_day = _date_day(insight.get("generated_at"))
    matched: list[dict[str, Any]] = []
    used_markers: set[str] = set()

    for insight_pat, lab_hits in indexed_matchers:
        if not insight_pat.search(haystack):
            continue
        for marker, marker_lc, lab, lab_day, path in lab_hits:
            if marker_lc in used_markers:
                continue
            used_markers.add(marker_lc)
            newer = bool(gen_day and lab_day and lab_day > gen_day)
            matched.append({
                "marker": marker,
                "value": lab["value"],
                "unit": lab.get("unit"),
                "flag": lab.get("flag"),
                "date": lab_day,
                "newer_than_insight": newer,
                "path": path,
            })
            break
        if len(matched) >= max_items:
            break

    return matched


def match_live_measurements(
    insight: dict[str, Any],
    latest_biomarkers: Iterable[dict[str, Any]],
    *,
    max_items: int = 3,
) -> list[dict[str, Any]]:
    """Return up to `max_items` current lab measurements relevant to `insight`."""
    labs = list(latest_biomarkers)
    if not labs:
        return []
    return _match_with_index(insight, _index_labs_by_matcher(labs), max_items=max_items)


def attach_live_overlays(
    insights: list[dict[str, Any]],
    latest_biomarkers: list[dict[str, Any]],
) -> None:
    """Mutate each insight dict in place to add `live_measurements` and upgrade
    generic `/blood` data_refs into specific biomarker deep-links when matched."""
    indexed = _index_labs_by_matcher(latest_biomarkers)
    for ins in insights:
        live = _match_with_index(ins, indexed)
        ins["live_measurements"] = live
        if not live:
            continue
        refs = list(ins.get("data_refs") or [])
        # Replace a coarse {"label": "Labs", "path": "/blood"} ref with the
        # exact biomarker deep-links while keeping non-blood refs untouched.
        non_generic_blood = [
            r for r in refs
            if not (isinstance(r, dict) and r.get("path") == "/blood" and r.get("label") in ("Labs", "Blood tests"))
        ]
        existing_paths = {r.get("path") for r in non_generic_blood if isinstance(r, dict)}
        deep_refs = [
            {"label": m["marker"], "path": m["path"]}
            for m in live
            if m["path"] not in existing_paths
        ]
        if deep_refs and (len(non_generic_blood) != len(refs)):
            ins["data_refs"] = deep_refs + non_generic_blood
