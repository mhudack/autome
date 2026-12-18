"""Search API endpoints."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from ..auth.config import auth_config
from ..auth.dependencies import User, require_auth
from ..database import get_db, get_db_context
from ..models.variant import Variant, VariantListResponse
from ..services.genome_sources import carries_alt_sql

# A search for DNA variants finds calls that carry the ALT; a `0/0` row or a
# no-call is a genotype on record, not a variant (spec §2.2).
_CARRIED_V = carries_alt_sql("v")

router = APIRouter()


# =============================================================================
# UNIVERSAL SEARCH MODELS & SOURCE REGISTRY
# =============================================================================

class UniversalSearchSource(BaseModel):
    key: str
    label: str


class UniversalSearchResult(BaseModel):
    source: str
    source_label: str
    id: int
    title: str
    subtitle: Optional[str] = None
    snippet: Optional[str] = None
    relevance: float
    url: str


class UniversalSearchResponse(BaseModel):
    query: str
    total_results: int
    results: List[UniversalSearchResult]
    available_sources: List[UniversalSearchSource] = []


# Ordered canonical catalog of every universal search source.
# Feature/preference-gated sources are filtered out per user at request time.
SOURCE_CATALOG: tuple[tuple[str, str], ...] = (
    ("narrative", "Narrative & Insights"),
    ("correlations", "Correlations"),
    ("dna_insights", "DNA Insights"),
    ("dna_pgx", "Medications (PGx)"),
    ("dna_scores", "Polygenic Scores"),
    ("dna_ancestry", "Ancestry & Genes"),
    ("dna_variants", "DNA Variants"),
    ("blood_tests", "Labs"),
    ("documents", "Medical Documents"),
    ("imaging", "Imaging"),
    ("supplements", "Supplements & Meds"),
    ("actions", "Health Actions"),
    ("medical_history", "Health History"),
    ("notes", "Health Notes"),
    ("wiki", "Wiki"),
    ("diary", "Diary"),
    ("mood", "Mood"),
    ("habits", "Habits"),
    ("workouts", "Workouts"),
    ("food", "Food & Nutrition"),
    ("oura", "Biometrics"),
    ("recommendations", "Recommendations"),
    ("gratitude", "Gratitude"),
    ("glp1", "GLP-1"),
    ("books", "Books"),
)

ALL_SOURCE_KEYS: tuple[str, ...] = tuple(k for k, _ in SOURCE_CATALOG)
_SOURCE_LABELS: dict[str, str] = dict(SOURCE_CATALOG)
_SOURCE_RANK: dict[str, int] = {k: i for i, (k, _) in enumerate(SOURCE_CATALOG)}

# Sources whose results can contain genomic/APOE findings and trigger the APOE
# hidden marker when a query explicitly names APOE.
_APOE_GENOME_SOURCES: frozenset[str] = frozenset({
    "dna_variants",
    "dna_insights",
    "dna_pgx",
    "dna_scores",
    "dna_ancestry",
    "narrative",
})


# =============================================================================
# BIOMETRICS METRIC CATALOG (Oura, Withings, Biological Age, Apple Health)
# =============================================================================

# Tuple shape: (key, title, subtitle, description, extra_keywords, url)
BIOMETRIC_METRICS: tuple[tuple[str, str, str, str, str, str], ...] = (
    # Oura Ring
    ("sleep_score", "Sleep Score", "Oura Ring", "Daily sleep quality score from Oura", "sleep quality", "/oura"),
    ("activity_score", "Activity Score", "Oura Ring", "Daily activity score from Oura", "movement exercise", "/oura"),
    ("readiness_score", "Readiness Score", "Oura Ring", "Daily readiness and recovery score from Oura", "recovery", "/oura"),
    ("steps", "Steps", "Oura & Apple Health", "Daily step count", "walking pedometer", "/oura"),
    ("active_calories", "Active Calories", "Oura & Apple Health", "Calories burned through daily activity", "energy burn kcal", "/oura"),
    ("heart_rate", "Heart Rate", "Oura & Apple Health", "Resting and daytime heart rate measurements", "bpm pulse rhr resting heart rate", "/oura"),
    ("hrv", "HRV", "Oura & Apple Health", "Heart rate variability (rMSSD / SDNN) measurements", "heart rate variability recovery", "/oura"),
    ("deep_sleep", "Deep Sleep", "Oura Ring", "Deep slow-wave sleep duration", "sleep stages", "/oura"),
    ("rem_sleep", "REM Sleep", "Oura Ring", "REM sleep duration", "sleep stages dreaming", "/oura"),
    ("total_sleep", "Total Sleep", "Oura Ring", "Total sleep duration and efficiency", "sleep duration", "/oura"),
    ("spo2", "Blood Oxygen (SpO2)", "Oura Ring", "Overnight blood oxygen saturation average", "oxygen saturation", "/oura"),
    ("vo2_max", "VO2 Max", "Oura & Apple Health", "Cardiorespiratory fitness estimate (VO2 max)", "cardio fitness aerobic", "/oura"),
    ("cardiovascular_age", "Cardiovascular Age", "Oura Ring", "Vascular age estimate compared to chronological age", "vascular age heart", "/oura"),
    ("daytime_stress", "Daytime Stress", "Oura Ring", "Daily physiological stress and recovery minutes", "stress restored", "/oura"),
    # Withings / Body Composition & Blood Pressure
    ("weight", "Weight", "Body Composition", "Body weight trends from Withings and Apple Health", "body mass scale kg lb", "/scales"),
    ("body_fat", "Body Fat Percentage", "Body Composition", "Body fat percentage and fat mass from Withings", "fat mass adiposity scale", "/scales"),
    ("muscle_mass", "Muscle Mass", "Body Composition", "Lean muscle mass trends from Withings", "lean mass skeletal muscle scale", "/scales"),
    ("bone_mass", "Bone Mass", "Body Composition", "Bone mass estimates from Withings", "bone density scale", "/scales"),
    ("bmi", "BMI", "Body Composition", "Body mass index calculated from height and weight", "body mass index", "/scales"),
    ("blood_pressure", "Blood Pressure", "Vitals", "Systolic and diastolic blood pressure readings", "bp hypertension systolic diastolic withings", "/scales"),
    # Biological Age / PhenoAge
    ("biological_age", "Biological Age (PhenoAge)", "Longevity", "Levine PhenoAge biological age computed from blood biomarkers", "phenoage aging pace longevity mortality", "/biological-age"),
    ("aging_pace", "Aging Pace", "Longevity", "Difference between PhenoAge biological age and chronological age", "biological age longevity", "/biological-age"),
    # Apple Health
    ("apple_health", "Apple Health Vitals", "Apple Health", "Synced HealthKit vitals including HRV, resting HR, VO2 max, steps, and sleep", "healthkit watch iphone", "/oura"),
)

# Keep legacy alias for any external caller/test referencing OURA_METRICS.
OURA_METRICS = [(k, title, desc) for k, title, _sub, desc, _kw, _url in BIOMETRIC_METRICS[:10]]


# =============================================================================
# SHARED SCORING & COMPATIBILITY HELPERS
# =============================================================================

# Global flag for pg_trgm availability (cached)
_pg_trgm_available: bool | None = None


def _check_pg_trgm(conn) -> bool:
    """Check if pg_trgm extension is available."""
    try:
        cursor = conn.execute("SELECT similarity('test', 'test')")
        cursor.fetchone()
        return True
    except Exception:
        return False


def _is_sqlite(conn) -> bool:
    mod = type(conn).__module__
    if "sqlite3" in mod:
        return True
    raw = getattr(conn, "_conn", None)
    return raw is not None and "sqlite3" in type(raw).__module__


def _like_op(conn) -> str:
    """Use LIKE on SQLite (ASCII case-insensitive) and ILIKE on Postgres/fakes."""
    return "LIKE" if _is_sqlite(conn) else "ILIKE"


def _stable_int_id(key: str) -> int:
    """Deterministic positive 31-bit integer ID for string-keyed records."""
    val = int.from_bytes(hashlib.blake2b(key.encode("utf-8"), digest_size=4).digest(), "big") & 0x7FFFFFFF
    return val or 1


def _iso_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    if hasattr(val, "isoformat"):
        s = val.isoformat()
        return s[:10] if len(s) >= 10 else s
    s = str(val).strip()
    return s[:10] if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-" else (s or None)


def _snippet(text: Optional[str], query: str, max_len: int = 160) -> Optional[str]:
    """Return a clean snippet centered around the first match of `query`."""
    if not text:
        return None
    cleaned = " ".join(str(text).split())
    if not cleaned:
        return None
    if len(cleaned) <= max_len:
        return cleaned
    ql = query.strip().lower()
    idx = cleaned.lower().find(ql) if ql else -1
    if idx < 0 or idx < max_len // 2:
        return cleaned[:max_len].rstrip() + "..."
    start = max(0, idx - max_len // 3)
    end = min(len(cleaned), start + max_len)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(cleaned) else ""
    return f"{prefix}{cleaned[start:end].strip()}{suffix}"


def _title_score(query: str, title: str) -> Optional[float]:
    """How well a page's name answers the query. Every tier sits above any
    body match, so "Alice" finds the Alice Example page before the
    daily notes that mention her."""
    q, t = query.strip().lower(), (title or "").strip().lower()
    if not q or q not in t:
        return None
    if t == q:
        return 1.0
    if t.startswith(q):
        return 0.95
    if any(w.startswith(q) for w in re.split(r"[^\w]+", t)):
        return 0.9
    return 0.8


def _secondary_score(query: str, *texts: Optional[str]) -> Optional[float]:
    """Score matches in secondary structured fields (brand, gene, drug, author,
    category, verdict, exercise name, relation)."""
    q = query.strip().lower()
    if not q:
        return None
    best: Optional[float] = None
    for raw in texts:
        t = (raw or "").strip().lower()
        if not t or q not in t:
            continue
        if t == q:
            sc = 0.75
        elif t.startswith(q) or any(w.startswith(q) for w in re.split(r"[^\w]+", t)):
            sc = 0.70
        else:
            sc = 0.65
        if best is None or sc > best:
            best = sc
    return best


def _score_item(
    query: str,
    primary: Optional[str],
    secondary: tuple[Optional[str], ...] = (),
    body: tuple[Optional[str], ...] = (),
    *,
    body_score: float = 0.50,
) -> float:
    """Unified calibrated relevance across every search domain."""
    ts = _title_score(query, primary or "")
    if ts is not None:
        return ts
    ss = _secondary_score(query, *secondary)
    if ss is not None:
        return ss
    ql = query.strip().lower()
    if ql and any(ql in (b or "").lower() for b in body):
        return body_score
    return 0.45


# Body-only matches: a written page over a daily note, both below any title.
_WIKI_BODY = 0.5
_WIKI_DAILY_BODY = 0.45


# =============================================================================
# INDIVIDUAL SOURCE SEARCH FUNCTIONS
# =============================================================================

def _search_dna_variants(conn, user_id: str, query: str, limit: int, *, apoe_hidden: bool = False) -> List[UniversalSearchResult]:
    """Search the user's variants by gene, rsID, SNPedia summary and ClinVar
    significance.

    Starts from the annotations, never from `variants`: a genome is ~5M rows
    with no text index, and the old single query (variants LEFT JOIN both
    annotation tables, ILIKE on all of it) took 34s for "cold" in CMD+K.
    SNPedia is small and trigram-indexed; ClinVar comes from
    `user_clinvar_variants`, the user's allele-exact hits already joined. An
    rsID is looked up exactly on the variants index rather than by substring.
    """
    global _pg_trgm_available
    if _pg_trgm_available is None:
        _pg_trgm_available = _check_pg_trgm(conn)

    from ..services import disclosure as DISC

    pattern = f"%{query}%"
    query_lower = query.lower()
    op = _like_op(conn)
    v_gate = f" AND {DISC.variant_sites_sql('v')}" if apoe_hidden else ""
    cv_gate = f" AND {DISC.exclude_sites_sql()}" if apoe_hidden else ""

    def rel(*cols: str) -> str:
        if _pg_trgm_available:
            return "GREATEST(" + ", ".join(f"COALESCE(similarity({c}, %s), 0)" for c in cols) + ")"
        return "CASE WHEN " + " OR ".join(f"LOWER({c}) = %s" for c in cols) + " THEN 1.0 ELSE 0.6 END"

    rel_arg = query if _pg_trgm_available else query_lower

    # Filter in a subquery and score in a LATERAL after it: placeholders bind
    # in textual order, so the owner and pattern %s come first and the
    # scoring ones `rel` adds come after, matching the parameter tuples.
    if _is_sqlite(conn):
        rows = conn.execute(f"""
            SELECT v.id, s.gene, v.rsid, s.summary, NULL AS clinical_significance,
                   CASE WHEN LOWER(COALESCE(s.gene, '')) = ? OR LOWER(COALESCE(v.rsid, '')) = ?
                        THEN 1.0 ELSE 0.6 END AS relevance
            FROM snpedia_annotations s
            JOIN variants v ON v.rsid = s.rsid AND v.user_id = ? AND {_CARRIED_V}{v_gate}
            WHERE s.gene LIKE ? OR s.rsid LIKE ? OR s.summary LIKE ?
            ORDER BY relevance DESC
            LIMIT ?
        """, (query_lower, query_lower, user_id, pattern, pattern, pattern, limit)).fetchall()
    else:
        rows = conn.execute(f"""
            SELECT hit.*, r.relevance FROM (
                SELECT v.id, s.gene, v.rsid, s.summary, NULL AS clinical_significance
                FROM snpedia_annotations s
                JOIN variants v ON v.rsid = s.rsid AND v.user_id = %s AND {_CARRIED_V}{v_gate}
                WHERE s.gene {op} %s OR s.rsid {op} %s OR s.summary {op} %s
            ) hit
            CROSS JOIN LATERAL (SELECT {rel('hit.gene', 'hit.rsid')} AS relevance) r
            ORDER BY r.relevance DESC
            LIMIT %s
        """, (user_id, pattern, pattern, pattern, rel_arg, rel_arg, limit)).fetchall()

    from ..services.genome_views import own_clinvar
    if _is_sqlite(conn):
        rows += conn.execute(f"""
            SELECT variant_id AS id, gene_symbol AS gene, rsid, NULL AS summary,
                   clinical_significance,
                   CASE WHEN LOWER(COALESCE(gene_symbol, '')) = ? THEN 1.0 ELSE 0.6 END AS relevance
            FROM {own_clinvar()}
            WHERE user_id = ?{cv_gate} AND (gene_symbol LIKE ? OR clinical_significance LIKE ?)
            ORDER BY relevance DESC
            LIMIT ?
        """, (query_lower, user_id, pattern, pattern, limit)).fetchall()
    else:
        rows += conn.execute(f"""
            SELECT hit.*, r.relevance FROM (
                SELECT variant_id AS id, gene_symbol AS gene, rsid, NULL AS summary,
                       clinical_significance
                FROM {own_clinvar()}
                WHERE user_id = %s{cv_gate} AND (gene_symbol {op} %s OR clinical_significance {op} %s)
            ) hit
            CROSS JOIN LATERAL (SELECT {rel('hit.gene', 'hit.clinical_significance')} AS relevance) r
            ORDER BY r.relevance DESC
            LIMIT %s
        """, (user_id, pattern, pattern, rel_arg, rel_arg, limit)).fetchall()

    if re.fullmatch(r"rs\d+", query_lower):
        if _is_sqlite(conn):
            rows += conn.execute(f"""
                SELECT v.id, NULL AS gene, v.rsid, NULL AS summary,
                       NULL AS clinical_significance, 1.0 AS relevance
                FROM variants v
                WHERE v.user_id = ? AND v.rsid = ? AND {_CARRIED_V}{v_gate}
                LIMIT ?
            """, (user_id, query_lower, limit)).fetchall()
        else:
            rows += conn.execute(f"""
                SELECT v.id, NULL AS gene, v.rsid, NULL AS summary,
                       NULL AS clinical_significance, 1.0 AS relevance
                FROM variants v
                WHERE v.user_id = %s AND v.rsid = %s AND {_CARRIED_V}{v_gate}
                LIMIT %s
            """, (user_id, query_lower, limit)).fetchall()

    # One result per variant: the best relevance, with whatever each source
    # knew about it (SNPedia's summary, ClinVar's gene and significance).
    merged: dict[int, dict] = {}
    for row in rows:
        m = merged.setdefault(row['id'], {'rsid': row['rsid'], 'gene': None, 'summary': None,
                                          'clinical_significance': None, 'relevance': 0.0})
        for key in ('gene', 'summary', 'clinical_significance'):
            m[key] = m[key] or row[key]
        m['relevance'] = max(m['relevance'], float(row['relevance'] or 0.5))

    results = []
    for vid, m in sorted(merged.items(), key=lambda kv: kv[1]['relevance'], reverse=True)[:limit]:
        gene = m['gene'] or ''
        rsid = m['rsid'] or ''
        snippet = m['summary'][:100] if m['summary'] else m['clinical_significance']
        if snippet and len(snippet) > 100:
            snippet = snippet[:100] + "..."

        results.append(UniversalSearchResult(
            source="dna_variants",
            source_label="DNA Variants",
            id=vid,
            title=gene or rsid,
            subtitle=rsid if gene else None,
            snippet=snippet,
            relevance=m['relevance'],
            url=f"/variant/{rsid}" if rsid else "/dna"
        ))

    return results


def _search_insights(conn, user_id: str, query: str, limit: int, *, apoe_hidden: bool = False) -> List[UniversalSearchResult]:
    """DNA insights — the synthesized findings, not the raw variants. A search
    for "cholesterol" should surface "LDL cholesterol — genetically elevated"
    with its verdict, not only the rsIDs it was derived from."""
    from ..services import disclosure as DISC
    from ..services.dna_insights import DOMAINS
    domain_labels = dict(DOMAINS)

    like = f"%{query}%"
    op = _like_op(conn)
    fetch_limit = limit * 3
    rows = conn.execute(f"""
        SELECT id, domain, title, verdict, confidence, body, action, sources,
               apoe_disclosure_at_generation
        FROM dna_insights
        WHERE user_id = ?
          AND (title {op} ? OR verdict {op} ? OR body {op} ? OR action {op} ?)
        ORDER BY rank ASC
        LIMIT ?
    """, [user_id, like, like, like, like, fetch_limit]).fetchall()

    results = []
    for r in rows:
        d = dict(r)
        if apoe_hidden and DISC.insight_is_apoe(d):
            continue
        relevance = _score_item(
            query,
            d.get("title"),
            secondary=(d.get("verdict"), domain_labels.get(d.get("domain"), d.get("domain"))),
            body=(d.get("body"), d.get("action")),
        )
        title = d["title"]
        if d.get("verdict"):
            title += f" — {d['verdict']}"
        url = (
            f"/dna?tab=medications&highlight={d['id']}"
            if d.get("domain") == "medications"
            else f"/insights?tab=dna&domain={d['domain']}&highlight={d['id']}"
        )
        results.append(UniversalSearchResult(
            source="dna_insights",
            source_label="DNA Insights",
            id=d["id"],
            title=title,
            subtitle=f"{domain_labels.get(d['domain'], d['domain'])} · {d['confidence']}",
            snippet=_snippet(d.get("body") or d.get("action"), query, 180),
            relevance=relevance,
            url=url,
        ))
    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_narrative(conn, user_id: str, query: str, limit: int, *, apoe_hidden: bool = True) -> List[UniversalSearchResult]:
    """Search whole-record life_narrative, life_insights, and genome_labs_briefs.
    Strictly respects APOE disclosure across all three tables."""
    from ..services import disclosure as DISC
    from ..services.life_insights import DOMAINS as LIFE_DOMAINS
    domain_labels = dict(LIFE_DOMAINS)

    pattern = f"%{query}%"
    op = _like_op(conn)
    results: List[UniversalSearchResult] = []

    # 1. Life insights (domain-organized whole-record synthesis)
    try:
        rows = conn.execute(f"""
            SELECT id, domain, title, verdict, confidence, body, action, evidence,
                   apoe_disclosure_at_generation
            FROM life_insights
            WHERE user_id = ?
              AND (title {op} ? OR verdict {op} ? OR body {op} ? OR action {op} ?)
            ORDER BY rank ASC, title ASC
            LIMIT ?
        """, (user_id, pattern, pattern, pattern, pattern, limit * 3)).fetchall()
        for r in rows:
            d = dict(r)
            if apoe_hidden and (
                DISC.insight_is_apoe(d)
                or DISC.mentions_apoe(
                    d.get("title"), d.get("verdict"), d.get("body"), d.get("action"), d.get("evidence"),
                    generated_hidden=DISC.generated_hidden(d.get(DISC.PROVENANCE)),
                )
            ):
                continue
            relevance = _score_item(
                query,
                d.get("title"),
                secondary=(d.get("verdict"), domain_labels.get(d.get("domain"), d.get("domain"))),
                body=(d.get("body"), d.get("action")),
                body_score=0.55,
            )
            title = d["title"]
            if d.get("verdict"):
                title += f" — {d['verdict']}"
            results.append(UniversalSearchResult(
                source="narrative",
                source_label="Narrative & Insights",
                id=d["id"],
                title=title,
                subtitle=f"{domain_labels.get(d['domain'], d['domain'])} · {d['confidence']}",
                snippet=_snippet(d.get("body") or d.get("action"), query, 180),
                relevance=relevance,
                url="/insights",
            ))
    except Exception:
        _safe_rollback(conn)

    # 2. Life narrative (single current narrative per user)
    try:
        row = conn.execute(f"""
            SELECT content, generated_at
            FROM life_narrative
            WHERE user_id = ? AND content {op} ?
            LIMIT 1
        """, (user_id, pattern)).fetchone()
        if row:
            content = row["content"] or ""
            if not (apoe_hidden and DISC.mentions_apoe(content)):
                gen = _iso_str(row["generated_at"])
                results.append(UniversalSearchResult(
                    source="narrative",
                    source_label="Narrative & Insights",
                    id=_stable_int_id(f"life_narrative:{user_id}"),
                    title="Your Health Narrative",
                    subtitle=f"Updated {gen}" if gen else "Health Narrative",
                    snippet=_snippet(content, query, 180),
                    relevance=_score_item(query, "Your Health Narrative", body=(content,), body_score=0.58),
                    url="/insights",
                ))
    except Exception:
        _safe_rollback(conn)

    # 3. Genome & Labs Brief (keyed by user_id + apoe_included)
    try:
        include_apoe = not apoe_hidden
        row = conn.execute(f"""
            SELECT id, title, summary_md, generated_at
            FROM genome_labs_briefs
            WHERE user_id = ? AND apoe_included = ? AND status = 'ready'
              AND (title {op} ? OR summary_md {op} ?)
            LIMIT 1
        """, (user_id, include_apoe, pattern, pattern)).fetchone()
        if row:
            title = row["title"] or "Your Genome & Labs Brief"
            summary = row["summary_md"] or ""
            if not (apoe_hidden and DISC.mentions_apoe(title, summary)):
                gen = _iso_str(row["generated_at"])
                results.append(UniversalSearchResult(
                    source="narrative",
                    source_label="Narrative & Insights",
                    id=row["id"],
                    title=title,
                    subtitle=f"Genome & Labs Brief · {gen}" if gen else "Genome & Labs Brief",
                    snippet=_snippet(summary, query, 180),
                    relevance=_score_item(query, title, secondary=("Genome & Labs Brief",), body=(summary,), body_score=0.58),
                    url="/insights#genome-labs",
                ))
    except Exception:
        _safe_rollback(conn)

    # 4. Fitness Brief (workouts, body comp & nutrition)
    try:
        row = conn.execute(f"""
            SELECT id, title, summary_md, generated_at
            FROM fitness_briefs
            WHERE user_id = ? AND status = 'ready'
              AND (title {op} ? OR summary_md {op} ?)
            LIMIT 1
        """, (user_id, pattern, pattern)).fetchone()
        if row:
            title = row["title"] or "Your Fitness Brief"
            summary = row["summary_md"] or ""
            gen = _iso_str(row["generated_at"])
            results.append(UniversalSearchResult(
                source="narrative",
                source_label="Narrative & Insights",
                id=_stable_int_id(f"fitness_brief:{row['id']}"),
                title=title,
                subtitle=f"Fitness Brief · {gen}" if gen else "Fitness Brief",
                snippet=_snippet(summary, query, 180),
                relevance=_score_item(query, title, secondary=("Fitness Brief",), body=(summary,), body_score=0.58),
                url="/insights#training",
            ))
    except Exception:
        _safe_rollback(conn)

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_correlations(
    conn,
    user_id: str,
    query: str,
    limit: int,
    *,
    apoe_hidden: bool = True,
    habits_off: Optional[bool] = None,
    glp1_on: Optional[bool] = None,
) -> List[UniversalSearchResult]:
    """Search cached cross-record correlations without ever blocking on a cold
    recomputation."""
    from ..services import disclosure as DISC
    from ..services.correlations import get_cached_correlations, warm_correlations_async

    payload = get_cached_correlations(
        conn,
        user_id,
        apoe_hidden_override=apoe_hidden,
        habits_off_override=habits_off,
        glp1_on_override=glp1_on,
    )
    if not payload:
        # Cold cache: kick off a single-flight read-only background warm-up on
        # Postgres without blocking this keystroke.
        warm_correlations_async(conn, user_id)
        return []

    ql = query.strip().lower()
    cat_labels = {
        "fast_moving": "Fast-moving",
        "labs_longitudinal": "Labs & Interventions",
        "genetics_clinical": "Genetics × Record",
    }
    results: List[UniversalSearchResult] = []
    for f in payload.get("findings") or []:
        headline = str(f.get("headline") or "")
        summary = str(f.get("summary") or "")
        exposure = str(f.get("exposure") or "")
        outcome = str(f.get("outcome") or "")
        effect_label = str(f.get("effect_label") or "")
        category = str(f.get("category") or "")
        confidence = str(f.get("confidence") or "")

        if apoe_hidden and DISC.mentions_apoe(headline, summary, exposure, outcome, effect_label):
            continue

        haystack = " ".join((headline, summary, exposure, outcome, effect_label, cat_labels.get(category, ""))).lower()
        if ql not in haystack:
            continue

        relevance = _score_item(
            query,
            headline,
            secondary=(exposure, outcome, effect_label, cat_labels.get(category, "")),
            body=(summary,),
            body_score=0.55,
        )
        sub_parts = [p for p in (cat_labels.get(category), effect_label, confidence) if p]
        url = f"/insights?tab=correlations&category={category}" if category in cat_labels else "/insights?tab=correlations"
        results.append(UniversalSearchResult(
            source="correlations",
            source_label="Correlations",
            id=_stable_int_id(f"corr:{f.get('id') or f.get('key') or headline}"),
            title=headline or f"{exposure} → {outcome}",
            subtitle=" · ".join(sub_parts) if sub_parts else None,
            snippet=_snippet(summary, query, 180),
            relevance=relevance,
            url=url,
        ))

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_dna_pgx(conn, user_id: str, query: str, limit: int, *, apoe_hidden: bool = True) -> List[UniversalSearchResult]:
    """Search user pharmacogenomics: PharmCAT recommendations & diplotypes plus
    user-matched PharmGKB annotations (fast index probe via variants)."""
    from ..services import disclosure as DISC

    pattern = f"%{query}%"
    op = _like_op(conn)
    results: List[UniversalSearchResult] = []
    seen_keys: set[str] = set()

    # 1. PharmCAT drug recommendations (per-user table, small)
    try:
        rows = conn.execute(f"""
            SELECT id, drug, source, genes, classification, recommendation, implications
            FROM pharmcat_recommendations
            WHERE user_id = ?
              AND (drug {op} ? OR genes {op} ?
                   OR recommendation {op} ?
                   OR implications {op} ?)
            ORDER BY CASE WHEN classification = 'Strong' THEN 0
                          WHEN classification = 'Moderate' THEN 1 ELSE 2 END, drug
            LIMIT ?
        """, (user_id, pattern, pattern, pattern, pattern, limit * 2)).fetchall()
        for r in rows:
            d = dict(r)
            if apoe_hidden and (DISC.row_is_apoe(d) or DISC.mentions_apoe(
                d.get("drug"), d.get("genes"), d.get("recommendation"), d.get("implications")
            )):
                continue
            drug = d["drug"]
            seen_keys.add(f"drug:{drug.lower()}")
            sub_parts = [p for p in (d.get("genes"), d.get("classification") or d.get("source")) if p]
            results.append(UniversalSearchResult(
                source="dna_pgx",
                source_label="Medications (PGx)",
                id=d["id"],
                title=drug,
                subtitle=" · ".join(sub_parts) if sub_parts else "Pharmacogenomics",
                snippet=_snippet(d.get("recommendation") or d.get("implications"), query, 170),
                relevance=_score_item(
                    query,
                    drug,
                    secondary=(d.get("genes"), d.get("classification")),
                    body=(d.get("recommendation"), d.get("implications")),
                ),
                url=f"/dna?tab=medications&med={quote(drug, safe='')}",
            ))
    except Exception:
        _safe_rollback(conn)

    # 2. PharmCAT diplotypes (per-user table, ~15-25 rows)
    try:
        rows = conn.execute(f"""
            SELECT id, gene, diplotype, phenotype, activity_score
            FROM pharmcat_diplotypes
            WHERE user_id = ?
              AND (gene {op} ? OR diplotype {op} ? OR phenotype {op} ?)
            ORDER BY gene
            LIMIT ?
        """, (user_id, pattern, pattern, pattern, limit * 2)).fetchall()
        for r in rows:
            d = dict(r)
            if apoe_hidden and (DISC.row_is_apoe(d) or DISC.mentions_apoe(
                d.get("gene"), d.get("diplotype"), d.get("phenotype")
            )):
                continue
            gene = d["gene"]
            title = f"{gene} {d['diplotype']}".strip() if d.get("diplotype") else gene
            snippet = f"Activity score: {d['activity_score']}" if d.get("activity_score") else d.get("phenotype")
            results.append(UniversalSearchResult(
                source="dna_pgx",
                source_label="Medications (PGx)",
                id=_stable_int_id(f"pgx_dip:{d['id']}"),
                title=title,
                subtitle=d.get("phenotype") or "CPIC Pharmacogene",
                snippet=_snippet(snippet, query, 160),
                relevance=_score_item(query, gene, secondary=(title, d.get("phenotype"), d.get("diplotype"))),
                url="/dna?tab=medications",
            ))
    except Exception:
        _safe_rollback(conn)

    # 3. User-matched PharmGKB annotations (start from small reference table, join variants by rsid index)
    if len(results) < limit:
        try:
            v_gate = f" AND {DISC.variant_sites_sql('v')}" if apoe_hidden else ""
            rows = conn.execute(f"""
                SELECT p.rsid, p.gene, p.drug, p.phenotype_category, p.phenotype,
                       p.evidence_level, p.summary
                FROM pharmgkb_annotations p
                JOIN variants v ON v.rsid = p.rsid AND v.user_id = ? AND {_CARRIED_V}{v_gate}
                WHERE p.drug {op} ? OR p.gene {op} ?
                   OR p.phenotype {op} ? OR p.summary {op} ?
                ORDER BY CASE p.evidence_level
                            WHEN '1A' THEN 0 WHEN '1B' THEN 1
                            WHEN '2A' THEN 2 WHEN '2B' THEN 3
                            WHEN '3'  THEN 4 ELSE 9 END
                LIMIT ?
            """, (user_id, pattern, pattern, pattern, pattern, limit * 2)).fetchall()
            for r in rows:
                d = dict(r)
                if apoe_hidden and (
                    DISC.is_apoe_site(rsid=d.get("rsid"))
                    or DISC.row_is_apoe(d)
                    or DISC.mentions_apoe(d.get("drug"), d.get("gene"), d.get("phenotype"), d.get("summary"))
                ):
                    continue
                drug = d.get("drug") or ""
                key = f"pgkb:{drug.lower()}:{d.get('rsid')}"
                if key in seen_keys or (drug and f"drug:{drug.lower()}" in seen_keys):
                    continue
                seen_keys.add(key)
                sub_parts = [p for p in (d.get("gene"), d.get("rsid"), f"Level {d['evidence_level']}" if d.get("evidence_level") else None) if p]
                results.append(UniversalSearchResult(
                    source="dna_pgx",
                    source_label="Medications (PGx)",
                    id=_stable_int_id(key),
                    title=drug or d.get("gene") or d.get("rsid") or "PharmGKB",
                    subtitle=" · ".join(sub_parts) if sub_parts else None,
                    snippet=_snippet(d.get("summary") or d.get("phenotype"), query, 160),
                    relevance=_score_item(
                        query,
                        drug or d.get("gene"),
                        secondary=(d.get("gene"), d.get("rsid"), d.get("phenotype_category")),
                        body=(d.get("summary"), d.get("phenotype")),
                    ),
                    url=f"/variant/{d['rsid']}" if d.get("rsid") else "/dna?tab=medications",
                ))
        except Exception:
            _safe_rollback(conn)

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_dna_scores(conn, user_id: str, query: str, limit: int, *, apoe_hidden: bool = True) -> List[UniversalSearchResult]:
    """Search the user's polygenic risk scores (`prs_scores`), strictly gated
    through `disclosure.gate_scores`."""
    from ..services import disclosure as DISC

    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT pgs_id, trait, category, panel, source, percentile, z, calibrated,
               evidence_tier, apoe_excluded, reference_population
        FROM prs_scores
        WHERE user_id = ?
          AND superseded_by IS NULL
          AND retired_at IS NULL
          AND (trait {op} ? OR category {op} ?
               OR panel {op} ? OR pgs_id {op} ?)
        ORDER BY pgs_id
        LIMIT ?
    """, (user_id, pattern, pattern, pattern, pattern, limit * 4)).fetchall()

    gated = DISC.gate_scores([dict(r) for r in rows], hidden=apoe_hidden)
    results: List[UniversalSearchResult] = []
    for r in gated:
        trait = str(r.get("trait") or r.get("pgs_id") or "")
        pgs_id = str(r.get("pgs_id") or "")
        category = str(r.get("category") or r.get("panel") or "")
        if apoe_hidden and (DISC.score_hidden(r) or DISC.mentions_apoe(trait, category)):
            continue
        withheld = bool(r.get("withheld"))
        if withheld:
            subtitle = category or None
            snippet = str(r.get("reason") or DISC.WITHHELD_REASON)
        else:
            pct = r.get("percentile")
            pct_str = f"{round(float(pct))}th percentile" if pct is not None else None
            sub_parts = [p for p in (pct_str, category, pgs_id if not apoe_hidden else None) if p]
            subtitle = " · ".join(sub_parts) if sub_parts else None
            snippet = str(r.get("label") or r.get("evidence_tier") or f"Polygenic score ({pgs_id})")
        results.append(UniversalSearchResult(
            source="dna_scores",
            source_label="Polygenic Scores",
            id=_stable_int_id(f"prs:{pgs_id}"),
            title=trait,
            subtitle=subtitle,
            snippet=snippet,
            relevance=_score_item(query, trait, secondary=(pgs_id, category)),
            url="/dna?tab=scores",
        ))

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_dna_ancestry(conn, user_id: str, query: str, limit: int, *, apoe_hidden: bool = True) -> List[UniversalSearchResult]:
    """Search user haplogroups (`user_haplogroups`) and user-carried ClinGen
    gene-disease validity records."""
    from ..services import disclosure as DISC

    pattern = f"%{query}%"
    op = _like_op(conn)
    ql = query.strip().lower()
    results: List[UniversalSearchResult] = []

    # 1. Haplogroups (at most 2 rows per user: maternal + paternal)
    try:
        ancestry_kw = any(k in ql for k in ("ancestry", "haplogroup", "lineage", "mtdna", "maternal", "paternal", "chry", "y-dna"))
        if ancestry_kw:
            rows = conn.execute("""
                SELECT id, lineage, haplogroup, quality, method, long_form
                FROM user_haplogroups
                WHERE user_id = ?
                ORDER BY lineage
                LIMIT ?
            """, (user_id, limit)).fetchall()
        else:
            rows = conn.execute(f"""
                SELECT id, lineage, haplogroup, quality, method, long_form
                FROM user_haplogroups
                WHERE user_id = ?
                  AND (haplogroup {op} ? OR lineage {op} ? OR long_form {op} ?)
                ORDER BY lineage
                LIMIT ?
            """, (user_id, pattern, pattern, pattern, limit)).fetchall()
        for r in rows:
            d = dict(r)
            lineage = (d.get("lineage") or "").capitalize()
            hap = d.get("haplogroup") or ""
            title = f"{lineage} haplogroup: {hap}" if lineage else hap
            sub_parts = [p for p in (d.get("method"), d.get("quality")) if p]
            results.append(UniversalSearchResult(
                source="dna_ancestry",
                source_label="Ancestry & Genes",
                id=_stable_int_id(f"hap:{d['id']}"),
                title=title,
                subtitle=" · ".join(sub_parts) if sub_parts else "Ancestry lineage",
                snippet=_snippet(d.get("long_form"), query, 160),
                relevance=_score_item(query, hap, secondary=(title, lineage, "ancestry", "haplogroup"), body=(d.get("long_form"),)),
                url="/dna?tab=ancestry",
            ))
    except Exception:
        _safe_rollback(conn)

    # 2. User-carried ClinGen gene-disease validity (small reference table probed via user_gene_variants index)
    if len(results) < limit:
        try:
            rows = conn.execute(f"""
                SELECT c.id, c.gene_symbol, c.disease, c.classification, c.moi, c.gcep
                FROM clingen_gene_validity c
                WHERE (c.gene_symbol {op} ? OR c.disease {op} ?)
                  AND EXISTS (
                      SELECT 1 FROM user_gene_variants ugv
                      WHERE ugv.user_id = ? AND LOWER(ugv.symbol) = LOWER(c.gene_symbol)
                  )
                ORDER BY CASE c.classification
                            WHEN 'Definitive' THEN 0 WHEN 'Strong' THEN 1
                            WHEN 'Moderate' THEN 2 ELSE 3 END, c.gene_symbol
                LIMIT ?
            """, (pattern, pattern, user_id, limit * 2)).fetchall()
            seen_genes: set[tuple[str, str]] = set()
            for r in rows:
                d = dict(r)
                gene = str(d.get("gene_symbol") or "")
                disease = str(d.get("disease") or "")
                if apoe_hidden and (
                    DISC.is_aggregate_gene(gene)
                    or DISC.row_is_apoe(d)
                    or DISC.mentions_apoe(gene, disease)
                ):
                    continue
                dedupe_key = (gene.upper(), disease.lower())
                if dedupe_key in seen_genes:
                    continue
                seen_genes.add(dedupe_key)
                sub_parts = [p for p in (d.get("classification"), d.get("moi"), "ClinGen") if p]
                results.append(UniversalSearchResult(
                    source="dna_ancestry",
                    source_label="Ancestry & Genes",
                    id=_stable_int_id(f"clingen:{d['id']}"),
                    title=f"{gene} — {disease}" if disease else gene,
                    subtitle=" · ".join(sub_parts) if sub_parts else "ClinGen",
                    snippet=d.get("gcep"),
                    relevance=_score_item(query, gene, secondary=(disease, d.get("classification"))),
                    url=f"/dna/gene/{quote(gene, safe='')}" if gene else "/clingen",
                ))
        except Exception:
            _safe_rollback(conn)

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_blood_tests(conn, user_id: str, query: str, limit: int, *, apoe_hidden: bool = False) -> List[UniversalSearchResult]:
    """Search blood test results across biomarker name, category, lab name, and
    report filename. Deduplicates by biomarker name (keeping the latest draw
    plus total draw count) so one biomarker never floods results with 15 dates."""
    from ..services import disclosure as DISC

    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT r.id, r.biomarker_name, r.biomarker_category, r.value, r.value_text,
               r.unit, r.flag, rep.test_date, rep.lab_name, rep.filename
        FROM blood_test_results r
        JOIN blood_test_reports rep ON rep.id = r.report_id
        WHERE rep.user_id = ?
          AND (r.biomarker_name {op} ?
               OR r.biomarker_category {op} ?
               OR rep.lab_name {op} ?
               OR rep.filename {op} ?)
        ORDER BY rep.test_date DESC, r.id DESC
        LIMIT ?
    """, (user_id, pattern, pattern, pattern, pattern, limit * 10)).fetchall()

    by_biomarker: dict[str, dict[str, Any]] = {}
    for row in rows:
        d = dict(row)
        name = str(d.get("biomarker_name") or "").strip()
        if not name:
            continue
        if apoe_hidden and DISC.mentions_apoe(name, d.get("value_text"), d.get("lab_name"), d.get("filename")):
            continue
        key = name.lower()
        existing = by_biomarker.get(key)
        if existing is None:
            by_biomarker[key] = {**d, "_count": 1}
        else:
            existing["_count"] += 1

    results: List[UniversalSearchResult] = []
    for d in by_biomarker.values():
        name = str(d["biomarker_name"])
        val_display = d.get("value_text") if d.get("value_text") else (str(d["value"]) if d.get("value") is not None else "")
        unit = d.get("unit") or ""
        value_str = f"{val_display} {unit}".strip() if val_display else ""
        flag = f" ({d['flag']})" if d.get("flag") else ""
        date_str = _iso_str(d.get("test_date")) or ""
        count = d["_count"]

        sub_parts = [p for p in (date_str, d.get("lab_name"), f"{count} results" if count > 1 else None) if p]
        snippet = f"{value_str}{flag}" if value_str else (d.get("biomarker_category") or date_str)
        if snippet and date_str and value_str:
            snippet = f"{value_str}{flag} · {date_str}"

        relevance = _score_item(
            query,
            name,
            secondary=(d.get("biomarker_category"), d.get("lab_name"), d.get("filename")),
        )
        results.append(UniversalSearchResult(
            source="blood_tests",
            source_label="Labs",
            id=d["id"],
            title=name,
            subtitle=" · ".join(sub_parts) if sub_parts else None,
            snippet=snippet or None,
            relevance=relevance,
            url=f"/blood?biomarker={quote(name, safe='')}",
        ))

    results.sort(key=lambda r: (-r.relevance, r.title.lower()))
    return results[:limit]


def _search_documents(conn, user_id: str, query: str, limit: int, *, apoe_hidden: bool = True) -> List[UniversalSearchResult]:
    """Search medical documents (letters, reports, referrals, notes)."""
    from ..services import disclosure as DISC

    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT id, doc_date, title, category, source, body
        FROM medical_documents
        WHERE user_id = ?
          AND (title {op} ? OR category {op} ?
               OR source {op} ? OR body {op} ?)
        ORDER BY COALESCE(CAST(doc_date AS TEXT), '') DESC, id DESC
        LIMIT ?
    """, (user_id, pattern, pattern, pattern, pattern, limit * 2)).fetchall()

    results: List[UniversalSearchResult] = []
    for r in rows:
        d = dict(r)
        if apoe_hidden and DISC.mentions_apoe(d.get("title"), d.get("body")):
            continue
        sub_parts = [p for p in (_iso_str(d.get("doc_date")), d.get("category"), d.get("source")) if p]
        results.append(UniversalSearchResult(
            source="documents",
            source_label="Medical Documents",
            id=d["id"],
            title=d["title"],
            subtitle=" · ".join(sub_parts) if sub_parts else None,
            snippet=_snippet(d.get("body"), query, 170),
            relevance=_score_item(query, d.get("title"), secondary=(d.get("category"), d.get("source")), body=(d.get("body"),)),
            url="/health-history",
        ))

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_habits(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search active habits (caller enforces HUD-435 habits_off gate)."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT id, name, description, icon
        FROM habits
        WHERE user_id = ? AND archived_at IS NULL
          AND (name {op} ? OR description {op} ?)
        ORDER BY id DESC
        LIMIT ?
    """, (user_id, pattern, pattern, limit * 2)).fetchall()

    results: List[UniversalSearchResult] = []
    for row in rows:
        name = row["name"] or ""
        icon = row["icon"] or ""
        title = f"{icon} {name}".strip() if icon else name
        results.append(UniversalSearchResult(
            source="habits",
            source_label="Habits",
            id=row["id"],
            title=title,
            subtitle=None,
            snippet=_snippet(row["description"], query, 140),
            relevance=_score_item(query, name, body=(row["description"],)),
            url=f"/habits/{row['id']}",
        ))

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_diary(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search daily diary entries."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT id, entry_date, content
        FROM daily_diary
        WHERE user_id = ? AND content {op} ?
        ORDER BY entry_date DESC
        LIMIT ?
    """, (user_id, pattern, limit)).fetchall()

    results: List[UniversalSearchResult] = []
    for row in rows:
        entry_date = _iso_str(row["entry_date"]) or str(row["entry_date"])
        content = row["content"] or ""
        results.append(UniversalSearchResult(
            source="diary",
            source_label="Diary",
            id=row["id"],
            title=f"Diary — {entry_date}",
            subtitle=entry_date,
            snippet=_snippet(content, query, 170),
            relevance=_score_item(query, entry_date, body=(content,), body_score=0.52),
            url="/mood",
        ))

    return results


def _search_mood(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search Apple Health State of Mind entries and mood questionnaires
    (PHQ-9, GAD-7, ASRM, SHAPS)."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    ql = query.strip().lower()
    results: List[UniversalSearchResult] = []

    # 1. Apple Health State of Mind
    try:
        rows = conn.execute(f"""
            SELECT id, recorded_at, kind, valence, valence_classification, labels
            FROM mood_state_of_mind
            WHERE user_id = ?
              AND (kind {op} ?
                   OR valence_classification {op} ?
                   OR CAST(labels AS TEXT) {op} ?)
            ORDER BY recorded_at DESC
            LIMIT ?
        """, (user_id, pattern, pattern, pattern, limit * 2)).fetchall()
        for r in rows:
            d = dict(r)
            raw_labels = d.get("labels")
            if isinstance(raw_labels, str):
                try:
                    raw_labels = json.loads(raw_labels)
                except Exception:
                    raw_labels = []
            labels_list = [str(x) for x in raw_labels] if isinstance(raw_labels, list) else []
            labels_str = ", ".join(labels_list)
            day = _iso_str(d.get("recorded_at")) or ""
            vc = d.get("valence_classification") or "Mood check-in"
            title = f"{vc.replace('_', ' ').title()} ({day})" if day else vc.replace("_", " ").title()
            results.append(UniversalSearchResult(
                source="mood",
                source_label="Mood",
                id=d["id"],
                title=title,
                subtitle=d.get("kind"),
                snippet=_snippet(labels_str, query, 160) if labels_str else None,
                relevance=_score_item(query, vc, secondary=(labels_str, d.get("kind"))),
                url="/mood",
            ))
    except Exception:
        _safe_rollback(conn)

    # 2. Mood questionnaires (matched by questionnaire name / clinical topic)
    questionnaires = (
        ("mood_phq9_responses", "PHQ-9 Depression Questionnaire", ("phq", "phq-9", "phq9", "depression", "mood", "questionnaire")),
        ("mood_gad7_responses", "GAD-7 Anxiety Questionnaire", ("gad", "gad-7", "gad7", "anxiety", "worry", "mood", "questionnaire")),
        ("mood_asrm_responses", "ASRM Mania Questionnaire", ("asrm", "mania", "mood", "questionnaire")),
        ("mood_shaps_responses", "SHAPS Anhedonia Questionnaire", ("shaps", "anhedonia", "pleasure", "mood", "questionnaire")),
    )
    for table, label, keywords in questionnaires:
        if len(results) >= limit:
            break
        if not any(ql in kw or kw in ql for kw in keywords):
            continue
        try:
            row = conn.execute(f"""
                SELECT response_date, total_score
                FROM {table}
                WHERE user_id = ?
                ORDER BY response_date DESC
                LIMIT 1
            """, (user_id,)).fetchone()
            if row:
                rdate = _iso_str(row["response_date"]) or ""
                score = row["total_score"]
                results.append(UniversalSearchResult(
                    source="mood",
                    source_label="Mood",
                    id=_stable_int_id(f"mood_q:{table}"),
                    title=label,
                    subtitle=f"Latest: {rdate}" if rdate else None,
                    snippet=f"Latest score: {score}" if score is not None else None,
                    relevance=_score_item(query, label, secondary=keywords),
                    url="/mood",
                ))
        except Exception:
            _safe_rollback(conn)

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_wiki(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search wiki pages by name (title or alias) and by body (markdown
    content or outline blocks). Each page surfaces at most once.

    Names and bodies are fetched separately so a run of daily notes
    mentioning someone can't push that person's own page out of the limit;
    body hits used to score a flat 0.55, above the trigram similarity of a
    longer title ("Alice" vs "Alice Example" is ~0.4), and the page
    didn't appear at all."""
    pattern = f"%{query}%"
    op = _like_op(conn)

    by_page: dict[int, dict] = {}

    def add(pid, title, is_daily, snippet, relevance):
        cur = by_page.get(pid)
        if cur is None:
            by_page[pid] = {"id": pid, "title": title, "is_daily": bool(is_daily),
                            "snippet": snippet, "relevance": relevance}
            return
        cur["relevance"] = max(cur["relevance"], relevance)
        if not cur["snippet"]:
            cur["snippet"] = snippet

    if _is_sqlite(conn):
        named = conn.execute("""
            SELECT p.id, p.title, p.is_daily, p.content, a.alias
            FROM wiki_pages p
            LEFT JOIN wiki_aliases a ON a.page_id = p.id AND a.alias LIKE ?
            WHERE p.user_id = ? AND (p.title LIKE ? OR a.alias IS NOT NULL)
            ORDER BY (lower(p.title) = lower(?) OR lower(a.alias) = lower(?)) DESC,
                     length(p.title)
            LIMIT ?
        """, (pattern, user_id, pattern, query, query, limit * 5)).fetchall()
    else:
        named = conn.execute(f"""
            SELECT p.id, p.title, p.is_daily, p.content, a.alias
            FROM wiki_pages p
            LEFT JOIN wiki_aliases a ON a.page_id = p.id AND a.alias {op} %s
            WHERE p.user_id = %s AND (p.title {op} %s OR a.alias IS NOT NULL)
            ORDER BY (lower(p.title) = lower(%s) OR lower(a.alias) = lower(%s)) DESC,
                     length(p.title)
            LIMIT %s
        """, (pattern, user_id, pattern, query, query, limit * 5)).fetchall()
    for row in named:
        scores = [_title_score(query, row["title"]), _title_score(query, row["alias"] or "")]
        best = max((sc for sc in scores if sc is not None), default=None)
        if best is not None:
            add(row["id"], row["title"], row["is_daily"], _snippet(row["content"], query, 160) or "", best)

    if _is_sqlite(conn):
        content_rows = conn.execute("""
            SELECT id, title, is_daily, content
            FROM wiki_pages
            WHERE user_id = ? AND content LIKE ?
            ORDER BY updated_at DESC
            LIMIT ?
        """, (user_id, pattern, limit * 2)).fetchall()
    else:
        content_rows = conn.execute(f"""
            SELECT id, title, is_daily, content
            FROM wiki_pages
            WHERE user_id = %s AND content {op} %s
            ORDER BY updated_at DESC
            LIMIT %s
        """, (user_id, pattern, limit * 2)).fetchall()
    for row in content_rows:
        add(row["id"], row["title"], row["is_daily"], _snippet(row["content"], query, 160) or "",
            _WIKI_DAILY_BODY if row["is_daily"] else _WIKI_BODY)

    # Outline-mode pages keep their body in wiki_blocks, not wiki_pages.content.
    if _is_sqlite(conn):
        block_rows = conn.execute("""
            SELECT b.page_id, p.title, p.is_daily, b.content
            FROM wiki_blocks b
            JOIN wiki_pages p ON p.id = b.page_id
            WHERE b.user_id = ? AND b.content LIKE ?
            ORDER BY p.updated_at DESC
            LIMIT ?
        """, (user_id, pattern, limit * 2)).fetchall()
    else:
        block_rows = conn.execute(f"""
            SELECT b.page_id, p.title, p.is_daily, b.content
            FROM wiki_blocks b
            JOIN wiki_pages p ON p.id = b.page_id
            WHERE b.user_id = %s AND b.content {op} %s
            ORDER BY p.updated_at DESC
            LIMIT %s
        """, (user_id, pattern, limit * 2)).fetchall()
    for row in block_rows:
        add(row["page_id"], row["title"], row["is_daily"], _snippet(row["content"], query, 160) or "",
            _WIKI_DAILY_BODY if row["is_daily"] else _WIKI_BODY)

    results: List[UniversalSearchResult] = []
    # Stable sort: within a tier, the order fetched (most recently updated first).
    for entry in sorted(by_page.values(), key=lambda e: e["relevance"], reverse=True)[:limit]:
        results.append(UniversalSearchResult(
            source="wiki",
            source_label="Wiki",
            id=entry["id"],
            title=entry["title"],
            subtitle="Daily note" if entry["is_daily"] else None,
            snippet=entry["snippet"] or None,
            relevance=entry["relevance"],
            url=f"/wiki/{quote(entry['title'], safe='')}",
        ))
    return results


def _search_notes(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search health notes."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT id, title, content, note_type, date
        FROM health_notes
        WHERE user_id = ? AND (title {op} ? OR content {op} ?)
        ORDER BY date DESC, id DESC
        LIMIT ?
    """, (user_id, pattern, pattern, limit * 2)).fetchall()

    results: List[UniversalSearchResult] = []
    for row in rows:
        title = row["title"] or f"Note ({row['note_type']})"
        results.append(UniversalSearchResult(
            source="notes",
            source_label="Health Notes",
            id=row["id"],
            title=title,
            subtitle=_iso_str(row["date"]),
            snippet=_snippet(row["content"], query, 160),
            relevance=_score_item(query, row["title"], secondary=(row["note_type"],), body=(row["content"],)),
            url="/health-history",
        ))

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_supplements(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search active and past supplements/medications via `supplement_definitions`
    + `supplement_periods` (migrated off legacy `supplements`)."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT d.id, d.name, d.kind, d.category, d.notes, d.active_ingredients,
               d.target_biomarkers, p.brand, p.morning_dose, p.evening_dose,
               p.form, p.end_date, p.end_reason, p.notes AS period_notes
        FROM supplement_definitions d
        LEFT JOIN supplement_periods p ON p.definition_id = d.id
        WHERE d.user_id = ? AND d.archived_at IS NULL
          AND (
              d.name {op} ?
              OR d.category {op} ?
              OR d.notes {op} ?
              OR d.active_ingredients {op} ?
              OR d.target_biomarkers {op} ?
              OR p.brand {op} ?
              OR p.form {op} ?
              OR p.notes {op} ?
              OR p.end_reason {op} ?
          )
        ORDER BY (CASE WHEN p.end_date IS NULL THEN 0 ELSE 1 END), d.position, d.id DESC
        LIMIT ?
    """, (user_id, pattern, pattern, pattern, pattern, pattern, pattern, pattern, pattern, pattern, limit * 4)).fetchall()

    # Deduplicate by definition id, preferring active period metadata.
    by_def: dict[int, dict[str, Any]] = {}
    for row in rows:
        d = dict(row)
        did = d["id"]
        if did not in by_def:
            by_def[did] = d

    kind_labels = {"prescription": "Rx", "otc": "OTC", "supplement": "Supplement"}
    results: List[UniversalSearchResult] = []
    for d in by_def.values():
        subtitle_parts = []
        if d.get("brand"):
            subtitle_parts.append(d["brand"])
        if d.get("category"):
            subtitle_parts.append(d["category"])
        elif d.get("kind") in kind_labels:
            subtitle_parts.append(kind_labels[d["kind"]])
        if d.get("end_date"):
            subtitle_parts.append("Past")

        dose_parts = [p for p in (
            f"AM: {d['morning_dose']}" if d.get("morning_dose") else None,
            f"PM: {d['evening_dose']}" if d.get("evening_dose") else None,
        ) if p]
        raw_snippet = d.get("notes") or d.get("period_notes") or (", ".join(dose_parts) if dose_parts else None)

        relevance = _score_item(
            query,
            d.get("name"),
            secondary=(d.get("brand"), d.get("category"), d.get("form"), d.get("active_ingredients"), d.get("target_biomarkers")),
            body=(d.get("notes"), d.get("period_notes"), d.get("end_reason")),
        )
        results.append(UniversalSearchResult(
            source="supplements",
            source_label="Supplements & Meds",
            id=d["id"],
            title=d["name"],
            subtitle=" · ".join(subtitle_parts) if subtitle_parts else None,
            snippet=_snippet(raw_snippet, query, 160),
            relevance=relevance,
            url=f"/supplements/{d['id']}",
        ))

    results.sort(key=lambda r: (-r.relevance, r.title.lower()))
    return results[:limit]


def _search_imaging(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search imaging studies."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT id, study_type, study_date, body_part, description, report_findings
        FROM imaging_studies
        WHERE user_id = ?
          AND (study_type {op} ?
               OR description {op} ?
               OR body_part {op} ?
               OR report_findings {op} ?)
        ORDER BY study_date DESC, id DESC
        LIMIT ?
    """, (user_id, pattern, pattern, pattern, pattern, limit * 2)).fetchall()

    results: List[UniversalSearchResult] = []
    for row in rows:
        study_type = (row["study_type"] or "").upper()
        body_part = row["body_part"] or ""
        title = f"{study_type} — {body_part}" if (study_type and body_part) else (study_type or body_part or row["description"] or "Imaging Study")
        results.append(UniversalSearchResult(
            source="imaging",
            source_label="Imaging",
            id=row["id"],
            title=title,
            subtitle=_iso_str(row["study_date"]),
            snippet=_snippet(row["report_findings"] or row["description"], query, 160),
            relevance=_score_item(
                query,
                title,
                secondary=(body_part, study_type, row["description"]),
                body=(row["report_findings"],),
            ),
            url="/imaging",
        ))

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_workouts(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search workouts across `manual_workouts` + `manual_sets` (includes
    merged Strong workouts) and `oura_workouts`."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    results: List[UniversalSearchResult] = []

    # 1. Manual / Strength / HealthKit workouts
    try:
        rows = conn.execute(f"""
            SELECT id, name, start_time, plan_date, duration_seconds, activity_type, notes, status
            FROM manual_workouts
            WHERE user_id = ?
              AND (name {op} ?
                   OR activity_type {op} ?
                   OR notes {op} ?)
            ORDER BY COALESCE(CAST(start_time AS TEXT), CAST(plan_date AS TEXT), '') DESC, id DESC
            LIMIT ?
        """, (user_id, pattern, pattern, pattern, limit * 2)).fetchall()
        for row in rows:
            d = dict(row)
            wdate = _iso_str(d.get("start_time") or d.get("plan_date")) or ""
            dur_min = (int(d["duration_seconds"]) // 60) if d.get("duration_seconds") else None
            title = d.get("name") or (f"Workout — {wdate}" if wdate else "Workout")
            sub_parts = [p for p in (wdate, f"{dur_min} min" if dur_min else None, d.get("activity_type")) if p]
            results.append(UniversalSearchResult(
                source="workouts",
                source_label="Workouts",
                id=d["id"],
                title=title,
                subtitle=" · ".join(sub_parts) if sub_parts else None,
                snippet=_snippet(d.get("notes"), query, 140),
                relevance=_score_item(query, title, secondary=(d.get("activity_type"),), body=(d.get("notes"),)),
                url=f"/workouts/manual/{d['id']}",
            ))
    except Exception:
        _safe_rollback(conn)

    # 2. Exercises in manual_sets (deduplicated by exercise name -> links to ExerciseDetail)
    try:
        rows = conn.execute(f"""
            SELECT ms.exercise_name, COUNT(*) AS set_count, MAX(mw.start_time) AS last_performed
            FROM manual_sets ms
            JOIN manual_workouts mw ON mw.id = ms.workout_id AND mw.user_id = ms.user_id
            WHERE ms.user_id = ? AND ms.exercise_name {op} ?
            GROUP BY ms.exercise_name
            ORDER BY last_performed DESC
            LIMIT ?
        """, (user_id, pattern, limit)).fetchall()
        for row in rows:
            d = dict(row)
            ex_name = d["exercise_name"]
            last_date = _iso_str(d.get("last_performed"))
            sub_parts = [p for p in (f"{d['set_count']} sets", f"Last: {last_date}" if last_date else None) if p]
            results.append(UniversalSearchResult(
                source="workouts",
                source_label="Workouts",
                id=_stable_int_id(f"exercise:{ex_name.lower()}"),
                title=ex_name,
                subtitle=" · ".join(sub_parts) if sub_parts else "Exercise",
                snippet="Strength exercise history",
                relevance=_score_item(query, ex_name),
                url=f"/workouts/exercise/{quote(ex_name, safe='')}",
            ))
    except Exception:
        _safe_rollback(conn)

    # 3. Oura workouts (activity / label)
    try:
        rows = conn.execute(f"""
            SELECT id, day, activity, label, duration, calories, intensity
            FROM oura_workouts
            WHERE user_id = ?
              AND (label {op} ? OR activity {op} ?)
            ORDER BY day DESC
            LIMIT ?
        """, (user_id, pattern, pattern, limit)).fetchall()
        for row in rows:
            d = dict(row)
            title = d.get("label") or (d.get("activity") or "Oura Workout").replace("_", " ").title()
            wdate = _iso_str(d.get("day"))
            dur_min = (int(d["duration"]) // 60) if d.get("duration") else None
            sub_parts = [p for p in (wdate, f"{dur_min} min" if dur_min else None, "Oura") if p]
            snippet_parts = [p for p in (
                f"{round(float(d['calories']))} kcal" if d.get("calories") else None,
                d.get("intensity"),
            ) if p]
            results.append(UniversalSearchResult(
                source="workouts",
                source_label="Workouts",
                id=_stable_int_id(f"oura_workout:{d['id']}"),
                title=title,
                subtitle=" · ".join(sub_parts) if sub_parts else "Oura",
                snippet=" · ".join(snippet_parts) if snippet_parts else None,
                relevance=_score_item(query, title, secondary=(d.get("activity"),)),
                url=f"/workouts/oura/{quote(str(d['id']), safe='')}",
            ))
    except Exception:
        _safe_rollback(conn)

    results.sort(key=lambda r: (-r.relevance, r.title.lower()))
    return results[:limit]


def _search_medical_history(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search both personal and family medical history."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    results: List[UniversalSearchResult] = []

    # 1. Personal medical history
    try:
        rows = conn.execute(f"""
            SELECT id, condition, diagnosed_year, status, notes
            FROM personal_medical_history
            WHERE user_id = ?
              AND (condition {op} ? OR status {op} ? OR notes {op} ?)
            ORDER BY id DESC
            LIMIT ?
        """, (user_id, pattern, pattern, pattern, limit * 2)).fetchall()
        for row in rows:
            sub_parts = ["Personal"]
            if row["diagnosed_year"]:
                sub_parts.append(f"Diagnosed {row['diagnosed_year']}")
            if row["status"]:
                sub_parts.append(row["status"])
            results.append(UniversalSearchResult(
                source="medical_history",
                source_label="Health History",
                id=row["id"],
                title=row["condition"],
                subtitle=" · ".join(sub_parts),
                snippet=_snippet(row["notes"], query, 160),
                relevance=_score_item(query, row["condition"], secondary=(row["status"],), body=(row["notes"],)),
                url="/health-history",
            ))
    except Exception:
        _safe_rollback(conn)

    # 2. Family medical history
    try:
        rows = conn.execute(f"""
            SELECT id, relation, condition, age_of_onset, notes
            FROM family_medical_history
            WHERE user_id = ?
              AND (condition {op} ? OR relation {op} ? OR notes {op} ?)
            ORDER BY id DESC
            LIMIT ?
        """, (user_id, pattern, pattern, pattern, limit * 2)).fetchall()
        for row in rows:
            rel_label = (row["relation"] or "Family").replace("_", " ").title()
            sub_parts = [f"Family ({rel_label})"]
            if row["age_of_onset"]:
                sub_parts.append(f"Onset age {row['age_of_onset']}")
            results.append(UniversalSearchResult(
                source="medical_history",
                source_label="Health History",
                id=_stable_int_id(f"fam_hx:{row['id']}"),
                title=row["condition"],
                subtitle=" · ".join(sub_parts),
                snippet=_snippet(row["notes"], query, 160),
                relevance=_score_item(query, row["condition"], secondary=(rel_label, row["relation"]), body=(row["notes"],)),
                url="/health-history",
            ))
    except Exception:
        _safe_rollback(conn)

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_actions(conn, user_id: str, query: str, limit: int, *, apoe_hidden: bool = True) -> List[UniversalSearchResult]:
    """Search health actions, strictly gated through `disclosure.drop_apoe_actions`
    (HUD-395: hides actions whose source insight is hidden even if their own text
    is clean)."""
    from ..services import disclosure as DISC

    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT id, title, detail, source, insight_title, domain, priority, status,
               apoe_disclosure_at_generation
        FROM health_actions
        WHERE user_id = ?
          AND (title {op} ? OR detail {op} ?
               OR domain {op} ? OR insight_title {op} ?)
        ORDER BY CASE priority WHEN 'high' THEN 0 ELSE 1 END, id DESC
        LIMIT ?
    """, (user_id, pattern, pattern, pattern, pattern, limit * 3)).fetchall()

    items = [dict(r) for r in rows]
    if apoe_hidden:
        items = DISC.drop_apoe_actions(conn, user_id, items)

    results: List[UniversalSearchResult] = []
    for d in items:
        sub_parts = [p for p in (d.get("status"), d.get("priority"), d.get("domain")) if p]
        results.append(UniversalSearchResult(
            source="actions",
            source_label="Health Actions",
            id=d["id"],
            title=d["title"],
            subtitle=" · ".join(sub_parts) if sub_parts else None,
            snippet=_snippet(d.get("detail") or d.get("insight_title"), query, 160),
            relevance=_score_item(query, d.get("title"), secondary=(d.get("domain"), d.get("insight_title")), body=(d.get("detail"),)),
            url="/actions",
        ))

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_food(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search logged meals (`food_log`, deduplicated by food name) and user's
    saved custom foods (`foods`)."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    by_name: dict[str, UniversalSearchResult] = {}

    # 1. User's food log (deduplicated by food_name)
    try:
        rows = conn.execute(f"""
            SELECT id, food_name, meal, log_date, calories, protein, carbs, fat
            FROM food_log
            WHERE user_id = ?
              AND (food_name {op} ? OR meal {op} ?)
            ORDER BY log_date DESC, id DESC
            LIMIT ?
        """, (user_id, pattern, pattern, limit * 8)).fetchall()
        counts: dict[str, int] = {}
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            d = dict(row)
            fname = str(d.get("food_name") or "").strip()
            if not fname:
                continue
            k = fname.lower()
            counts[k] = counts.get(k, 0) + 1
            if k not in latest:
                latest[k] = d
        for k, d in latest.items():
            fname = str(d["food_name"])
            ldate = _iso_str(d.get("log_date"))
            sub_parts = [p for p in (
                d.get("meal").title() if d.get("meal") else None,
                ldate,
                f"Logged {counts[k]}×" if counts[k] > 1 else None,
            ) if p]
            macros = [p for p in (
                f"{round(float(d['calories']))} kcal" if d.get("calories") is not None else None,
                f"{round(float(d['protein']))}g protein" if d.get("protein") is not None else None,
            ) if p]
            by_name[k] = UniversalSearchResult(
                source="food",
                source_label="Food & Nutrition",
                id=d["id"],
                title=fname,
                subtitle=" · ".join(sub_parts) if sub_parts else None,
                snippet=" · ".join(macros) if macros else None,
                relevance=_score_item(query, fname, secondary=(d.get("meal"),)),
                url="/food",
            )
    except Exception:
        _safe_rollback(conn)

    # 2. User's saved foods
    try:
        rows = conn.execute(f"""
            SELECT id, name, brand, calories, protein
            FROM foods
            WHERE user_id = ?
              AND (name {op} ? OR brand {op} ?)
            ORDER BY id DESC
            LIMIT ?
        """, (user_id, pattern, pattern, limit * 2)).fetchall()
        for row in rows:
            d = dict(row)
            fname = str(d.get("name") or "").strip()
            if not fname or fname.lower() in by_name:
                continue
            macros = [p for p in (
                f"{round(float(d['calories']))} kcal" if d.get("calories") is not None else None,
                f"{round(float(d['protein']))}g protein" if d.get("protein") is not None else None,
            ) if p]
            by_name[fname.lower()] = UniversalSearchResult(
                source="food",
                source_label="Food & Nutrition",
                id=_stable_int_id(f"food:{d['id']}"),
                title=fname,
                subtitle=d.get("brand") or "Saved food",
                snippet=" · ".join(macros) if macros else None,
                relevance=_score_item(query, fname, secondary=(d.get("brand"),)),
                url="/food",
            )
    except Exception:
        _safe_rollback(conn)

    results = sorted(by_name.values(), key=lambda r: (-r.relevance, r.title.lower()))
    return results[:limit]


def _search_recommendations(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search books, movies, and TV recommendations (`media_recommendations`)."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT id, media_type, title, creator, year, status, rating, why,
               where_to_watch, recommended_by, notes
        FROM media_recommendations
        WHERE user_id = ?
          AND (title {op} ? OR creator {op} ?
               OR why {op} ? OR notes {op} ?
               OR recommended_by {op} ? OR media_type {op} ?)
        ORDER BY updated_at DESC, id DESC
        LIMIT ?
    """, (user_id, pattern, pattern, pattern, pattern, pattern, pattern, limit * 2)).fetchall()

    type_labels = {"book": "Book", "movie": "Movie", "tv": "TV"}
    results: List[UniversalSearchResult] = []
    for row in rows:
        d = dict(row)
        mtype = type_labels.get(d.get("media_type") or "", (d.get("media_type") or "").title())
        sub_parts = [p for p in (mtype, d.get("creator"), str(d["year"]) if d.get("year") else None, d.get("status")) if p]
        results.append(UniversalSearchResult(
            source="recommendations",
            source_label="Recommendations",
            id=d["id"],
            title=d["title"],
            subtitle=" · ".join(sub_parts) if sub_parts else None,
            snippet=_snippet(d.get("why") or d.get("notes"), query, 160),
            relevance=_score_item(
                query,
                d.get("title"),
                secondary=(d.get("creator"), mtype, d.get("recommended_by")),
                body=(d.get("why"), d.get("notes")),
            ),
            url="/recommendations",
        ))

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_gratitude(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search gratitude journal entries (caller enforces `gratitude.enabled`)."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT id, entry_date, items
        FROM gratitude_entries
        WHERE user_id = ? AND CAST(items AS TEXT) {op} ?
        ORDER BY entry_date DESC
        LIMIT ?
    """, (user_id, pattern, limit)).fetchall()

    results: List[UniversalSearchResult] = []
    for row in rows:
        d = dict(row)
        raw_items = d.get("items")
        if isinstance(raw_items, str):
            try:
                raw_items = json.loads(raw_items)
            except Exception:
                raw_items = [raw_items]
        items = [str(x).strip() for x in raw_items if str(x).strip()] if isinstance(raw_items, list) else []
        joined = " · ".join(items)
        edate = _iso_str(d.get("entry_date")) or str(d.get("entry_date"))
        results.append(UniversalSearchResult(
            source="gratitude",
            source_label="Gratitude",
            id=d["id"],
            title=f"Gratitude — {edate}",
            subtitle=edate,
            snippet=_snippet(joined, query, 170),
            relevance=_score_item(query, edate, body=(joined,), body_score=0.55),
            url="/gratitude",
        ))

    return results


def _search_glp1(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search GLP-1 regimens and dose notes (caller enforces `glp1.enabled`)."""
    from ..services.glp1 import catalog as glp1_catalog

    ql = query.strip().lower()
    pattern = f"%{query}%"
    op = _like_op(conn)
    results: List[UniversalSearchResult] = []

    # 1. Regimens (tiny per-user table; match against catalog generic/brand/label + custom_name)
    try:
        rows = conn.execute("""
            SELECT id, drug_id, custom_name, route, dose_mg, schedule, started_on, ended_on
            FROM glp1_regimens
            WHERE user_id = ?
            ORDER BY started_on DESC, id DESC
            LIMIT 50
        """, (user_id,)).fetchall()
        for row in rows:
            d = dict(row)
            drug = glp1_catalog.BY_ID.get(d.get("drug_id") or "")
            label = d.get("custom_name") or (drug.label if drug else d.get("drug_id") or "GLP-1")
            generic = drug.generic if drug else ""
            brands = " ".join(drug.brands) if drug else ""
            haystack = " ".join((label, generic, brands, str(d.get("drug_id") or ""), str(d.get("route") or ""), "glp-1 glp1")).lower()
            if ql not in haystack:
                continue
            dose_str = f"{float(d['dose_mg']):g} mg" if d.get("dose_mg") is not None else None
            sub_parts = [p for p in (dose_str, d.get("schedule"), "Ended" if d.get("ended_on") else "Active") if p]
            results.append(UniversalSearchResult(
                source="glp1",
                source_label="GLP-1",
                id=d["id"],
                title=label,
                subtitle=" · ".join(sub_parts) if sub_parts else None,
                snippet=f"Started {_iso_str(d.get('started_on'))}" if d.get("started_on") else None,
                relevance=_score_item(query, label, secondary=(generic, brands, d.get("drug_id"), "glp-1", "glp1")),
                url="/glp1",
            ))
    except Exception:
        _safe_rollback(conn)

    # 2. Dose notes
    if len(results) < limit:
        try:
            rows = conn.execute(f"""
                SELECT id, local_date, dose_mg, status, site, note
                FROM glp1_doses
                WHERE user_id = ?
                  AND (note {op} ? OR site {op} ?)
                ORDER BY local_date DESC, id DESC
                LIMIT ?
            """, (user_id, pattern, pattern, limit)).fetchall()
            for row in rows:
                d = dict(row)
                ldate = _iso_str(d.get("local_date")) or ""
                dose_str = f"{float(d['dose_mg']):g} mg" if d.get("dose_mg") is not None else ""
                results.append(UniversalSearchResult(
                    source="glp1",
                    source_label="GLP-1",
                    id=_stable_int_id(f"glp1_dose:{d['id']}"),
                    title=f"GLP-1 dose ({dose_str}) — {ldate}".strip(),
                    subtitle=d.get("status"),
                    snippet=_snippet(d.get("note") or d.get("site"), query, 160),
                    relevance=_score_item(query, ldate, secondary=(d.get("site"),), body=(d.get("note"),)),
                    url="/glp1",
                ))
        except Exception:
            _safe_rollback(conn)

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_books(conn, user_id: str, query: str, limit: int) -> List[UniversalSearchResult]:
    """Search personal books library (caller enforces `mike_only`)."""
    pattern = f"%{query}%"
    op = _like_op(conn)
    rows = conn.execute(f"""
        SELECT id, title, author, source, status, rating, notes
        FROM books
        WHERE user_id = ?
          AND (title {op} ? OR author {op} ? OR notes {op} ?)
        ORDER BY acquired_date DESC, id DESC
        LIMIT ?
    """, (user_id, pattern, pattern, pattern, limit * 2)).fetchall()

    results: List[UniversalSearchResult] = []
    for row in rows:
        d = dict(row)
        sub_parts = [p for p in (d.get("author"), d.get("status"), d.get("source")) if p]
        results.append(UniversalSearchResult(
            source="books",
            source_label="Books",
            id=d["id"],
            title=d["title"],
            subtitle=" · ".join(sub_parts) if sub_parts else None,
            snippet=_snippet(d.get("notes"), query, 160),
            relevance=_score_item(query, d.get("title"), secondary=(d.get("author"),), body=(d.get("notes"),)),
            url=f"/books?highlight={d['id']}",
        ))

    results.sort(key=lambda r: -r.relevance)
    return results[:limit]


def _search_oura_metrics(query: str, limit: int) -> List[UniversalSearchResult]:
    """Search Biometrics metric names across Oura Ring, Withings body comp &
    blood pressure, Biological Age / PhenoAge, and Apple Health."""
    results: List[UniversalSearchResult] = []
    ql = query.strip().lower()
    if not ql:
        return results

    for idx, (key, name, subtitle, description, keywords, url) in enumerate(BIOMETRIC_METRICS):
        haystack = f"{key} {name} {subtitle} {description} {keywords}".lower()
        if ql not in haystack:
            continue
        relevance = _score_item(
            query,
            name,
            secondary=(key.replace("_", " "), subtitle, keywords),
            body=(description,),
            body_score=0.55,
        )
        results.append(UniversalSearchResult(
            source="oura",
            source_label="Biometrics",
            id=idx + 1,
            title=name,
            subtitle=subtitle,
            snippet=description,
            relevance=relevance,
            url=url,
        ))

    results.sort(key=lambda r: (-r.relevance, r.title.lower()))
    return results[:limit]


def _safe_rollback(conn) -> None:
    """Reset a failed transaction on a read-only search connection so one
    failing source never poisons subsequent queries in Postgres."""
    rb = getattr(conn, "rollback", None)
    if callable(rb):
        try:
            rb()
        except Exception:
            pass


def _is_mike_only_enabled(user: User) -> bool:
    """Fail-closed check for operator / mike_only surfaces."""
    try:
        from ..services.analytics import MIKE_ONLY, feature_enabled
        return bool(feature_enabled(user.user_id, MIKE_ONLY, is_operator=auth_config.is_operator(user.email)))
    except Exception:
        return False


def _read_bool_prefs(conn, user_id: Any) -> tuple[bool, bool]:
    """Read gratitude.enabled and glp1.enabled in one round-trip (fail-closed)."""
    try:
        rows = conn.execute(
            "SELECT key, value FROM user_preferences "
            "WHERE user_id = ? AND key IN ('gratitude.enabled', 'glp1.enabled')",
            (user_id,),
        ).fetchall()
    except Exception:
        _safe_rollback(conn)
        return False, False
    vals: dict[str, bool] = {}
    for row in rows:
        raw = row["value"]
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                pass
        vals[str(row["key"])] = (raw is True)
    return vals.get("gratitude.enabled", False), vals.get("glp1.enabled", False)


def _is_gratitude_enabled(conn, user_id: Any) -> bool:
    try:
        from ..services import gratitude as gratitude_svc
        return bool(gratitude_svc.enabled(conn, user_id))
    except Exception:
        return False


def _is_glp1_enabled(conn, user_id: Any) -> bool:
    try:
        from ..services.glp1 import store as glp1_store
        return bool(glp1_store.enabled(conn, user_id))
    except Exception:
        return False


# =============================================================================
# UNIVERSAL SEARCH ENDPOINT
# =============================================================================

@router.get("/universal", response_model=UniversalSearchResponse)
def universal_search(
    q: str = Query(..., min_length=1, max_length=200, description="Search query"),
    sources: Optional[str] = Query(None, description="Comma-separated list of sources to search"),
    limit: int = Query(10, ge=1, le=50, description="Results per source"),
    user: User = Depends(require_auth),
):
    """
    Universal search across all enabled user data domains.

    Respects per-user feature toggles (`habits_off`, `gratitude.enabled`,
    `glp1.enabled`, `mike_only`) and APOE disclosure (`HUD-66` / `HUD-109`).
    """
    query = q.strip()
    if not query:
        return UniversalSearchResponse(query="", total_results=0, results=[], available_sources=[])

    all_results: List[UniversalSearchResult] = []
    available_sources: List[UniversalSearchSource] = []

    with get_db_context() as conn:
        from ..services import disclosure as DISC
        from ..services.habits_pref import habits_off

        is_apoe_hidden = DISC.apoe_hidden(conn, user.user_id)
        is_habits_off = habits_off(conn, user.user_id)
        is_gratitude_on, is_glp1_on = _read_bool_prefs(conn, user.user_id)
        is_mike_only = _is_mike_only_enabled(user)

        allowed_keys: list[str] = []
        for key, label in SOURCE_CATALOG:
            if key == "habits" and is_habits_off:
                continue
            if key == "gratitude" and not is_gratitude_on:
                continue
            if key == "glp1" and not is_glp1_on:
                continue
            if key == "books" and not is_mike_only:
                continue
            allowed_keys.append(key)
            available_sources.append(UniversalSearchSource(key=key, label=label))

        allowed_set = set(allowed_keys)
        if sources:
            selected_sources = [s.strip() for s in sources.split(",") if s.strip() in allowed_set]
        else:
            selected_sources = allowed_keys

        search_functions = {
            "narrative": lambda: _search_narrative(conn, user.user_id, query, limit, apoe_hidden=is_apoe_hidden),
            "correlations": lambda: _search_correlations(
                conn, user.user_id, query, limit,
                apoe_hidden=is_apoe_hidden, habits_off=is_habits_off, glp1_on=is_glp1_on,
            ),
            "dna_insights": lambda: _search_insights(conn, user.user_id, query, limit, apoe_hidden=is_apoe_hidden),
            "dna_pgx": lambda: _search_dna_pgx(conn, user.user_id, query, limit, apoe_hidden=is_apoe_hidden),
            "dna_scores": lambda: _search_dna_scores(conn, user.user_id, query, limit, apoe_hidden=is_apoe_hidden),
            "dna_ancestry": lambda: _search_dna_ancestry(conn, user.user_id, query, limit, apoe_hidden=is_apoe_hidden),
            "dna_variants": lambda: _search_dna_variants(conn, user.user_id, query, limit, apoe_hidden=is_apoe_hidden),
            "blood_tests": lambda: _search_blood_tests(conn, user.user_id, query, limit, apoe_hidden=is_apoe_hidden),
            "documents": lambda: _search_documents(conn, user.user_id, query, limit, apoe_hidden=is_apoe_hidden),
            "imaging": lambda: _search_imaging(conn, user.user_id, query, limit),
            "supplements": lambda: _search_supplements(conn, user.user_id, query, limit),
            "actions": lambda: _search_actions(conn, user.user_id, query, limit, apoe_hidden=is_apoe_hidden),
            "medical_history": lambda: _search_medical_history(conn, user.user_id, query, limit),
            "notes": lambda: _search_notes(conn, user.user_id, query, limit),
            "wiki": lambda: _search_wiki(conn, user.user_id, query, limit),
            "diary": lambda: _search_diary(conn, user.user_id, query, limit),
            "mood": lambda: _search_mood(conn, user.user_id, query, limit),
            "habits": lambda: _search_habits(conn, user.user_id, query, limit),
            "workouts": lambda: _search_workouts(conn, user.user_id, query, limit),
            "food": lambda: _search_food(conn, user.user_id, query, limit),
            "oura": lambda: _search_oura_metrics(query, limit),
            "recommendations": lambda: _search_recommendations(conn, user.user_id, query, limit),
            "gratitude": lambda: _search_gratitude(conn, user.user_id, query, limit),
            "glp1": lambda: _search_glp1(conn, user.user_id, query, limit),
            "books": lambda: _search_books(conn, user.user_id, query, limit),
        }

        for source in selected_sources:
            fn = search_functions.get(source)
            if fn is None:
                continue
            try:
                results = fn()
                all_results.extend(results)
            except Exception as e:
                _safe_rollback(conn)
                # Log but don't fail the entire search
                from ..services.secret_scrub import scrub_text
                print(f"Search error for {source}: {scrub_text(str(e))}")
                continue

        # APOE fail-closed post-filter across ALL genomic/insight/action/brief
        # sources while APOE is not shown (HUD-66 / HUD-109); a query that
        # names APOE gets one result saying so — from the query alone, never
        # from what was found.
        if is_apoe_hidden:
            apoe_checked_sources = _APOE_GENOME_SOURCES | {"correlations", "actions", "blood_tests", "documents"}
            safe_prs_notes = {DISC.WITHHELD_REASON, DISC.XAPOE_DROPPED_REASON, DISC.XAPOE_LABEL}
            filtered: List[UniversalSearchResult] = []
            for r in all_results:
                if r.source in apoe_checked_sources:
                    rsid_candidate = r.subtitle if (r.source == "dna_variants" and r.subtitle) else (
                        r.title if r.source == "dna_variants" else None
                    )
                    # Coordinate-level APOE gating is enforced in SQL by
                    # variant_sites_sql('v') / exclude_sites_sql(); here we keep
                    # an O(1) in-memory rsID check with zero extra DB round-trips.
                    if rsid_candidate and DISC.is_apoe_site(rsid=rsid_candidate):
                        continue
                    # Withheld / xAPOE PRS results already passed through disclosure.gate_scores
                    # and carry a constant disclosure notice that intentionally names "APOE".
                    snippet_for_check = None if (r.source == "dna_scores" and r.snippet in safe_prs_notes) else r.snippet
                    if DISC.mentions_apoe(r.title, r.subtitle, snippet_for_check):
                        continue
                filtered.append(r)
            all_results = filtered

            if DISC.names_apoe(query) and (_APOE_GENOME_SOURCES & set(selected_sources)):
                # Under Variants, where the page groups genome results.
                all_results.append(UniversalSearchResult(
                    source="dna_variants",
                    source_label="DNA Variants",
                    id=0,
                    title="APOE",
                    subtitle=None,
                    snippet=DISC.HIDDEN_NOTE,
                    relevance=1.0,
                    url=DISC.SETTINGS_PATH,
                ))

    # Sort all results by relevance. On a tie a wiki page goes first: a page
    # named for the thing is the answer, the rest are mentions of it.
    all_results.sort(key=lambda r: (-r.relevance, r.source != "wiki", _SOURCE_RANK.get(r.source, 99), r.title.lower()))

    return UniversalSearchResponse(
        query=query,
        total_results=len(all_results),
        results=all_results,
        available_sources=available_sources,
    )


@router.get("/", response_model=VariantListResponse)
def search_variants(
    q: str = Query(..., min_length=1, description="Search query"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    user: User = Depends(require_auth),
    conn = Depends(get_db),
):
    """
    Search variants by rsID, gene, or summary text.

    The search prioritizes:
    1. Exact rsID matches
    2. Partial rsID matches
    3. Gene matches
    4. Summary text matches
    """
    query_lower = q.lower().strip()
    from ..services import disclosure as DISC
    gate = f" AND {DISC.variant_sites_sql('v')}" if DISC.apoe_hidden(conn, user.user_id) else ""

    # Build search query
    search_query = """
        SELECT v.id, v.chrom, v.pos, v.rsid, v.ref, v.alt, v.qual,
               v.genotype, v.zygosity, v.depth,
               s.magnitude, s.repute, s.summary,
               CASE
                   WHEN LOWER(v.rsid) = ? THEN 1
                   WHEN LOWER(v.rsid) LIKE ? THEN 2
                   WHEN LOWER(s.gene) = ? THEN 3
                   WHEN LOWER(s.gene) LIKE ? THEN 4
                   WHEN LOWER(s.summary) LIKE ? THEN 5
                   ELSE 6
               END as match_rank
        FROM variants v
        LEFT JOIN snpedia_annotations s ON v.rsid = s.rsid
        WHERE v.user_id = ? AND """ + _CARRIED_V + """
          AND (LOWER(v.rsid) = ?
           OR LOWER(v.rsid) LIKE ?
           OR LOWER(s.gene) = ?
           OR LOWER(s.gene) LIKE ?
           OR LOWER(s.summary) LIKE ?)""" + gate + """
        ORDER BY match_rank, COALESCE(s.magnitude, -1) DESC
        LIMIT ? OFFSET ?
    """

    count_query = """
        SELECT COUNT(*) as count
        FROM variants v
        LEFT JOIN snpedia_annotations s ON v.rsid = s.rsid
        WHERE v.user_id = ? AND """ + _CARRIED_V + """
          AND (LOWER(v.rsid) = ?
           OR LOWER(v.rsid) LIKE ?
           OR LOWER(s.gene) = ?
           OR LOWER(s.gene) LIKE ?
           OR LOWER(s.summary) LIKE ?)
    """ + gate

    # Prepare search patterns
    exact = query_lower
    partial = f"%{query_lower}%"

    offset = (page - 1) * page_size

    # Execute count
    cursor = conn.execute(count_query, [user.user_id, exact, partial, exact, partial, partial])
    total = cursor.fetchone()['count']

    # Execute search
    cursor = conn.execute(
        search_query,
        [exact, partial, exact, partial, partial, user.user_id, exact, partial, exact, partial, partial, page_size, offset]
    )
    rows = cursor.fetchall()

    variants = [
        Variant(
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
            magnitude=row['magnitude'],
            repute=row['repute'],
            summary=row['summary'],
        )
        for row in rows
        if not (gate and DISC.row_is_apoe(dict(row)))
    ]

    return VariantListResponse(
        data=variants,
        total=total,
        page=page,
        page_size=page_size,
        has_more=(page * page_size) < total,
        apoe_hidden=bool(gate) or None,
    )


@router.get("/rsid/{rsid_prefix}")
def autocomplete_rsid(
    rsid_prefix: str,
    limit: int = Query(10, ge=1, le=50),
    user: User = Depends(require_auth),
    conn = Depends(get_db),
):
    """Autocomplete rsID search. APOE's sites are left out while it is not
    shown (HUD-66)."""
    from ..services import disclosure as DISC
    gate = f" AND {DISC.variant_sites_sql('v')}" if DISC.apoe_hidden(conn, user.user_id) else ""
    query = """
        SELECT DISTINCT v.rsid, s.magnitude, s.summary
        FROM variants v
        LEFT JOIN snpedia_annotations s ON v.rsid = s.rsid
        WHERE v.user_id = ? AND v.rsid IS NOT NULL AND LOWER(v.rsid) LIKE ?
          AND """ + _CARRIED_V + gate + """
        -- Postgres requires a DISTINCT query's ORDER BY to appear in the
        -- select list, and COALESCE(s.magnitude, -1) does not. `magnitude`
        -- itself does, and NULLS LAST says the same thing the coalesce was
        -- there to say: unannotated rsIDs sort after annotated ones.
        ORDER BY s.magnitude DESC NULLS LAST
        LIMIT ?
    """

    cursor = conn.execute(query, [user.user_id, f"{rsid_prefix.lower()}%", limit])

    return {
        'suggestions': [
            {
                'rsid': row['rsid'],
                'magnitude': row['magnitude'],
                'summary': row['summary'][:100] if row['summary'] else None,
            }
            for row in cursor
        ]
    }
