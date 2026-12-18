"""The DNA insights API.

GET returns the whole generated set grouped by domain, plus the run status so
the frontend can poll the same endpoint while generation is in flight. POST
/regenerate kicks a regeneration, POST /cancel asks the running one to stop
(see services/dna_insights.py for what a run does).
"""

import json
import logging
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request

from ..database import get_db, get_db_context
from ..auth.dependencies import require_auth, require_operator, User
from ..utils.http_cache import private_etag_response
from ..services.dna_insights import (
    DOMAINS, heal_stale_run, request_cancel, start_generation,
)
from ..services.dna_insights_cache import (
    get_cached_glossary,
    get_cached_gwas_tail,
    get_cached_insights,
    render_cached_etag_response,
    store_cached_glossary,
    store_cached_gwas_tail,
    store_cached_insights,
)
from ..services.dna_live_overlay import attach_live_overlays, fetch_latest_biomarkers
from ..services.dna_notify import email_pending
from ..services.insight_run_errors import run_error_code

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/dna/insights", tags=["dna-insights"])


def _loads(text, default):
    """A stored JSON column, or the default when it is empty or damaged —
    one bad row must not 500 the whole page."""
    if not text:
        return default
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _dedupe_sources(sources: list) -> list:
    seen: set = set()
    out: list = []
    for s in sources:
        if not isinstance(s, dict):
            continue
        key = (s.get("rsid"), s.get("source"), s.get("detail"))
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


@router.get("")
def get_insights(
    request: Request = None,
    user: User = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    run = conn.execute(
        "SELECT status, progress, progress_message, error_message, "
        "started_at, completed_at, cancel_requested "
        "FROM dna_insights_runs WHERE user_id = ?",
        [user.user_id]).fetchone()
    # A run whose heartbeat stopped fifteen minutes ago is not running,
    # whatever its row says; only check/heal when a run is actually in flight.
    if run and run["status"] in ("generating", "pending"):
        if heal_stale_run(conn, user.user_id):
            run = conn.execute(
                "SELECT status, progress, progress_message, error_message, "
                "started_at, completed_at, cancel_requested "
                "FROM dna_insights_runs WHERE user_id = ?",
                [user.user_id]).fetchone()

    is_running = bool(run and run["status"] in ("generating", "pending"))
    run_stamp = (
        run["status"] if run else "none",
        str(run["started_at"]) if run and run["started_at"] else None,
        str(run["completed_at"]) if run and run["completed_at"] else None,
    )

    # Always check live APOE disclosure state BEFORE consulting the per-user
    # cache so out-of-band preference toggles can never serve the wrong bucket.
    from ..services import disclosure as DISC
    hidden = DISC.apoe_hidden(conn, user.user_id)

    if not is_running:
        cached = get_cached_insights(
            conn, user.user_id, apoe_hidden=hidden, run_stamp=run_stamp,
        )
        if cached is not None:
            return render_cached_etag_response(
                request, etag=cached.etag, body_bytes=cached.body_bytes,
            )

    rows = conn.execute("""
        SELECT id, domain, title, verdict, confidence, body, action, sources,
               data_refs, generated_at, min_depth, mean_depth, evidence_tier, tier_rule,
               summary, technical_detail, what_would_change, prompt_version, model, payload_hash, annotation_set,
               apoe_disclosure_at_generation
        FROM dna_insights
        WHERE user_id = ?
        ORDER BY rank ASC, title ASC
    """, [user.user_id]).fetchall()
    # Insights about APOE are filtered out while it is not shown — never
    # regenerated for it (HUD-66; no regeneration without the user asking).
    if hidden:
        rows = DISC.drop_apoe_insights(rows)

    by_domain: dict[str, list] = {}
    all_items: list[dict] = []
    cited_traits: set[str] = set()
    for r in rows:
        sources = _dedupe_sources(_loads(r["sources"], []))
        for s in sources:
            if str(s.get("source") or "").startswith("GWAS") and s.get("trait"):
                cited_traits.add(s["trait"])
        item = {
            "id": r["id"],
            "title": r["title"],
            "verdict": r["verdict"],
            "confidence": r["confidence"],
            "body": r["body"],
            "action": r["action"],
            # Each source carries `tier` (reviewed, genotype-specific,
            # association…) and `max_confidence`; rows written before those
            # existed simply lack the keys.
            "sources": sources,
            # Read depth over the variant calls the insight cites: the
            # shallowest and the mean. Null for insights with no cited call.
            "min_depth": r["min_depth"],
            "mean_depth": r["mean_depth"],
            # T1/T2/T3 by rule (evidence_tiers.py); strong findings show first.
            "evidence_tier": r["evidence_tier"] or "T3",
            "tier_rule": r["tier_rule"],
            # The plain-language lead, the technical detail (collapsed), the
            # gap that would sharpen it, and what produced it.
            "summary": r["summary"],
            "technical_detail": r["technical_detail"],
            "what_would_change": r["what_would_change"],
            "provenance": {"prompt_version": r["prompt_version"], "model": r["model"],
                           "payload_hash": r["payload_hash"], "annotation_set": r["annotation_set"]},
            "data_refs": _loads(r["data_refs"], []),
            "generated_at": str(r["generated_at"]) if r["generated_at"] else None,
        }
        all_items.append(item)
        by_domain.setdefault(r["domain"], []).append(item)

    # Attach live lab overlays and biomarker deep-links at read time so fresh
    # blood panels show immediately without requiring full LLM regeneration.
    if all_items:
        attach_live_overlays(all_items, fetch_latest_biomarkers(conn, user.user_id, apoe_hidden=hidden))

    # The honest tail: how much genome-wide-significant GWAS signal exists
    # beyond what the insights cite. Traits an insight already rests on are
    # excluded, or the counter double-counts what the page just showed.
    gwas_tail = _query_gwas_tail(conn, user.user_id, hidden=hidden, cited_traits=cited_traits)

    # Findings that point opposite ways on one biomarker, with the person's
    # own lab beside them (HUD-333). Built from the rows shown above, so a
    # hidden APOE insight can't be reached through a card.
    from ..services.insight_reconcile import reconcile
    reconciliations = reconcile(
        conn, user.user_id, all_items)

    # email_pending requires r.status IN ('generating', 'pending'); skip the
    # upload_jobs join whenever no run is in flight.
    is_email_pending = email_pending(conn, user.user_id) if is_running else False

    payload = {
        "reconciliations": reconciliations,
        "status": run["status"] if run else "none",
        "progress": run["progress"] if run else 0,
        "progress_message": run["progress_message"] if run else None,
        # A code, never the stored text: error_message is exception text
        # for the operator and can quote a path or a reply (HUD-367).
        "error_code": run_error_code(run["status"], run["error_message"]) if run else None,
        "started_at": str(run["started_at"]) if run and run["started_at"] else None,
        "cancel_requested": bool(run["cancel_requested"]) if run else False,
        "generated_at": str(rows[0]["generated_at"]) if rows and rows[0]["generated_at"] else None,
        "domains": [
            {"domain": slug, "label": label, "insights": by_domain[slug]}
            for slug, label in DOMAINS
            if slug in by_domain
        ],
        "gwas_tail": gwas_tail,
        "apoe_hidden": hidden,
        # An upload of theirs is being analyzed and will email them (HUD-302).
        "email_pending": is_email_pending,
    }
    if not is_running and not is_email_pending:
        etag, body_bytes = store_cached_insights(
            conn, user.user_id, apoe_hidden=hidden, run_stamp=run_stamp, payload=payload,
        )
        return render_cached_etag_response(request, etag=etag, body_bytes=body_bytes)
    return private_etag_response(
        request,
        payload,
        scope=("dna_insights", user.user_id, hidden),
    )


def _is_sqlite_conn(conn) -> bool:
    mod = type(conn).__module__
    raw = getattr(conn, "_conn", conn)
    return "sqlite3" in mod or "sqlite3" in type(raw).__module__


def _query_gwas_tail(conn, user_id, *, hidden: bool, cited_traits: set[str]) -> dict[str, int]:
    """Count genome-wide-significant GWAS matches outside cited traits.

    Groups by `(g.trait, g.mapped_trait)` BEFORE applying the cited-trait
    exclusion and APOE text regex so Postgres hashes the 40k+ match rows down
    to a few hundred distinct trait pairs before running regex filters (HUD-546).
    `m.rsid NOT IN HIDDEN_RSIDS` remains per-row in the inner WHERE clause.
    """
    cached = get_cached_gwas_tail(conn, user_id, apoe_hidden=hidden, cited_traits=cited_traits)
    if cached is not None:
        return cached

    from ..services import disclosure as DISC

    inner_params: list = [user_id]
    outer_params: list = []
    rsid_gate = ""
    text_gate = ""
    if hidden:
        rsid_gate = f" AND lower(COALESCE(m.rsid, '')) NOT IN ({', '.join(repr(r) for r in DISC.HIDDEN_RSIDS)})"
        text_gate = f" AND NOT {DISC.text_sql(('sub.trait', 'sub.mapped_trait'))}"

    exclude = ""
    if cited_traits:
        sorted_traits = sorted(cited_traits)
        if _is_sqlite_conn(conn):
            marks = ", ".join("?" for _ in sorted_traits)
            exclude = f" AND COALESCE(NULLIF(sub.mapped_trait, ''), sub.trait) NOT IN ({marks})"
            outer_params.extend(sorted_traits)
        else:
            exclude = " AND COALESCE(NULLIF(sub.mapped_trait, ''), sub.trait) <> ALL(?)"
            outer_params.append(sorted_traits)

    # On Postgres, OFFSET 0 acts as an optimization fence so the outer APOE
    # text_sql regex and cited-trait filter run on the ~400 distinct
    # (trait, mapped_trait) groups instead of being pushed down onto all
    # 40k+ user_allele_matches rows (HUD-546). SQLite omits bare OFFSET.
    fence = "" if _is_sqlite_conn(conn) else "OFFSET 0"
    tail = conn.execute(f"""
        SELECT COALESCE(SUM(sub.cnt), 0) AS n,
               COUNT(DISTINCT COALESCE(NULLIF(sub.mapped_trait, ''), sub.trait)) AS traits
        FROM (
            SELECT g.trait, g.mapped_trait, COUNT(*) AS cnt
            FROM user_allele_matches m
            JOIN gwas_associations g ON g.id = m.source_id
            WHERE m.user_id = ? AND m.source = 'gwas' AND m.copies >= 1 AND g.p_value < 5e-8
              {rsid_gate}
            GROUP BY g.trait, g.mapped_trait
            {fence}
        ) sub
        WHERE 1=1{exclude}{text_gate}
    """, inner_params + outer_params).fetchone()

    result = {
        "associations": int(tail["n"] or 0),
        "traits": int(tail["traits"] or 0),
        "excluded_traits": len(cited_traits),
    }
    store_cached_gwas_tail(conn, user_id, apoe_hidden=hidden, cited_traits=cited_traits, value=result)
    return result


@router.get("/glossary")
def get_glossary(request: Request = None, user: User = Depends(require_auth)):
    """The shared glossary the insights link their terms to."""
    with get_db_context() as conn:
        cached = get_cached_glossary(conn)
        if cached is not None:
            return render_cached_etag_response(
                request, etag=cached.etag, body_bytes=cached.body_bytes,
            )
        try:
            rows = conn.execute("SELECT term, definition FROM glossary ORDER BY term").fetchall()
        except Exception:
            # Never poison _GLOSSARY_CACHE on transient DB failure.
            return private_etag_response(request, {"terms": []}, scope=("dna_glossary",))
        payload = {"terms": [dict(r) for r in rows]}
        etag, body_bytes = store_cached_glossary(conn, payload)
    return render_cached_etag_response(request, etag=etag, body_bytes=body_bytes)


@router.post("/regenerate")
def regenerate_insights(user: User = Depends(require_operator)):
    """Kick a regeneration. 409 if one is already in flight — the channel
    takes one prompt at a time and a second run would queue behind the first."""
    started = start_generation(user.user_id)
    if not started:
        raise HTTPException(409, "A generation is already running")
    return {"success": True, "message": "Generation started"}


@router.post("/cancel")
def cancel_insights(user: User = Depends(require_operator)):
    """Ask the in-flight run to stop.

    It stops at the next chunk boundary rather than instantly: the run is a
    daemon thread and there is no safe way to interrupt it mid-call. Worst
    case is one channel call away. Nothing is written until the end of a
    run, so a cancelled run leaves the previous insights in place.
    """
    stopped = request_cancel(user.user_id)
    return {"cancelling": stopped,
            "message": ("Stopping after the current batch…" if stopped
                        else "Nothing is running")}
