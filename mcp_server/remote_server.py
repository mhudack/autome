#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "mcp[cli]>=1.0.0",
#     "httpx>=0.27.0",
# ]
# ///
"""
MCP Server for Autome (v2) - Remote API Client.

This standalone script proxies the 42 domain-oriented Autome MCP v2 tools
to your Autome instance's /api/mcp endpoint using your personal API token.

Setup:
1. Get your API token from your Autome instance (Settings > API Tokens)
2. Set the AUTOME_URL and AUTOME_TOKEN environment variables
3. Add to your Claude Desktop or Claude Code MCP config
"""

from __future__ import annotations

import json
import os
from typing import Any, Optional

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

# Configuration
API_BASE = os.getenv("AUTOME_URL", "http://localhost:8000")
API_TOKEN = os.getenv("AUTOME_TOKEN", "")

MCP_INSTRUCTIONS = (
    "Autome MCP v2 server — 42 domain-oriented tools across biometrics, "
    "nutrition, workouts, genetics, labs, supplements, wellness, journal/wiki, and read-only SQL.\n"
    "Conventions:\n"
    "- Dates are always YYYY-MM-DD (parameter names: date, start_date, end_date); lookback windows use days (integer).\n"
    "- Use detail='summary' for aggregates/trends, 'standard' (default) for clean records, 'full' for raw payloads/timeseries.\n"
    "- For broad health questions, start with get_health_briefing or get_health_profile.\n"
    "- Write tools mutate the user's health record; only call them when the user asks, and never invent values.\n"
    "- On partial updates (update_food, update_workout, update_workout_sets, manage_supplement, manage_recommendation), "
    "omit untouched fields and pass explicit null only to clear a field.\n"
    "- Respect APOE disclosure gating: if APOE is hidden/withheld, never infer APOE status from nearby variants."
)

mcp = FastMCP("Autome", instructions=MCP_INSTRUCTIONS)

_client: Optional[httpx.Client] = None
_UNSET: Any = object()

_READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
_WRITE_ADD = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)
_WRITE_IDEMPOTENT = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
_WRITE_DESTRUCTIVE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
)


def get_client() -> httpx.Client:
    """Get configured HTTP client."""
    global _client
    if _client is None:
        if not API_TOKEN:
            raise ValueError(
                "AUTOME_TOKEN environment variable is required. Generate one in Settings > API Tokens."
            )
        _client = httpx.Client(
            base_url=API_BASE,
            headers={"Authorization": f"Bearer {API_TOKEN}"},
            timeout=30.0,
        )
    return _client


def _drop_none(**kwargs: Any) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if v is not None}


def _drop_unset(**kwargs: Any) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if v is not _UNSET}


def call_remote_tool(tool_name: str, **kwargs: Any) -> str:
    """Call a tool on the remote MCP endpoint."""
    client = get_client()
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": kwargs},
    }
    response = client.post("/api/mcp", json=request)
    response.raise_for_status()
    result = response.json()

    if "error" in result:
        return f"Error: {result['error'].get('message', 'Unknown error')}"

    content = result.get("result", {}).get("content", [])
    if content:
        return content[0].get("text", "")
    return json.dumps(result.get("result", {}))


def call_remote_tool_content(tool_name: str, *, _timeout: Optional[float] = None, **kwargs: Any):
    """Like call_remote_tool, preserving full MCP content arrays (text + images)."""
    client = get_client()
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": kwargs},
    }
    response = client.post("/api/mcp", json=request, **({"timeout": _timeout} if _timeout is not None else {}))
    response.raise_for_status()
    result = response.json()

    if "error" in result:
        return f"Error: {result['error'].get('message', 'Unknown error')}"

    content = result.get("result", {}).get("content", [])
    if not any(c.get("type") == "image" for c in content):
        if content:
            return content[0].get("text", "")
        return json.dumps(result.get("result", {}))

    from mcp.types import ImageContent, TextContent

    out: list[Any] = []
    for c in content:
        if c.get("type") == "text":
            out.append(TextContent(type="text", text=c.get("text", "")))
        elif c.get("type") == "image":
            out.append(
                ImageContent(
                    type="image",
                    data=c.get("data", ""),
                    mimeType=c.get("mimeType", "application/octet-stream"),
                )
            )
    return out


# =============================================================================
# PROFILE & BRIEFING
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def get_health_briefing(include_stats: bool = False, include_correlations: bool = False) -> str:
    """High-level overview of the user's health record, available data sources, and optional correlations."""
    return call_remote_tool(
        "get_health_briefing",
        include_stats=include_stats,
        include_correlations=include_correlations,
    )


@mcp.tool(annotations=_READ_ONLY)
def get_health_profile(
    sections: Optional[list[str]] = None,
    note_type: Optional[str] = None,
    action_status: Optional[str] = None,
) -> str:
    """Read structured personal health history: conditions, family history, questionnaire, notes, and actions."""
    return call_remote_tool(
        "get_health_profile",
        **_drop_none(sections=sections, note_type=note_type, action_status=action_status),
    )


# =============================================================================
# BIOMETRICS
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def get_biometrics(
    metric: str = "summary",
    source: str = "auto",
    date: Optional[str] = None,
    days: Optional[int] = None,
    detail: str = "standard",
    trend_metric: Optional[str] = None,
    tag_type: Optional[str] = None,
    main_sleep_only: bool = True,
    period: str = "month",
    periods_back: int = 1,
) -> str:
    """Read wearable, scale, and blood-pressure biometrics across Oura, Withings, and Apple Health."""
    return call_remote_tool(
        "get_biometrics",
        metric=metric,
        source=source,
        detail=detail,
        main_sleep_only=main_sleep_only,
        period=period,
        periods_back=periods_back,
        **_drop_none(
            date=date,
            days=days,
            trend_metric=trend_metric,
            tag_type=tag_type,
        ),
    )


@mcp.tool(annotations=_READ_ONLY)
def compare_biometrics(
    start_date_a: str,
    end_date_a: str,
    start_date_b: str,
    end_date_b: str,
    domain: str = "oura",
) -> str:
    """Compare Oura or Withings metrics between two date ranges."""
    return call_remote_tool(
        "compare_biometrics",
        domain=domain,
        start_date_a=start_date_a,
        end_date_a=end_date_a,
        start_date_b=start_date_b,
        end_date_b=end_date_b,
    )


# =============================================================================
# NUTRITION
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def get_nutrition(
    view: str = "summary",
    date: Optional[str] = None,
    days: Optional[int] = None,
    limit: Optional[int] = None,
) -> str:
    """Read nutrition logs, daily macro summary, calorie balance, caffeine, alcohol, trends, or recent foods."""
    return call_remote_tool(
        "get_nutrition",
        view=view,
        **_drop_none(date=date, days=days, limit=limit),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_food_goals(date: Optional[str] = None) -> str:
    """Read the user's daily calorie, macro, fiber, deficit mode, and weekly alcohol goals."""
    return call_remote_tool("get_food_goals", **_drop_none(date=date))


@mcp.tool(annotations=_READ_ONLY)
def search_foods(query: str) -> str:
    """Search the food database (USDA, Open Food Facts, personal history) for nutrition per serving."""
    return call_remote_tool("search_foods", query=query)


@mcp.tool(annotations=_WRITE_ADD)
def log_food(
    food_name: str,
    meal: str,
    calories: Optional[float] = None,
    protein: Optional[float] = None,
    carbs: Optional[float] = None,
    fat: Optional[float] = None,
    fiber: Optional[float] = None,
    caffeine: Optional[float] = None,
    alcohol_drinks: Optional[float] = None,
    servings: float = 1.0,
    date: Optional[str] = None,
    time: Optional[str] = None,
) -> str:
    """Log a food or drink entry to the user's daily food log."""
    return call_remote_tool(
        "log_food",
        food_name=food_name,
        meal=meal,
        servings=servings,
        **_drop_none(
            calories=calories,
            protein=protein,
            carbs=carbs,
            fat=fat,
            fiber=fiber,
            caffeine=caffeine,
            alcohol_drinks=alcohol_drinks,
            date=date,
            time=time,
        ),
    )


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def update_food(
    entry_id: int,
    food_name: Optional[str] = _UNSET,
    meal: Optional[str] = _UNSET,
    servings: Optional[float] = _UNSET,
    calories: Optional[float] = _UNSET,
    protein: Optional[float] = _UNSET,
    carbs: Optional[float] = _UNSET,
    fat: Optional[float] = _UNSET,
    fiber: Optional[float] = _UNSET,
    caffeine: Optional[float] = _UNSET,
    alcohol_drinks: Optional[float] = _UNSET,
    date: Optional[str] = _UNSET,
    time: Optional[str] = _UNSET,
) -> str:
    """Update fields on an existing food log entry (omitted fields stay unchanged; null clears nullable fields)."""
    return call_remote_tool(
        "update_food",
        entry_id=entry_id,
        **_drop_unset(
            food_name=food_name,
            meal=meal,
            servings=servings,
            calories=calories,
            protein=protein,
            carbs=carbs,
            fat=fat,
            fiber=fiber,
            caffeine=caffeine,
            alcohol_drinks=alcohol_drinks,
            date=date,
            time=time,
        ),
    )


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def set_food_goals(
    calorie_goal: Optional[int] = None,
    protein_pct: Optional[float] = None,
    carbs_pct: Optional[float] = None,
    fat_pct: Optional[float] = None,
    protein_g: Optional[float] = None,
    carbs_g: Optional[float] = None,
    fat_g: Optional[float] = None,
    fiber_goal: Optional[int] = None,
    goal_mode: Optional[str] = None,
    calorie_deficit: Optional[int] = None,
    alcohol_weekly_goal: Optional[float] = None,
    food_region: Optional[str] = None,
) -> str:
    """Update the user's daily calorie, macro, fiber, deficit mode, or weekly alcohol goals."""
    return call_remote_tool(
        "set_food_goals",
        **_drop_none(
            calorie_goal=calorie_goal,
            protein_pct=protein_pct,
            carbs_pct=carbs_pct,
            fat_pct=fat_pct,
            protein_g=protein_g,
            carbs_g=carbs_g,
            fat_g=fat_g,
            fiber_goal=fiber_goal,
            goal_mode=goal_mode,
            calorie_deficit=calorie_deficit,
            alcohol_weekly_goal=alcohol_weekly_goal,
            food_region=food_region,
        ),
    )


# =============================================================================
# WORKOUTS
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def get_workouts(
    workout_id: Optional[str] = None,
    source: Optional[str] = None,
    activity_type: Optional[str] = None,
    days: Optional[int] = None,
    limit: Optional[int] = None,
    detail: str = "standard",
) -> str:
    """Read workouts across Peloton, Apple Health, Strong, Oura, and manual logs; pass workout_id + source for full detail (sets/videos, or Peloton performance graphs, HR, Zone 2 & matches)."""
    return call_remote_tool(
        "get_workouts",
        detail=detail,
        **_drop_none(
            workout_id=workout_id,
            source=source,
            activity_type=activity_type,
            days=days,
            limit=limit,
        ),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_workout_video(
    video_id: str,
    frames: int = 6,
    start_seconds: Optional[float] = None,
    end_seconds: Optional[float] = None,
):
    """Inspect a workout video by video_id: returns metadata, short-lived signed playback URL, and sampled JPEG keyframes as inline images."""
    return call_remote_tool_content(
        "get_workout_video",
        _timeout=60.0,
        video_id=video_id,
        frames=frames,
        **_drop_none(start_seconds=start_seconds, end_seconds=end_seconds),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_exercises(
    exercise_name: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 50,
) -> str:
    """Search the exercise catalog or fetch historical sets, 1RM progression, and Peloton/Oura discipline history."""
    return call_remote_tool(
        "get_exercises",
        limit=limit,
        **_drop_none(exercise_name=exercise_name, query=query),
    )


@mcp.tool(annotations=_WRITE_ADD)
def log_workout(
    name: str,
    exercises: Optional[list[dict[str, Any]]] = None,
    date: Optional[str] = None,
    start_time: Optional[str] = None,
    duration_minutes: Optional[float] = None,
    notes: Optional[str] = None,
    new_exercise: bool = False,
) -> str:
    """Log a completed workout with exercises and sets (set_type: working|warmup)."""
    return call_remote_tool(
        "log_workout",
        name=name,
        new_exercise=new_exercise,
        **_drop_none(
            exercises=exercises,
            date=date,
            start_time=start_time,
            duration_minutes=duration_minutes,
            notes=notes,
        ),
    )


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def update_workout(
    workout_id: int,
    name: Optional[str] = _UNSET,
    date: Optional[str] = _UNSET,
    start_time: Optional[str] = _UNSET,
    duration_minutes: Optional[float] = _UNSET,
    notes: Optional[str] = _UNSET,
) -> str:
    """Update metadata on an existing manual workout (omitted fields stay unchanged; null clears nullable fields)."""
    return call_remote_tool(
        "update_workout",
        workout_id=workout_id,
        **_drop_unset(
            name=name,
            date=date,
            start_time=start_time,
            duration_minutes=duration_minutes,
            notes=notes,
        ),
    )


@mcp.tool(annotations=_WRITE_DESTRUCTIVE)
def update_workout_sets(
    action: str,
    workout_id: Optional[int] = _UNSET,
    set_id: Optional[int] = _UNSET,
    exercise_name: Optional[str] = _UNSET,
    sets: Optional[list[dict[str, Any]]] = _UNSET,
    weight_kg: Optional[float] = _UNSET,
    reps: Optional[int] = _UNSET,
    rpe: Optional[float] = _UNSET,
    set_type: Optional[str] = _UNSET,
    duration_seconds: Optional[int] = _UNSET,
    distance_meters: Optional[float] = _UNSET,
    notes: Optional[str] = _UNSET,
    new_exercise: bool = _UNSET,
    completed: Optional[bool] = _UNSET,
) -> str:
    """WRITES to the health record: add, update, or delete individual sets on a workout (never invent values; convert pounds to kg)."""
    return call_remote_tool(
        "update_workout_sets",
        action=action,
        **_drop_unset(
            workout_id=workout_id,
            set_id=set_id,
            exercise_name=exercise_name,
            sets=sets,
            weight_kg=weight_kg,
            reps=reps,
            rpe=rpe,
            set_type=set_type,
            duration_seconds=duration_seconds,
            distance_meters=distance_meters,
            notes=notes,
            new_exercise=new_exercise,
            completed=completed,
        ),
    )


@mcp.tool(annotations=_WRITE_DESTRUCTIVE)
def manage_planned_workout(
    action: str,
    workout_id: Optional[int] = None,
    name: Optional[str] = None,
    exercises: Optional[list[dict[str, Any]]] = None,
    date: Optional[str] = None,
    notes: Optional[str] = None,
) -> str:
    """Create, replace, or delete a planned (upcoming, uncompleted) workout — a plan, not a record of training; call only when the user asks."""
    return call_remote_tool(
        "manage_planned_workout",
        action=action,
        **_drop_none(
            workout_id=workout_id,
            name=name,
            exercises=exercises,
            date=date,
            notes=notes,
        ),
    )


# =============================================================================
# GENETICS
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def lookup_variants(
    mode: str = "rsid",
    rsid: Optional[str] = None,
    chrom: Optional[str] = None,
    pos: Optional[int] = None,
    ref: Optional[str] = None,
    alt: Optional[str] = None,
    query: Optional[str] = None,
    carried_only: bool = True,
    sort: str = "p_value",
    min_magnitude: float = 3.0,
    limit: int = 20,
) -> str:
    """Inspect individual genetic variants, site-level sequencing coverage/hom-ref status, GWAS traits, high-magnitude SNPedia variants, WGS analyses, or research-only AlphaGenome AVI scores."""
    return call_remote_tool(
        "lookup_variants",
        mode=mode,
        carried_only=carried_only,
        sort=sort,
        min_magnitude=min_magnitude,
        limit=limit,
        **_drop_none(rsid=rsid, chrom=chrom, pos=pos, ref=ref, alt=alt, query=query),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_genetic_risk(
    kind: str,
    condition: Optional[str] = None,
    panel: str = "screening,clinical",
    include_superseded: bool = False,
    extremes_only: bool = False,
    min_review_stars: int = 1,
    limit: int = 50,
    detail: str = "standard",
) -> str:
    """Read clinical/polygenic genetic risk: ClinVar pathogenic, PRS, APOE status, absolute risk, prior phenotype, or PCA ancestry."""
    return call_remote_tool(
        "get_genetic_risk",
        kind=kind,
        panel=panel,
        include_superseded=include_superseded,
        extremes_only=extremes_only,
        min_review_stars=min_review_stars,
        limit=limit,
        detail=detail,
        **_drop_none(condition=condition),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_pgx(
    gene: Optional[str] = None,
    drug: Optional[str] = None,
    view: str = "profile",
    limit: int = 50,
) -> str:
    """Read pharmacogenomic (PGx) star-allele diplotypes/metabolizer phenotypes and PharmGKB drug interactions."""
    return call_remote_tool(
        "get_pgx",
        view=view,
        limit=limit,
        **_drop_none(gene=gene, drug=drug),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_dna_insights(
    query: Optional[str] = None,
    domain: Optional[str] = None,
    confidence: Optional[str] = None,
    evidence_tier: Optional[str] = None,
    actionable_only: bool = False,
    gene: Optional[str] = None,
    view: str = "full",
    limit: int = 50,
) -> str:
    """Read or search synthesized personal DNA insights with live lab overlays and reconciled contradictory pairs, or pass view='brief' for a compact executive summary."""
    return call_remote_tool(
        "get_dna_insights",
        actionable_only=actionable_only,
        view=view,
        limit=limit,
        **_drop_none(
            query=query,
            domain=domain,
            confidence=confidence,
            evidence_tier=evidence_tier,
            gene=gene,
        ),
    )


# =============================================================================
# LABS & MEDICAL DOCUMENTS
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def get_labs(
    view: str = "latest",
    date: Optional[str] = None,
    biomarker: Optional[str] = None,
    category: Optional[str] = None,
    flag: Optional[str] = None,
    limit: int = 100,
) -> str:
    """Read blood test panels, flagged out-of-range markers, biomarker lists, or longitudinal trends."""
    return call_remote_tool(
        "get_labs",
        view=view,
        limit=limit,
        **_drop_none(date=date, biomarker=biomarker, category=category, flag=flag),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_medical_documents(
    document_id: Optional[int] = None,
    category: Optional[str] = None,
    limit: int = 50,
) -> str:
    """List stored medical documents/notes or fetch one document's full text by document_id."""
    return call_remote_tool(
        "get_medical_documents",
        limit=limit,
        **_drop_none(document_id=document_id, category=category),
    )


@mcp.tool(annotations=_WRITE_ADD)
def add_medical_document(
    title: str,
    body: Optional[str] = None,
    pdf_base64: Optional[str] = None,
    date: Optional[str] = None,
    category: Optional[str] = None,
    source: Optional[str] = None,
) -> str:
    """Save a new medical note (body) or PDF document (pdf_base64) to the user's medical records."""
    return call_remote_tool(
        "add_medical_document",
        title=title,
        **_drop_none(body=body, pdf_base64=pdf_base64, date=date, category=category, source=source),
    )


# =============================================================================
# SUPPLEMENTS
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def get_supplements(status: str = "current") -> str:
    """Read the user's supplements/medications stack with full dosing history or summary."""
    return call_remote_tool("get_supplements", status=status)


@mcp.tool(annotations=_WRITE_DESTRUCTIVE)
def manage_supplement(
    action: str,
    supplement_id: Optional[int] = _UNSET,
    name: Optional[str] = _UNSET,
    dose_amount: Optional[float] = _UNSET,
    dose_unit: Optional[str] = _UNSET,
    timing: Optional[str] = _UNSET,
    evening_amount: Optional[float] = _UNSET,
    form: Optional[str] = _UNSET,
    frequency: Optional[str] = _UNSET,
    brand: Optional[str] = _UNSET,
    category: Optional[str] = _UNSET,
    date: Optional[str] = _UNSET,
    start_date: Optional[str] = _UNSET,
    end_date: Optional[str] = _UNSET,
    notes: Optional[str] = _UNSET,
) -> str:
    """Add, update dose/details, pause, resume, stop, or delete a supplement in the user's stack."""
    return call_remote_tool(
        "manage_supplement",
        action=action,
        **_drop_unset(
            supplement_id=supplement_id,
            name=name,
            dose_amount=dose_amount,
            dose_unit=dose_unit,
            timing=timing,
            evening_amount=evening_amount,
            form=form,
            frequency=frequency,
            brand=brand,
            category=category,
            date=date,
            start_date=start_date,
            end_date=end_date,
            notes=notes,
        ),
    )


# =============================================================================
# WELLNESS (HABITS, MOOD, GLP-1, GRATITUDE)
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def get_habits(
    view: str = "list",
    habit_id: Optional[int] = None,
    days: int = 30,
    include_archived: bool = False,
) -> str:
    """Read habit definitions, streaks/completion summary, or daily completion logs."""
    return call_remote_tool(
        "get_habits",
        view=view,
        days=days,
        include_archived=include_archived,
        **_drop_none(habit_id=habit_id),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_mood(view: str = "summary", days: Optional[int] = None) -> str:
    """Read mood check-in summary or daily mood history (PHQ/GAD/check-ins)."""
    return call_remote_tool("get_mood", view=view, **_drop_none(days=days))


@mcp.tool(annotations=_READ_ONLY)
def get_glp1(start_date: Optional[str] = None, end_date: Optional[str] = None) -> str:
    """Read the user's private GLP-1 medication regimens, logged doses, and side-effect symptoms."""
    return call_remote_tool("get_glp1", **_drop_none(start_date=start_date, end_date=end_date))


@mcp.tool(annotations=_WRITE_ADD)
def log_glp1(
    kind: str,
    regimen_id: Optional[int] = None,
    status: str = "taken",
    taken_at: Optional[str] = None,
    tz: Optional[str] = None,
    date: Optional[str] = None,
    site: Optional[str] = None,
    note: Optional[str] = None,
    client_id: Optional[str] = None,
    symptom: Optional[str] = None,
    severity: Optional[int] = None,
) -> str:
    """Log a GLP-1 medication dose (kind='dose') or side-effect symptom (kind='symptom'). Record only what the user tells you."""
    return call_remote_tool(
        "log_glp1",
        kind=kind,
        status=status,
        **_drop_none(
            regimen_id=regimen_id,
            taken_at=taken_at,
            tz=tz,
            date=date,
            site=site,
            note=note,
            client_id=client_id,
            symptom=symptom,
            severity=severity,
        ),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_gratitude(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    days: Optional[int] = None,
) -> str:
    """Read the user's private gratitude journal entries."""
    return call_remote_tool(
        "get_gratitude",
        **_drop_none(start_date=start_date, end_date=end_date, days=days),
    )


# =============================================================================
# JOURNAL, WIKI, PHOTOS, RECOMMENDATIONS, LOCATION
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def get_diary(
    date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    days: Optional[int] = None,
    detail: str = "standard",
    include_images: Optional[bool] = None,
):
    """Read daily diary summary for a single date (includes images by default) or diary entries across a date range (text-only by default)."""
    return call_remote_tool_content(
        "get_diary",
        detail=detail,
        **_drop_none(
            date=date,
            start_date=start_date,
            end_date=end_date,
            days=days,
            include_images=include_images,
        ),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_wiki(
    action: str = "get",
    title: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 30,
    include_images: Optional[bool] = None,
):
    """Read, list, search, or inspect backlinks in the personal wiki / daily notes graph."""
    return call_remote_tool_content(
        "get_wiki",
        action=action,
        limit=limit,
        **_drop_none(title=title, query=query, include_images=include_images),
    )


@mcp.tool(annotations=_WRITE_ADD)
def update_wiki(
    action: str,
    title: Optional[str] = None,
    blocks: Optional[list[Any]] = None,
    parent_block_id: Optional[int] = None,
    position: Optional[str] = "end",
    time: Optional[str] = None,
    block_id: Optional[int] = None,
    content: Optional[str] = None,
) -> str:
    """Write to the personal wiki or its AI-notes margin."""
    return call_remote_tool(
        "update_wiki",
        action=action,
        **_drop_none(
            title=title,
            blocks=blocks,
            parent_block_id=parent_block_id,
            position=position,
            time=time,
            block_id=block_id,
            content=content,
        ),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_progress_photos(
    ids: Optional[list[int]] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 50,
):
    """List body progress photo metadata by date range, or fetch specific photos as inline images by ids."""
    return call_remote_tool_content(
        "get_progress_photos",
        limit=limit,
        **_drop_none(ids=ids, start_date=start_date, end_date=end_date),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_recommendations(
    media_type: Optional[str] = None,
    status: Optional[str] = None,
    limit: Optional[int] = None,
):
    """List the user's saved book, movie, and TV recommendations."""
    return call_remote_tool_content(
        "get_recommendations",
        **_drop_none(media_type=media_type, status=status, limit=limit),
    )


@mcp.tool(annotations=_WRITE_DESTRUCTIVE)
def manage_recommendation(
    action: str,
    id: Optional[int] = _UNSET,
    media_type: Optional[str] = _UNSET,
    title: Optional[str] = _UNSET,
    creator: Optional[str] = _UNSET,
    year: Optional[int] = _UNSET,
    why: Optional[str] = _UNSET,
    where_to_watch: Optional[str] = _UNSET,
    recommended_by: Optional[str] = _UNSET,
    status: Optional[str] = _UNSET,
    rating: Optional[str] = _UNSET,
    notes: Optional[str] = _UNSET,
):
    """Add, update, or delete an entry on the user's books/movies/TV recommendations list."""
    return call_remote_tool_content(
        "manage_recommendation",
        action=action,
        **_drop_unset(
            id=id,
            media_type=media_type,
            title=title,
            creator=creator,
            year=year,
            why=why,
            where_to_watch=where_to_watch,
            recommended_by=recommended_by,
            status=status,
            rating=rating,
            notes=notes,
        ),
    )


@mcp.tool(annotations=_READ_ONLY)
def get_location(
    granularity: str = "day",
    date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: Optional[int] = None,
) -> str:
    """Read personal location timeline: a single day's places, clustered visits, or raw GPS fixes."""
    return call_remote_tool(
        "get_location",
        granularity=granularity,
        **_drop_none(date=date, start_date=start_date, end_date=end_date, limit=limit),
    )


# =============================================================================
# META (SQL, FEEDBACK, TEAM GOALS)
# =============================================================================


@mcp.tool(annotations=_READ_ONLY)
def query_sql(
    action: str = "query",
    sql: Optional[str] = None,
    table: Optional[str] = None,
) -> str:
    """Explore the health database schema or run a read-only SQL SELECT query scoped under RLS."""
    return call_remote_tool(
        "query_sql",
        action=action,
        **_drop_none(sql=sql, table=table),
    )


@mcp.tool(annotations=_WRITE_ADD)
def send_feedback(
    message: str,
    kind: str = "problem",
    record_table: Optional[str] = None,
    record_id: Optional[int] = None,
) -> str:
    """Save a support or feedback draft for the user to review in the app (does not send automatically)."""
    return call_remote_tool(
        "send_feedback",
        message=message,
        kind=kind,
        **_drop_none(record_table=record_table, record_id=record_id),
    )


if __name__ == "__main__":
    mcp.run()
