"""Reconcile DNA findings that point in opposite directions (HUD-333).

Two findings on the same biomarker can disagree: one says you absorb too
much iron, a weaker one says your iron runs low. Shown as two separate
insights they read as a contradiction. This module finds those pairs, puts
the person's own lab result beside them, says plainly which finding the lab
agrees with, ranks by evidence quality, and ends with the one measurement
that would settle it.

Deterministic on purpose: no model call, so the web card and the MCP tools
give the same answer from the same rows, and nothing here costs anything or
runs on a timer. It reads only insights the caller already loaded (so the
APOE filter has already been applied) and the caller's own lab rows.

Adding a topic: an entry in TOPICS with the words that put a finding on the
topic, the words that give its direction, the lab markers that bear on it
and the repeat test that would settle it. Direction words are matched in
the title, verdict and summary only; a finding that matches both directions
is ambiguous and left alone.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Optional

STALE_DAYS = 730  # = dna_insights.LAB_STALE_DAYS


def _on_or_after(value: Any, cutoff: "_dt.date") -> bool:
    try:
        return _dt.date.fromisoformat(str(value)[:10]) >= cutoff
    except ValueError:
        return True  # an unreadable date is shown with the date it has, not hidden


TIER_ORDER = {"T1": 0, "T2": 1, "T3": 2}
CONFIDENCE_ORDER = {"established": 0, "likely": 1, "preliminary": 2}
TIER_LABEL = {"T1": "guideline-grade", "T2": "replicated", "T3": "early"}

# direction -> regex over lowercase text. "high" means the finding says more
# of the thing (absorb more, higher level); "low" means less.
TOPICS: list[dict[str, Any]] = [
    {
        "key": "iron",
        "label": "Iron",
        "topic": re.compile(r"\b(iron|ferritin|hemochromatosis|haemochromatosis|hfe|tmprss6|transferrin)\b"),
        "high": re.compile(
            r"(absorb\w*\s+(too\s+much|more|excess\w*)|(too\s+much|excess\w*|extra|more)\s+iron|"
            r"iron\s+(overload|accumulat\w+|loading)|"
            r"(higher|elevated|raised|high)\s+(iron|ferritin)|iron\s+(runs|tends\s+to\s+run|tends\s+to\s+be)\s+high)"),
        "low": re.compile(
            r"(absorb\w*\s+(too\s+little|less|poorly)|poor(ly)?\s+absorb\w*|(low|lower|reduced|less|deficien\w+)\s+(iron|ferritin)|"
            r"iron\s+(deficien\w+|runs\s+low|tends\s+to\s+run\s+low|tends\s+to\s+be\s+low|is\s+low)|"
            r"(low|lower)\s+(iron\s+)?stores)"),
        # Ferritin and transferrin saturation decide the direction. Serum iron
        # swings with the time of day, meals and supplements: it is shown, never
        # used to pick a side.
        "decisive": ["ferritin", "transferrin_saturation"],
        "markers": ["ferritin", "transferrin_saturation", "iron"],
        "caveat": "Ferritin also rises with inflammation, so it is one clue, not a verdict.",
        "next_step": "A repeat iron panel (ferritin, iron and transferrin saturation) would show where your iron stands now.",
    },
    {
        "key": "vitamin_d",
        "label": "Vitamin D",
        "topic": re.compile(r"\bvitamin\s*d\b|\b25-?oh\b"),
        "high": re.compile(r"((higher|elevated|raised|high)\s+(levels?\s+of\s+)?vitamin\s*d(?!\s+(response|receptor|binding|synthesis))|vitamin\s*d\s+(runs|tends\s+to\s+(run|be))\s+high)"),
        "low": re.compile(r"((low|lower|reduced|deficien\w+)\s+(levels?\s+of\s+)?vitamin\s*d(?!\s+(response|receptor|binding|synthesis))|vitamin\s*d\s+(deficien\w+|runs\s+low|tends\s+to\s+(run|be)\s+low))"),
        "decisive": ["vitamin_d"],
        "markers": ["vitamin_d"],
        "caveat": "",
        "next_step": "A repeat vitamin D (25-OH) blood test would show where you stand now.",
    },
    {
        "key": "vitamin_b12",
        "label": "Vitamin B12",
        "topic": re.compile(r"\bb-?12\b|\bcobalamin\b"),
        "high": re.compile(r"((higher|elevated|raised|high)\s+(levels?\s+of\s+)?(vitamin\s*)?(b-?12|cobalamin)|b-?12\s+(runs|tends\s+to\s+(run|be))\s+high)"),
        "low": re.compile(r"((low|lower|reduced|deficien\w+)\s+(levels?\s+of\s+)?(vitamin\s*)?(b-?12|cobalamin)|b-?12\s+(deficien\w+|runs\s+low|tends\s+to\s+(run|be)\s+low))"),
        "decisive": ["vitamin_b12"],
        "markers": ["vitamin_b12"],
        "caveat": "",
        "next_step": "A repeat vitamin B12 blood test would show where you stand now.",
    },
    {
        "key": "ldl",
        "label": "LDL cholesterol",
        # LDL only: "cholesterol" alone would pull in HDL findings.
        "topic": re.compile(r"\b(ldl|non-hdl)\b"),
        "high": re.compile(r"((higher|elevated|raised|high)\s+(ldl|non-hdl)|\b(ldl|non-hdl)(\s+cholesterol)?\s+(runs|tends\s+to\s+(run|be))\s+high)"),
        "low": re.compile(r"((lower|low|reduced)\s+(ldl|non-hdl)|\b(ldl|non-hdl)(\s+cholesterol)?\s+(runs|tends\s+to\s+(run|be))\s+low)"),
        "decisive": ["ldl_cholesterol"],
        "markers": ["ldl_cholesterol"],
        "caveat": "Diet and medication change LDL a lot, so a repeat reflects those as well as your genes.",
        "next_step": "A repeat lipid panel (LDL) would show where you stand now.",
    },
]
SEE_DOCTOR = "A result outside the range is worth raising with your doctor."
CRITICAL_STEP = "This result is flagged critical. Contact your doctor now rather than waiting for a repeat test."
GENE_NOTE = "A genetic tendency doesn't set your level today."
# A sentence with one of these is about the absence of the thing: ignore it.
NEGATION = re.compile(r"\b(no|not|never|without|neither|nor|none|unlikely|normal|low\s+risk|reduced\s+risk|isn't|aren't|doesn't|don't)\b|n't\b")
_TOPIC_BY_KEY = {t["key"]: t for t in TOPICS}


def _text(ins: dict[str, Any]) -> str:
    return " ".join(str(ins.get(k) or "") for k in ("title", "verdict", "summary")).lower()


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+")


def _clean_text(ins: dict[str, Any]) -> str:
    sentences = [x for x in _SENTENCE_SPLIT.split(_text(ins)) if not NEGATION.search(x)]
    return " ".join(sentences)


def _direction_from_clean(text: str, topic: dict[str, Any]) -> Optional[str]:
    if not topic["topic"].search(text):
        return None
    hi = bool(topic["high"].search(text))
    lo = bool(topic["low"].search(text))
    if hi == lo:
        return None
    return "high" if hi else "low"


def finding_direction(ins: dict[str, Any], topic: dict[str, Any]) -> Optional[str]:
    """'high', 'low', or None when the finding isn't on the topic or says both."""
    return _direction_from_clean(_clean_text(ins), topic)


def _strength(ins: dict[str, Any]) -> tuple[int, int]:
    return (TIER_ORDER.get(ins.get("evidence_tier") or "T3", 2),
            CONFIDENCE_ORDER.get(ins.get("confidence") or "preliminary", 2))


def lab_status(row: dict[str, Any]) -> Optional[str]:
    """'low', 'high' or 'in range' for one lab row, from the row's own
    reference range (unit-agnostic), else from its flag."""
    try:
        v = float(row.get("value"))
    except (TypeError, ValueError):
        return None
    lo, hi = row.get("reference_low"), row.get("reference_high")
    try:
        if lo is not None and v < float(lo):
            return "low"
        if hi is not None and v > float(hi):
            return "high"
        if lo is not None or hi is not None:
            return "in range"
    except (TypeError, ValueError):
        pass
    flag = str(row.get("flag") or "").strip().lower()
    if flag in ("l", "low", "ll", "critical low"):
        return "low"
    if flag in ("h", "high", "hh", "critical high"):
        return "high"
    if flag in ("n", "normal", "in range"):
        return "in range"
    return None


def latest_labs(conn, user_id: str, marker_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Latest resolved value per canonical marker for this user. Portable SQL
    (no DISTINCT ON): the MCP tools run it on SQLite in tests."""
    if not marker_ids:
        return {}
    marks = ", ".join("?" for _ in marker_ids)
    rows = conn.execute(f"""
        SELECT res.canonical_id, res.value, res.unit,
               res.reference_low, res.reference_high, res.flag, rep.test_date
        FROM blood_test_results res
        JOIN blood_test_reports rep ON rep.id = res.report_id
        WHERE rep.user_id = ? AND res.unresolved IS NULL AND res.value IS NOT NULL
          AND res.value_comparator IS NULL AND res.canonical_id IN ({marks})
        ORDER BY rep.test_date DESC
    """, [user_id, *marker_ids]).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        out.setdefault(d["canonical_id"], d)
    # Nothing older than the insights pipeline uses (LAB_STALE_DAYS): a
    # three-year-old ferritin is not "your latest".
    cutoff = _dt.date.today() - _dt.timedelta(days=STALE_DAYS)
    return {k: v for k, v in out.items() if _on_or_after(v.get("test_date"), cutoff)}


MARKER_LABEL = {
    "ferritin": "Ferritin", "iron": "Serum iron", "transferrin_saturation": "Transferrin saturation",
    "vitamin_d": "Vitamin D", "vitamin_b12": "Vitamin B12", "ldl_cholesterol": "LDL cholesterol",
}


def _lab_entry(cid: str, row: dict[str, Any], decisive: bool) -> dict[str, Any]:
    flag = str(row.get("flag") or "").lower()
    return {
        # The canonical label, never the name printed on the PDF: that text is
        # untrusted and this goes to a model through the MCP tools.
        "marker": MARKER_LABEL.get(cid, cid),
        "value": row.get("value"),
        "unit": row.get("unit"),
        "reference_low": row.get("reference_low"),
        "reference_high": row.get("reference_high"),
        "date": str(row["test_date"])[:10] if row.get("test_date") else None,
        "status": lab_status(row),
        "critical": "critical" in flag or flag in ("ll", "hh"),
        "decisive": decisive,
    }


def _member(ins: dict[str, Any], direction: str, role: str) -> dict[str, Any]:
    return {
        "insight_id": ins.get("id"),
        "title": ins.get("title"),
        "direction": direction,
        "confidence": ins.get("confidence"),
        "evidence_tier": ins.get("evidence_tier") or "T3",
        "summary": ins.get("summary") or ins.get("verdict"),
        "role": role,  # 'stronger' | 'weaker' | 'equal'
    }


def _explain(label: str, hi: dict, lo: dict, strong: Optional[str], lab: Optional[dict],
             agrees: Optional[str], caveat: str) -> str:
    """Plain text, evidence first. `strong`/`agrees` are 'high'|'low'|None.
    The lab is evidence about today's level, not a ruling on the gene."""
    parts = []
    tier = lambda m: TIER_LABEL.get(m["evidence_tier"], "early")  # noqa: E731
    if strong:
        s, w = (hi, lo) if strong == "high" else (lo, hi)
        parts.append(
            f"The {strong} finding rests on stronger evidence "
            f"({s['confidence']}, {tier(s)}) than the {w['direction']} one "
            f"({w['confidence']}, {tier(w)}).")
    else:
        parts.append("The two findings rest on evidence of similar strength, so neither outranks the other.")
    if lab is None:
        parts.append("There's no recent lab result on file to compare them with.")
    elif lab["status"] == "in range":
        parts.append(f"Your latest {lab['marker']} is in range, which doesn't favor either finding.")
    elif agrees:
        parts.append(f"Your latest {lab['marker']} is {lab['status']}, the same direction as the "
                     f"{agrees} finding. {GENE_NOTE}")
        if strong and agrees != strong:
            parts.append("So your lab lines up with the weaker finding, not the stronger one.")
        if caveat:
            parts.append(caveat)
    return " ".join(parts)


def reconcile(conn, user_id: str, insights: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The reconciliation cards for these insights (already filtered for
    APOE and anything else the caller hides). One card per topic with a
    conflicting pair; a topic with several findings on a side is a card with
    the strongest of each side."""
    # Pre-split negation-filtered text once per insight instead of once per topic,
    # and batch all conflicting topics' lab markers into a single SQL query (HUD-546).
    cleaned = [(ins, _clean_text(ins)) for ins in insights]
    pending: list[tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]] = []
    needed_markers: list[str] = []
    seen_markers: set[str] = set()
    for topic in TOPICS:
        sides: dict[str, list[dict[str, Any]]] = {"high": [], "low": []}
        for ins, text in cleaned:
            d = _direction_from_clean(text, topic)
            if d:
                sides[d].append(ins)
        if not sides["high"] or not sides["low"]:
            continue
        pending.append((topic, sides))
        for m in topic["markers"]:
            if m not in seen_markers:
                seen_markers.add(m)
                needed_markers.append(m)

    if not pending:
        return []

    all_labs = latest_labs(conn, user_id, needed_markers)
    cards: list[dict[str, Any]] = []
    for topic, sides in pending:
        hi_ins = min(sides["high"], key=_strength)
        lo_ins = min(sides["low"], key=_strength)
        sh, sl = _strength(hi_ins), _strength(lo_ins)
        strong = "high" if sh < sl else "low" if sl < sh else None

        entries = [_lab_entry(m, all_labs[m], m in topic["decisive"]) for m in topic["markers"] if m in all_labs]
        decisive = [e for e in entries if e["decisive"]]
        off = {e["status"] for e in decisive if e["status"] in ("low", "high")}
        # The first decisive marker that is out of range, else the first
        # decisive one on file. Markers that disagree among themselves, or
        # none decisive on file, pick no side.
        lab = next((e for e in decisive if e["status"] in ("low", "high")), decisive[0] if decisive else None)
        agrees = next(iter(off)) if len(off) == 1 else None
        if len(off) > 1:
            lab = None

        mh = _member(hi_ins, "high", "equal" if strong is None else "stronger" if strong == "high" else "weaker")
        ml = _member(lo_ins, "low", "equal" if strong is None else "stronger" if strong == "low" else "weaker")
        out_of_range = any(e["status"] in ("low", "high") for e in entries)
        critical = any(e["critical"] for e in entries)
        cards.append({
            "topic": topic["key"],
            "label": topic["label"],
            "findings": [mh, ml] if strong != "low" else [ml, mh],
            "other_finding_ids": sorted(
                {i["id"] for i in sides["high"] + sides["low"]} - {hi_ins["id"], lo_ins["id"]}),
            "labs": entries,
            "lab_agrees_with": (mh if agrees == "high" else ml)["insight_id"] if agrees else None,
            "explanation": _explain(topic["label"], mh, ml, strong, lab, agrees, topic["caveat"]),
            "next_step": CRITICAL_STEP if critical else topic["next_step"],
            "see_clinician": SEE_DOCTOR if out_of_range and not critical else None,
        })
    return cards


def member_ids(cards: list[dict[str, Any]]) -> set:
    """Every insight id a card shows, for hiding the separate rows."""
    ids: set = set()
    for c in cards:
        ids.update(f["insight_id"] for f in c["findings"])
    return ids
