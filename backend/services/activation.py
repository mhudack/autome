"""Activation: the first AI answer that reads two or more of a person's sources.

HUD-22/24. "Answer" and "source" both need exact definitions to be counted:

* A **source** is a category of the person's own data. Each MCP read tool
  belongs to exactly one (TOOL_SOURCES); write tools and meta tools belong to
  none (NOT_COUNTED). run_sql_query is categorized by the tables it names.
  A call counts only when it returned data — an error, an empty list or a
  "nothing found" message reads nothing.
* An **answer** is the group of tool calls one AI response made:
    - in-app runs (services/claude_tenants): every call in one run carries the
      same per-run MCP token, so its jti is the answer — exact;
    - the operator's server session: a 5-minute bucket;
    - external clients (Claude, ChatGPT): the MCP session id, split after 120
      seconds without a call (no session id: the person, same rule).
* **Activation** is the first answer with two or more distinct sources. It is
  stored once on users (activated_at, activation_sources, activation_client),
  fires `activated`, and issues invite codes (HUD-18, stream B's hook).

Recording also powers "Used: sleep, food" under the in-app first question,
and the empty-result messages (HUD-23): a counted read tool that finds
nothing gets a line after its `[]` saying where to add that data, but only
when the person has none in that category; when they do, the line says the
data exists and how to list it (HUD-319).
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

from ..database import get_db_context
from . import funnel

logger = logging.getLogger(__name__)

ANSWER_GAP_S = 120
OPERATOR_BUCKET_S = 300
RETENTION = "24 hours"
PER_RUN_CLIENT_NAME = "Autome assistant (per-run)"
_LEGACY_PER_RUN_CLIENT_NAMES = ("Autome assistant (per-run)",)

# ─── Sources ──────────────────────────────────────────────────────────

_SOURCE_TOOLS: dict[str, list[str]] = {
    # get_biometrics and compare_biometrics span oura/withings/apple_health/blood_pressure;
    # categories_for() resolves the exact source from args (metric/source/domain).
    "oura": ["get_biometrics", "compare_biometrics"],
    "labs": ["get_labs"],
    "food": ["get_nutrition"],
    "workouts": ["get_workouts", "get_exercises", "get_workout_video"],
    "genome": ["lookup_variants", "get_genetic_risk", "get_pgx", "get_dna_insights"],
    "mood": ["get_mood"],
    "journal": ["get_diary", "get_wiki"],
    "supplements": ["get_supplements"],
    "habits": ["get_habits"],
    "medical": ["get_health_profile", "get_medical_documents"],
    "location": ["get_location"],
}

TOOL_SOURCES: dict[str, str] = {t: cat for cat, tools in _SOURCE_TOOLS.items() for t in tools}

# Tools that read nothing of the person's own (meta) or write rather than read.
NOT_COUNTED: dict[str, str] = {
    "get_health_briefing": "meta",
    # The shared food database, and goals that exist (as defaults) for
    # everyone: neither is evidence of the person's own food data.
    "search_foods": "meta",
    "get_food_goals": "meta",
    "log_food": "write",
    "update_food": "write",
    "set_food_goals": "write",
    "log_workout": "write",
    "update_workout": "write",
    "update_workout_sets": "write",
    "manage_planned_workout": "write",
    "add_medical_document": "write",
    "manage_supplement": "write",
    "update_wiki": "write",
    "send_feedback": "write (a support draft, HUD-68)",
    "get_progress_photos": "meta (HUD-404: photos are not an activation source)",
    # GLP-1 tracking (HUD-140): never an activation source, so nothing about
    # it reaches the `activated` event's sources (security G10).
    "get_glp1": "private (HUD-140)",
    "log_glp1": "write",
    # Books, movies and TV list (HUD-392).
    "get_recommendations": "the list Claude fills, not health data (HUD-392)",
    "manage_recommendation": "write",
    # Gratitude journal (HUD-320): private, like GLP-1.
    "get_gratitude": "private (HUD-320)",
    # Categorized dynamically by the tables its SQL names, below.
    "query_sql": "sql",
}

# run_sql_query: table-name prefix → source, most specific first.
SQL_TABLE_SOURCES: list[tuple[str, str]] = [
    ("withings_blood_pressure", "blood_pressure"),
    ("oura_", "oura"), ("withings_", "withings"), ("apple_health_", "apple_health"),
    ("blood_test_", "labs"), ("biomarker", "labs"), ("phenoage", "labs"),
    ("food_", "food"), ("nutrition", "food"),
    ("manual_workout", "workouts"), ("manual_sets", "workouts"), ("strong_", "workouts"),
    ("workout", "workouts"), ("healthkit_workout", "workouts"),
    ("variants", "genome"), ("user_allele_matches", "genome"), ("dna_insights", "genome"),
    ("pgx", "genome"), ("prs_", "genome"), ("genome_", "genome"), ("site_calls", "genome"),
    ("mood_", "mood"), ("state_of_mind", "mood"),
    ("daily_diary", "journal"), ("wiki_", "journal"),
    ("supplement", "supplements"), ("habit", "habits"),
    ("medical_document", "medical"), ("personal_condition", "medical"),
    ("family_history", "medical"), ("health_note", "medical"), ("health_action", "medical"),
    ("location_", "location"), ("visits", "location"), ("saved_places", "location"),
]

SOURCE_LABELS = {
    "oura": "Oura", "withings": "Withings", "apple_health": "Apple Health", "blood_pressure": "blood pressure", "labs": "labs",
    "food": "food log", "workouts": "workouts", "genome": "genome", "mood": "mood",
    "journal": "journal", "supplements": "supplements", "habits": "habits",
    "medical": "health history", "location": "location",
}

# HUD-23: what a counted read tool says when the person has nothing there.
NO_DATA: dict[str, str] = {
    "labs": "No blood test results yet. Upload a lab report PDF at {base}/upload?tab=blood",
    "oura": "No Oura data yet. Connect Oura at {base}/oura",
    "withings": "No weight or body composition data yet. Connect Withings at {base}/scales",
    # Never "permission denied": HealthKit hides a refused read, so an empty
    # result cannot tell refusal from no data.
    "apple_health": "No data from Apple Health yet. Connect it in the iPhone app under Settings, or connect Oura at {base}/oura",
    "blood_pressure": "No blood pressure readings yet. They come from a Withings cuff; connect at {base}/scales",
    "workouts": "No workouts yet. Connect Oura or Apple Health, or log one at {base}/workouts",
    "food": "Nothing in the food log yet. Log a meal at {base}/food",
    "genome": "No genome yet. Upload a VCF, .genome, 23andMe or Ancestry file at {base}/upload",
    "journal": "No journal pages yet. Write today's at {base}/wiki",
    "supplements": "No supplements recorded yet. Add them at {base}/supplements",
    "mood": "No mood check-ins yet. Take one at {base}/mood",
}

# HUD-319: an empty result is not proof the person has nothing there. A
# filtered read (get_prs with a trait, a biomarker by name, one day of
# sleep) can miss while the category is full, and "No genome yet" went to a
# person whose genome was imported and scored. So the no-data line goes out
# only when the person has nothing in the category; otherwise this line
# does, saying the data exists and how to see it.
MATCHED_NOTHING = ("No records matched this request. This person has other records in this category. "
                   "To see them, call this tool again with fewer filters or a wider date range.")
MATCHED_NOTHING_BY_TOOL: dict[str, str] = {
    "get_genetic_risk:prs": (
        "No polygenic score matched these filters. This person has a genome on record. Call get_genetic_risk "
        "with kind='prs', no condition, and panel='all' to list every score. If that is also empty, no scores "
        "have been computed for this genome."
    ),
    "get_genetic_risk:pathogenic": (
        "No reportable ClinVar pathogenic or likely pathogenic variants were returned at this review-star "
        "threshold. This person has a genome on record, and an empty list is NOT a negative result (absence "
        "is not reference; low-confidence sequenced calls are also omitted, and genotyping chips assay only "
        "a small fraction of ClinVar P/LP sites). If you used the default threshold, pass min_review_stars=0 "
        "to include entries without assertion criteria; use lookup_variants(mode='site') (or lookup_variants(mode='wgs') "
        "on WGS for carrier/ACMG SF genes) to verify coverage before treating any site as negative, and never conclude "
        "'no pathogenic variants' from a chip."
    ),
}

# What "has any" means per category: the person's own rows in these tables
# (each in _SQL_OWNED_TABLES, each with a user_id index), one EXISTS apiece,
# read only when a result is empty. Every table a category's tools read is
# here or named, with its reason, in test_activation's exemptions. The
# genome counts variants too, for a genome loaded before genome_sources.
HAS_ANY_TABLES: dict[str, tuple[str, ...]] = {
    "genome": ("genome_sources", "variants"),
    "labs": ("blood_test_reports",),
    "oura": ("oura_daily_sleep", "oura_daily_activity", "oura_daily_readiness", "oura_workouts",
             "oura_sleep_sessions", "oura_heart_rate", "oura_daily_stress", "oura_daily_spo2", "oura_tags"),
    "withings": ("withings_measurements",),
    "apple_health": ("apple_health_daily_totals", "apple_health_samples", "apple_health_sleep_sessions",
                     "apple_health_sleep_segments", "apple_health_heart_rate_hourly"),
    "blood_pressure": ("withings_blood_pressure",),
    "workouts": ("manual_workouts", "oura_workouts", "peloton_workouts", "strong_workouts"),
    "food": ("food_log",),
    "journal": ("daily_diary", "wiki_pages"),
    "supplements": ("supplement_definitions",),
    "mood": ("mood_state_of_mind", "mood_phq9_responses", "mood_gad7_responses",
             "mood_asrm_responses", "mood_shaps_responses"),
}


def has_any(user_id: int, category: str) -> Optional[bool]:
    """Whether the person has any data in a no-data category: True, False,
    or None when it can't be told (the check failed). Scoped to user_id.
    A database error reaches the except below and reads as None, never as
    "has none" (so no helper that swallows errors, like primary_source)."""
    try:
        with get_db_context() as conn:
            tables = HAS_ANY_TABLES.get(category)
            if not tables:
                return None
            sql = "SELECT " + " OR ".join(
                f"EXISTS (SELECT 1 FROM {t} WHERE user_id = %s)" for t in tables) + " AS has"
            row = conn.execute(sql, tuple(user_id for _ in tables)).fetchone()
            if row is None:
                return None
            return bool(row["has"] if hasattr(row, "keys") else row[0])
    except Exception:
        logger.debug("activation: has_any(%s) failed", category, exc_info=True)
        return None


def empty_result_line(user_id: int, tool: str, category: str, args: Optional[dict] = None) -> Optional[str]:
    """The line sent after an empty read: where to add the data when the
    person has none, that it exists and how to list it when they do, and
    nothing when that can't be told (never a wrong "you have none")."""
    line = NO_DATA.get(category)
    if not line:
        return None
    has = has_any(user_id, category)
    if has is False:
        return line.format(base=_public_base())
    if has is True:
        if tool == "get_genetic_risk":
            kind = (args or {}).get("kind")
            if kind:
                hit = MATCHED_NOTHING_BY_TOOL.get(f"{tool}:{kind}")
                if hit:
                    return hit
        return MATCHED_NOTHING_BY_TOOL.get(tool) or MATCHED_NOTHING
    return None

def _public_base() -> str:
    """This deployment's address for the no-data links (staging points at
    staging, not production)."""
    from ..auth.config import auth_config
    return (auth_config.frontend_url or "https://example.com").rstrip("/")


_SQL_TABLE_RE = re.compile(r"\b(?:from|join)\s+([a-zA-Z_][a-zA-Z0-9_\.]*)", re.I)


def sql_sources(query: str) -> list[str]:
    cats: list[str] = []
    for name in _SQL_TABLE_RE.findall(query or ""):
        table = name.split(".")[-1].lower()
        for prefix, cat in SQL_TABLE_SOURCES:
            if table.startswith(prefix):
                if cat not in cats:
                    cats.append(cat)
                break
    return cats


def categories_for(tool: str, args: Optional[dict]) -> list[str]:
    a = args or {}
    if tool == "get_biometrics":
        m = a.get("metric") or "summary"
        src = a.get("source") or "auto"
        if m == "vitals":
            return ["apple_health"]
        if m == "blood_pressure":
            return ["blood_pressure"]
        if m in ("weight", "body_composition"):
            return ["withings"]
        if src == "apple_health":
            return ["apple_health"]
        if src == "withings" and m == "summary":
            return ["withings"]
        return ["oura"]
    if tool == "compare_biometrics":
        return ["withings"] if a.get("domain") == "withings" else ["oura"]
    if tool == "get_exercises":
        return ["workouts"] if a.get("exercise_name") else []
    if tool in TOOL_SOURCES:
        return [TOOL_SOURCES[tool]]
    if tool in ("query_sql", "run_sql_query"):
        if tool == "query_sql" and a.get("action") in ("tables", "describe"):
            return []
        return sql_sources(str(a.get("query") or a.get("sql") or ""))
    return []


# ─── Emptiness ────────────────────────────────────────────────────────

# Keys that describe the request, not the data: a result made only of these
# (and empty collections) found nothing.
_META_KEYS = {
    "days", "period", "start", "end", "start_date", "end_date", "date", "date_range", "since",
    "until", "range", "unit", "units", "timezone", "tz", "query", "filters", "filter", "limit",
    "offset", "status", "source", "user", "email", "message", "note", "notes", "hint", "count",
    "total", "total_count", "n", "metric", "activity", "category", "name", "gene", "rsid",
}
_NOTHING_RE = re.compile(r"^\s*(no |none|nothing|not found|0 results)", re.I)


def _empty(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return v == 0
    if isinstance(v, str):
        return v.strip() == "" or bool(_NOTHING_RE.match(v))
    if isinstance(v, (list, tuple)):
        return all(_empty(x) for x in v)
    if isinstance(v, dict):
        return all(_empty(val) or (k in _META_KEYS and not isinstance(val, (list, dict)))
                   for k, val in v.items())
    return False


def is_error(result: Any) -> bool:
    return isinstance(result, dict) and bool(result.get("error"))


def is_empty(result: Any) -> bool:
    """True when a tool result carries none of the person's data."""
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except (ValueError, TypeError):
            return _empty(result)
    if is_error(result):
        return False
    return _empty(result)


# ─── Clients and answers ──────────────────────────────────────────────

_token_client: dict[str, str] = {}


def _client_from_name(name: str) -> str:
    n = (name or "").lower()
    if "openai" in n or "chatgpt" in n:
        return "chatgpt"
    if "claude" in n or "anthropic" in n:
        return "claude"
    return "other"


def client_for(jti: Optional[str], initialize_name: Optional[str]) -> str:
    """in_app for a per-run token; else from the OAuth client's registered
    name; else from the MCP initialize clientInfo name."""
    if jti:
        if jti not in _token_client:
            try:
                with get_db_context() as conn:
                    row = conn.execute("SELECT client_name FROM mcp_tokens WHERE id = %s", (jti,)).fetchone()
                cname = (row or {}).get("client_name") or ""
            except Exception:
                cname = ""
            if cname == PER_RUN_CLIENT_NAME or cname in _LEGACY_PER_RUN_CLIENT_NAMES:
                _token_client[jti] = "in_app"
            elif cname:
                _token_client[jti] = _client_from_name(cname)
            else:
                _token_client[jti] = ""
        if _token_client[jti]:
            if _token_client[jti] != "other":
                return _token_client[jti]
    return _client_from_name(initialize_name or "")


def _is_operator(user_id: int) -> bool:
    try:
        from .claude_channel import is_operator_user
        return is_operator_user(int(user_id))
    except Exception:
        return False


def answer_key_for(conn, user_id: int, *, jti: Optional[str], client: str,
                   session_id: Optional[str], now: Optional[float] = None) -> tuple[str, Optional[str]]:
    """(answer_key, session_tag) for one tool call."""
    now = now or time.time()
    if client == "in_app" and jti:
        return f"run:{jti}", None
    if _is_operator(user_id):
        return f"op:{user_id}:{int(now // OPERATOR_BUCKET_S)}", None
    tag = f"s:{session_id}" if session_id else f"u:{user_id}"
    row = conn.execute(
        "SELECT answer_key FROM ai_answer_sources WHERE user_id = %s AND session_tag = %s "
        "AND at > now() - make_interval(secs => %s) ORDER BY at DESC LIMIT 1",
        (user_id, tag, ANSWER_GAP_S)).fetchone()
    if row:
        return row["answer_key"], tag
    return f"{tag}:{int(now)}", tag


def _activate(conn, user_id: int, answer_key: str, client: str) -> Optional[list[str]]:
    cats = [r["category"] for r in conn.execute(
        "SELECT DISTINCT category FROM ai_answer_sources WHERE user_id = %s AND answer_key = %s",
        (user_id, answer_key)).fetchall()]
    if len(cats) < 2:
        return None
    cats = sorted(cats)
    row = conn.execute(
        "UPDATE users SET activated_at = now(), activation_sources = %s::jsonb, activation_client = %s "
        "WHERE id = %s AND activated_at IS NULL RETURNING id",
        (json.dumps(cats), client, user_id)).fetchone()
    return cats if row else None


def record_call(user_id: Optional[int], tool: str, args: Optional[dict], result: Any, *,
                jti: Optional[str] = None, session_id: Optional[str] = None,
                initialize_name: Optional[str] = None) -> Optional[str]:
    """Record one MCP tool call. Returns a line to send after the result when
    a counted read tool found nothing (empty_result_line), else None. Never
    raises."""
    if not user_id:
        return None
    user_id = int(user_id)
    try:
        if tool in NOT_COUNTED and str(NOT_COUNTED[tool]).startswith("private"):
            return None
        if tool in NOT_COUNTED and NOT_COUNTED[tool] == "write":
            if not is_error(result):
                if tool == "log_food":
                    funnel.food_logged(user_id, "ai")
                elif tool == "log_workout":
                    funnel.note_active(user_id, "log")
            return None
        cats = categories_for(tool, args)
        funnel.note_active(user_id, "query")
        if not cats or is_error(result):
            return None
        if is_empty(result):
            # SQL results are the caller's own query: an empty one isn't
            # proof the person has no data, and it gets no line at all.
            if tool in ("query_sql", "run_sql_query"):
                return None
            return empty_result_line(user_id, tool, cats[0], args)
        client = client_for(jti, initialize_name)
        activated = None
        with get_db_context() as conn:
            key, tag = answer_key_for(conn, user_id, jti=jti, client=client, session_id=session_id)
            for cat in cats:
                conn.execute(
                    "INSERT INTO ai_answer_sources (user_id, answer_key, session_tag, category, client) "
                    "VALUES (%s, %s, %s, %s, %s)", (user_id, key, tag, cat, client))
            conn.execute(
                f"DELETE FROM ai_answer_sources WHERE user_id = %s AND at < now() - interval '{RETENTION}'",
                (user_id,))
            activated = _activate(conn, user_id, key, client)
            secs = funnel.seconds_since_signup(conn, user_id) if activated else None
            conn.commit()
        if activated:
            funnel.track(user_id, "activated", seconds_since_signup=secs, sources=activated,
                         source_count=len(activated), client=client)
            _issue_invites(user_id)
        return None
    except Exception:
        logger.debug("activation: call not recorded", exc_info=True)
        return None


def _issue_invites(user_id: int) -> None:
    """HUD-18 (stream B) issues three invite codes at activation."""
    try:
        from .invites import issue_for_activation  # type: ignore
    except ImportError:
        return
    try:
        issue_for_activation(user_id)
    except Exception:
        logger.exception("activation: invite issue failed for user %s", user_id)


def sources_since(user_id: int, since: datetime) -> list[str]:
    """Categories this person's AI read since `since` — the "Used: …" line
    under the in-app first question (its run's calls all land after it starts)."""
    with get_db_context() as conn:
        rows = conn.execute(
            "SELECT DISTINCT category FROM ai_answer_sources WHERE user_id = %s AND at >= %s",
            (user_id, since)).fetchall()
    return sorted(r["category"] for r in rows)


def activation_state(conn, user_id: int) -> dict:
    row = conn.execute(
        "SELECT activated_at, activation_sources, activation_client FROM users WHERE id = %s",
        (user_id,)).fetchone() or {}
    at = row.get("activated_at")
    if hasattr(at, "isoformat"):
        at = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).isoformat()
    src = row.get("activation_sources")
    if isinstance(src, str):
        try:
            src = json.loads(src)
        except ValueError:
            src = None
    return {"activated": bool(at), "activated_at": at, "sources": src or [],
            "client": row.get("activation_client")}
