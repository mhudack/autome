"""A one-page summary to take to the doctor (HUD-40).

Facts from the signed-in person's own rows, assembled for one printable
page: flagged lab results with their recent values, medication notes,
allergies and supplements, PharmCAT drug-gene calls with their evidence
levels, and recent sleep and activity averages with the period stated.
Nothing here interprets a result. The "To discuss" lines restate facts
already on the page ("Ferritin: flagged low, Aug 14, 2026."), built from the
fixed templates below and nothing else.

Every query filters on the person (`user_id = ?`). APOE follows the
person's preference (HUD-66) through `services.disclosure`: PharmCAT
reports no APOE gene, but its rows still pass through `drop_apoe`, and a
lab result whose name is about APOE is left out of the table and the
counts unless the person chose to see it.

PharmCAT rows are shown with the same display rules as the
Pharmacogenomics page (`services.pgx_display`, HUD-112): a single-variant
gene's genotype where the phenotype would be, and a chip's positive
RYR1/CACNA1S call marked "Array genotype · not clinically confirmed".

The loaders use `?` placeholders and portable SQL (no DISTINCT ON, no
LATERAL), so the same code runs on the app's Postgres connection and on the
SQLite fixture in test_doctor_summary.py.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

from . import disclosure as DISC

logger = logging.getLogger(__name__)

LAB_ROWS = 15             # flagged markers listed; critical ones are never cut
LAB_POINTS = 3            # values per marker, newest first
BASELINE_POINTS = 2       # latest + 1 prior value for key in-range baseline markers
ACTIVITY_DAYS = 30        # the sleep / activity window
BP_RECENT_DAYS = 30       # preferred blood pressure window
BP_FALLBACK_DAYS = 90     # wider window when no BP sitting in the last 30 days
BP_RECENT_SITTINGS = 5    # recent sittings listed on the sheet
IMAGING_ROWS = 8          # latest imaging studies listed
GENETICS_ROWS = 8         # top genetic-lab comparisons listed
NOTE_CHARS = 160          # a note's text, clipped
IMPRESSION_CHARS = 240    # an imaging impression's text, clipped

# Curated key cardiometabolic, organ, and endocrine baseline markers shown
# even when their latest value is in range (if not already in `flagged`).
# Matched by lowercased trend biomarker_name from `blood_tests.load_trends`;
# unresolved rows (stored as printed) are skipped below before matching.
BASELINE_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Apolipoprotein B", ("apolipoprotein b", "apob", "apo b")),
    ("LDL Cholesterol", ("ldl cholesterol", "ldl-c", "ldl")),
    ("HDL Cholesterol", ("hdl cholesterol", "hdl-c", "hdl")),
    ("Triglycerides", ("triglycerides",)),
    ("Lipoprotein(a)", ("lipoprotein(a)", "lipoprotein (a)", "lp(a)")),
    ("Lipoprotein(a) mass", ("lipoprotein(a) mass",)),
    ("HbA1c", ("hba1c", "hemoglobin a1c", "haemoglobin a1c")),
    ("Glucose", ("glucose", "fasting glucose")),
    ("Insulin", ("insulin", "fasting insulin")),
    ("hs-CRP", ("hs-crp", "high-sensitivity crp")),
    ("CRP", ("c-reactive protein", "crp")),
    ("eGFR", ("egfr",)),
    ("Creatinine", ("creatinine",)),
    ("ALT", ("alt", "alanine aminotransferase")),
    ("TSH", ("tsh", "thyroid stimulating hormone")),
    ("Ferritin", ("ferritin",)),
    ("Hemoglobin", ("hemoglobin", "haemoglobin")),
    ("Vitamin D", ("vitamin d", "25-oh vitamin d", "25-hydroxyvitamin d")),
    ("Vitamin B12", ("vitamin b12",)),
    ("Vitamin B12 (Active)", ("vitamin b12 (active)", "active b12")),
    ("Homocysteine", ("homocysteine",)),
    ("Testosterone", ("testosterone", "total testosterone")),
)
_BASELINE_RANK: dict[str, int] = {
    alias: idx
    for idx, (_label, aliases) in enumerate(BASELINE_MARKERS)
    for alias in aliases
}

# PharmCAT guidance levels that are a guideline's own recommendation
# strength. "No recommendation" and FDA/DPWG "Unspecified" rows name a drug
# without a level, so they are counted, not listed.
GUIDANCE_LEVELS = ("Strong", "Moderate", "Optional")

# ── The only sentences this module writes ────────────────────────────────────
# test_doctor_summary.py checks these for advice and diagnosis words. Each
# restates a fact already printed on the page.
Q_LAB = "{marker}: flagged {direction}, {date}."
Q_LAB_GROUP = "{n} markers flagged on {date} (below)."
Q_LAB_CRITICAL = "{marker}: marked critical by the lab, {date}."
Q_DRUG = "{drug} (in medication notes): {source} {level} guideline for {gene_results}."
Q_DRUG_UNCONFIRMED = "The {gene} result is an array genotype, not clinically confirmed."
GENOTYPE_UNCONFIRMED = "genotype not confirmed by read depth"
TEMPLATES = (Q_LAB, Q_LAB_GROUP, Q_LAB_CRITICAL, Q_DRUG, Q_DRUG_UNCONFIRMED, GENOTYPE_UNCONFIRMED)

FLAG_WORD = {"H": "high", "L": "low", "A": "abnormal"}

# The PharmCAT section's footnote, by assay (geneticist review G2). Words
# for the tiers the app gives these rows; nothing about what they imply.
TIER_KEY = {
    "wgs": "T1: every position called, or assumed reference and confirmed by ≥ 20 reads · "
           "T2: some positions assumed reference without read-depth confirmation · "
           "T3: more than one possible diplotype",
    "array": "Genotyping array: positions not on the chip were not assayed, never assumed reference · "
             "T1: every defining position assayed · T2: some defining positions not assayed · "
             "T3: more than one possible diplotype",
}
ASSAY_LABEL = {"wgs": "Whole genome", "array": "Genotyping array"}
# Under VKORC1's genotype: which strand each name is on.
STRAND_NOTES = {
    "VKORC1": "VKORC1 c.-1639G>A on the gene's strand; rs9923231 C/T on the genome's + strand",
}


# ── Small helpers ────────────────────────────────────────────────────────────

def _iso(v: Any) -> Optional[str]:
    """A date column as YYYY-MM-DD, whether the driver gave a date or text."""
    if v is None:
        return None
    if isinstance(v, (date, datetime)):
        return v.date().isoformat() if isinstance(v, datetime) else v.isoformat()
    s = str(v).strip()
    return s[:10] or None


def us_date(v: Any) -> str:
    """"Aug 14, 2026" (CLAUDE.md: en-US dates)."""
    s = _iso(v)
    if not s:
        return ""
    try:
        d = date.fromisoformat(s)
    except ValueError:
        return s
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def _rows(cursor) -> list[dict]:
    return [dict(r) for r in cursor.fetchall()]


def _safe(name: str, fn, *args, default=None):
    """One section failing leaves the others standing, and says so: the
    section comes back null with `errors[name]` set rather than looking
    empty."""
    try:
        return fn(*args), None
    except Exception:  # noqa: BLE001
        logger.exception("doctor summary: %s failed", name)
        conn = args[0] if args else None
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return default, "unavailable"


def _clip(s: Any, limit: int = NOTE_CHARS) -> Optional[str]:
    s = " ".join(str(s or "").split())
    if not s:
        return None
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


def _flagged(flag: Any, critical: Any) -> bool:
    return bool(flag) or bool(critical)


# ── Person ───────────────────────────────────────────────────────────────────

def load_person(conn, user_id) -> dict:
    row = conn.execute("SELECT date_of_birth FROM user_profile WHERE user_id = ?", [user_id]).fetchone()
    return {"date_of_birth": _iso(dict(row).get("date_of_birth")) if row else None}


# ── Labs ─────────────────────────────────────────────────────────────────────

def load_labs(conn, user_id, apoe_hidden: bool) -> dict:
    """Markers whose most recent result is flagged (by the lab's flag or its
    critical mark), with their last few values, and a line about the latest
    report. Numeric series come from /trends' loader; results printed as
    text ("Positive") come from their own query and show the text."""
    from ..routers.blood_tests import load_trends

    def hidden(name: Any) -> bool:
        return apoe_hidden and DISC.mentions_apoe(name)

    latest = conn.execute(
        "SELECT id, test_date, lab_name FROM blood_test_reports WHERE user_id = ? "
        "ORDER BY test_date DESC, id DESC LIMIT 1", [user_id]).fetchone()
    report = None
    if latest:
        latest = dict(latest)
        # Counted in Python, after the APOE filter, so a hidden result
        # changes neither figure (geneticist review G6).
        rows = [r for r in _rows(conn.execute(
            "SELECT b.biomarker_name, b.flag, b.flag_critical FROM blood_test_results b "
            "JOIN blood_test_reports r ON b.report_id = r.id WHERE r.user_id = ? AND r.id = ?",
            [user_id, latest["id"]])) if not hidden(r.get("biomarker_name"))]
        report = {"date": _iso(latest["test_date"]), "lab_name": latest.get("lab_name"),
                  "markers": len(rows),
                  "flagged": sum(1 for r in rows if _flagged(r.get("flag"), r.get("flag_critical")))}

    # Comparator and critical mark for every numeric result, by id.
    extra = {r["id"]: r for r in _rows(conn.execute(
        "SELECT b.id, b.value_comparator, b.flag_critical FROM blood_test_results b "
        "JOIN blood_test_reports r ON b.report_id = r.id "
        "WHERE r.user_id = ? AND b.value IS NOT NULL "
        "AND (b.value_comparator IS NOT NULL OR b.flag_critical IS TRUE)", [user_id]))}

    markers = []
    baseline_by_rank: dict[int, dict] = {}
    numeric_names = set()
    # HUD-123: in the person's lab units, as the trend charts show them.
    from . import lab_units
    from .units import units_for
    for s in lab_units.apply_to_trends(load_trends(conn, user_id), units_for(conn, user_id)["units.labs"]):
        name_lower = str(s["biomarker_name"]).lower()
        numeric_names.add(name_lower)
        pts = s.get("data_points") or []
        if not pts or hidden(s.get("biomarker_name")):
            continue
        last_extra = extra.get(pts[-1].get("result_id"), {})
        if _flagged(pts[-1].get("flag"), last_extra.get("flag_critical")):
            values = []
            for p in reversed(pts[-LAB_POINTS:]):
                e = extra.get(p.get("result_id"), {})
                values.append({
                    "date": _iso(p.get("date")), "value": p.get("value"), "text": None,
                    "comparator": e.get("value_comparator"), "flag": p.get("flag"),
                    "critical": bool(e.get("flag_critical")),
                    "range_low": p.get("range_low"), "range_high": p.get("range_high"),
                    "unit": p.get("unit"),
                })
            markers.append({"name": s["biomarker_name"], "unit": s.get("unit"), "category": s.get("category"),
                            "values": values, "measurements": len(pts)})
            continue

        # Unflagged key baseline markers (skip unresolved rows stored as printed).
        if s.get("unresolved"):
            continue
        rank = _BASELINE_RANK.get(name_lower)
        if rank is None:
            continue
        prev_entry = baseline_by_rank.get(rank)
        last_date = _iso(pts[-1].get("date")) or ""
        if prev_entry and (prev_entry["values"][0]["date"] or "") >= last_date:
            continue
        values = []
        for p in reversed(pts[-BASELINE_POINTS:]):
            e = extra.get(p.get("result_id"), {})
            values.append({
                "date": _iso(p.get("date")), "value": p.get("value"), "text": None,
                "comparator": e.get("value_comparator"), "flag": p.get("flag"),
                "critical": bool(e.get("flag_critical")),
                "range_low": p.get("range_low"), "range_high": p.get("range_high"),
                "unit": p.get("unit"),
            })
        baseline_by_rank[rank] = {
            "name": s["biomarker_name"], "unit": s.get("unit"), "category": s.get("category"),
            "values": values, "measurements": len(pts),
        }

    # Results with no number (physician review D2): latest per name, with the
    # words the lab printed (m236 value_text, NULL on rows from before it and
    # on a database that hasn't run it yet; selecting a missing column 500ed
    # the whole section for everyone, HUD-377, hence the probe).
    text_series: dict[str, list[dict]] = {}
    try:
        conn.execute(
            "SELECT b.value_text FROM blood_test_results b JOIN blood_test_reports r ON b.report_id = r.id "
            "WHERE r.user_id = ? AND 1 = 0", [user_id]).fetchall()
        text_col = "b.value_text"
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        text_col = "NULL AS value_text"
    for r in _rows(conn.execute(
            f"SELECT b.biomarker_name, b.biomarker_category, b.unit, b.flag, b.flag_critical, {text_col}, "
            "r.test_date FROM blood_test_results b JOIN blood_test_reports r ON b.report_id = r.id "
            "WHERE r.user_id = ? AND b.value IS NULL ORDER BY r.test_date DESC, b.id DESC", [user_id])):
        name = r.get("biomarker_name")
        if not name or hidden(name) or str(name).lower() in numeric_names:
            continue
        text_series.setdefault(name, []).append(r)
    for name, rows in text_series.items():
        if not _flagged(rows[0].get("flag"), rows[0].get("flag_critical")):
            continue
        markers.append({
            "name": name, "unit": rows[0].get("unit"), "category": rows[0].get("biomarker_category"),
            "measurements": len(rows),
            "values": [{"date": _iso(r.get("test_date")), "value": None, "text": _clip(r.get("value_text")),
                        "comparator": None, "flag": r.get("flag"), "critical": bool(r.get("flag_critical")),
                        "range_low": None, "range_high": None, "unit": r.get("unit")}
                       for r in rows[:LAB_POINTS]],
        })

    # Critical first whatever the date, then newest, then by name; a
    # critical row is never cut (physician review D3).
    markers.sort(key=lambda m: m["name"].lower())
    markers.sort(key=lambda m: m["values"][0]["date"] or "", reverse=True)
    markers.sort(key=lambda m: not m["values"][0]["critical"])
    critical = [m for m in markers if m["values"][0]["critical"]]
    shown = critical + [m for m in markers if not m["values"][0]["critical"]][:max(0, LAB_ROWS - len(critical))]
    baseline = [baseline_by_rank[k] for k in sorted(baseline_by_rank)]
    return {"latest_report": report, "flagged": shown, "flagged_total": len(markers), "baseline": baseline}


# ── Notes and supplements ────────────────────────────────────────────────────

def _notes(conn, user_id, note_type: str) -> list[dict]:
    return [{"title": r.get("title"), "detail": _clip(r.get("content")), "date": _iso(r.get("date"))}
            for r in _rows(conn.execute(
                "SELECT title, content, date FROM health_notes WHERE user_id = ? AND note_type = ? "
                "ORDER BY date DESC, id DESC", [user_id, note_type]))]


def load_medications(conn, user_id) -> dict:
    """Medication notes (Health History → Notes) and the questionnaire's
    medications answer, as the person wrote them."""
    q = conn.execute(
        "SELECT answer, details FROM health_questionnaire WHERE user_id = ? AND question_key = ?",
        [user_id, "medications"]).fetchone()
    questionnaire = None
    if q:
        q = dict(q)
        questionnaire = {"answer": q.get("answer"), "details": _clip(q.get("details"))}
    return {"notes": _notes(conn, user_id, "medication"), "questionnaire": questionnaire}


def load_allergies(conn, user_id) -> list[dict]:
    """Allergy notes, as written (physician review D5)."""
    return _notes(conn, user_id, "allergy")


def load_supplements(conn, user_id) -> list[dict]:
    """Supplements and prescriptions with an open dosing period, as listed, in the person's order."""
    kind_col = "d.kind"
    try:
        conn.execute("SAVEPOINT sp_supp_kind")
        conn.execute(
            "SELECT kind FROM supplement_definitions WHERE user_id = ? AND 1 = 0",
            [user_id],
        ).fetchall()
        conn.execute("RELEASE SAVEPOINT sp_supp_kind")
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT sp_supp_kind")
        except Exception:
            pass
        kind_col = "'supplement' AS kind"
    rows = _rows(conn.execute(
        f"SELECT d.id, d.name, {kind_col}, d.position, d.created_at, p.brand, p.morning_dose, p.evening_dose, "
        "p.start_date, p.id AS period_id "
        "FROM supplement_definitions d JOIN supplement_periods p ON p.definition_id = d.id "
        "WHERE d.user_id = ? AND d.archived_at IS NULL AND p.end_date IS NULL "
        "ORDER BY d.position, d.created_at, d.id, p.start_date DESC, p.id DESC", [user_id]))
    seen, out = set(), []
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        out.append({"name": r["name"], "kind": r.get("kind") or "supplement", "brand": r.get("brand"),
                    "morning_dose": r.get("morning_dose"),
                    "evening_dose": r.get("evening_dose"), "since": _iso(r.get("start_date"))})
    return out


# ── Pharmacogenomics ─────────────────────────────────────────────────────────

def is_normal(phenotype: Any) -> bool:
    """Normal only when every candidate phenotype says so ("; "-joined when
    ambiguous). No phenotype is not a normal one."""
    parts = [p.strip() for p in str(phenotype or "").split(";") if p.strip()]
    return bool(parts) and all("normal" in p.lower() for p in parts)


def _detected(v: Any) -> str:
    if isinstance(v, (bytes, bytearray)):
        v = v.decode()
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return ""
    out = []
    for d in v or []:
        if isinstance(d, dict):
            site = d.get("rsid") or (f"{d.get('chrom')}:{d.get('pos')}" if d.get("pos") else None)
            if site:
                out.append(f"{site} {d.get('genotype') or ''}".strip())
    return ", ".join(out)


def load_pgx(conn, user_id) -> dict:
    """PharmCAT's calls with the evidence tier the app gives them, the
    Pharmacogenomics page's display fields, chip coverage, and the drugs
    with a guideline level for each gene whose phenotype isn't a normal one.
    The stored words, nothing added."""
    from .evidence_tiers import tier_pharmcat
    from .pgx_display import display_fields, guidance_fields, reference_positions_backed

    genes = _rows(conn.execute("SELECT * FROM pharmcat_diplotypes WHERE user_id = ? ORDER BY gene",
                               [user_id]))
    recs = _rows(conn.execute(
        "SELECT drug, source, genes, classification FROM pharmcat_recommendations "
        "WHERE user_id = ? ORDER BY drug", [user_id]))
    # PharmCAT has no APOE; this is the belt to that braces (HUD-66).
    genes = DISC.drop_apoe(genes)
    recs = DISC.drop_apoe(recs)
    for g in genes:
        g["status"] = g.get("status") or "called"
        g.update(display_fields(g))

    assay = "array" if any((g.get("assay") or "wgs") == "array" for g in genes) else "wgs"
    try:
        from pipeline.pgx_export import gene_coverage_label, pgx_coverage_label
    except Exception:  # noqa: BLE001
        gene_coverage_label = pgx_coverage_label = None

    by_gene: dict[str, list[dict]] = {}
    unlisted = 0
    for r in recs:
        level = (r.get("classification") or "").strip()
        if level not in GUIDANCE_LEVELS:
            unlisted += 1
            continue
        item = {"drug": r["drug"], "source": r.get("source"), "level": level, "genes": r.get("genes"),
                **guidance_fields(r.get("genes"), genes)}
        for name in [x.strip() for x in str(r.get("genes") or "").split(",") if x.strip()]:
            by_gene.setdefault(name, []).append(item)

    called, not_callable, not_determined = [], [], []
    generated, tool_version = None, None
    for g in genes:
        ts = _iso(g.get("generated_at"))
        generated = max(generated, ts) if generated and ts else (generated or ts)
        tool_version = tool_version or g.get("tool_version")
        status = g["status"]
        if status == "not_callable":
            not_callable.append(g["gene"])
            continue
        if status in ("not_determined", "unknown"):
            not_determined.append({"gene": g["gene"], "detected": _detected(g.get("variants_detected")) or None})
            continue
        if status not in ("called", "ambiguous"):
            not_callable.append(g["gene"])
            continue
        if (g.get("assay") or "wgs") == "array":
            a, t = g.get("positions_assayed"), g.get("positions_total")
            backed = a is not None and t is not None and a >= t
            coverage_label = gene_coverage_label(g["gene"], a, t) if gene_coverage_label else None
        else:
            backed = reference_positions_backed(g)
            coverage_label = None
        tier, _rule = tier_pharmcat(status, backed)
        phenotype = g.get("phenotype") or None
        # Physician review D1: guidance only for a gene whose phenotype
        # isn't a normal one.
        guidance = [] if is_normal(phenotype) else by_gene.get(g["gene"], [])
        called.append({
            "gene": g["gene"], "diplotype": g.get("diplotype") or None, "phenotype": phenotype,
            "status": status, "evidence_tier": tier,
            "genotype_label": g.get("genotype_label"),
            "confirmation": g.get("confirmation"), "confirmation_label": g.get("confirmation_label"),
            "strand_note": STRAND_NOTES.get(g["gene"]) if g.get("genotype_label") else None,
            "assay": g.get("assay") or "wgs",
            "positions_assayed": g.get("positions_assayed"), "positions_total": g.get("positions_total"),
            "coverage_note": g.get("coverage_note"), "coverage_label": coverage_label,
            "normal_phenotype": is_normal(phenotype),
            "guidance": guidance,
        })

    chip = None
    if assay == "array" and pgx_coverage_label:
        a = sum(g.get("positions_assayed") or 0 for g in genes)
        t = sum(g.get("positions_total") or 0 for g in genes)
        chip = pgx_coverage_label(a, t) if t else None
    provenance = " · ".join(x for x in ("PharmCAT", ASSAY_LABEL[assay], chip, us_date(generated) or None) if x)
    return {"genes": called, "not_callable": not_callable, "not_determined": not_determined,
            # Kept from the first version of this response: both lists, by name.
            "not_called": not_callable + [d["gene"] for d in not_determined],
            "generated_at": generated, "tool_version": tool_version, "assay": assay,
            "provenance": provenance, "tier_key": TIER_KEY[assay],
            "guidance_unlisted": unlisted}


# ── Sleep and activity ───────────────────────────────────────────────────────

def summarize_activity(days: list[dict], start: date, end: date) -> dict:
    """Averages over the window from apple_health.load_summary's picked
    figures: each metric with the days it rests on and its source(s)."""
    def avg(metric: str) -> Optional[dict]:
        vals = [(d[metric]["value"], d[metric].get("source"), d[metric])
                for d in days if d.get(metric) and d[metric].get("value") is not None]
        if not vals:
            return None
        out = {"value": sum(float(v) for v, _, _ in vals) / len(vals), "days": len(vals),
               "sources": sorted({s for _, s, _ in vals if s})}
        last = vals[0][2]
        if metric == "hrv":
            out["measure"] = last.get("measure")
        if metric == "resting_heart_rate":
            out["definition"] = last.get("definition")
        return out
    return {"start": start.isoformat(), "end": end.isoformat(), "days": (end - start).days + 1,
            "sleep_seconds": avg("sleep"), "resting_heart_rate": avg("resting_heart_rate"),
            "hrv": avg("hrv"), "steps": avg("steps")}


def load_activity(conn, user_id, today: date) -> dict:
    from . import apple_health as AH
    end = today - timedelta(days=1)          # the last complete day
    start = end - timedelta(days=ACTIVITY_DAYS - 1)
    return summarize_activity(AH.load_summary(conn, user_id, start, end), start, end)


# ── Blood pressure ───────────────────────────────────────────────────────────

def load_blood_pressure(conn, user_id, today: date) -> dict:
    """Home cuff readings summarized through the ESH/NICE sitting protocol
    (services.blood_pressure). Uses the last 30 days when any valid sitting
    exists in that window, otherwise falls back to 90 days."""
    from . import blood_pressure as BP

    start_90 = today - timedelta(days=BP_FALLBACK_DAYS - 1)
    start_30 = today - timedelta(days=BP_RECENT_DAYS - 1)
    rows = _rows(conn.execute(
        "SELECT date, timestamp, systolic, diastolic, heart_rate "
        "FROM withings_blood_pressure "
        "WHERE user_id = ? AND date >= ? AND date <= ? "
        "AND systolic IS NOT NULL AND diastolic IS NOT NULL "
        "ORDER BY timestamp DESC, date DESC",
        [user_id, start_90.isoformat(), today.isoformat()],
    ))
    recent_30 = [r for r in rows if (_iso(r.get("date")) or "") >= start_30.isoformat()]
    sessions_30 = BP.sessionize(recent_30)
    if sessions_30:
        win_start, win_days, chosen, sessions = start_30, BP_RECENT_DAYS, recent_30, sessions_30
    else:
        win_start, win_days, chosen = start_90, BP_FALLBACK_DAYS, rows
        sessions = BP.sessionize(chosen)

    summary = BP.summarize(chosen)
    if not summary:
        return {
            "start": win_start.isoformat(), "end": today.isoformat(), "days": win_days,
            "sessions": 0, "readings": 0,
            "avg_systolic": None, "avg_diastolic": None, "avg_heart_rate": None,
            "latest": None, "recent": [], "source": "Withings",
        }

    def _sitting(s: dict) -> dict:
        return {
            "date": _iso(s.get("date")),
            "systolic": s.get("systolic"),
            "diastolic": s.get("diastolic"),
            "heart_rate": s.get("heart_rate"),
            "n_readings": s.get("n_readings"),
        }

    return {
        "start": win_start.isoformat(),
        "end": today.isoformat(),
        "days": win_days,
        "sessions": summary["sessions"],
        "readings": summary["readings"],
        "avg_systolic": summary["avg_systolic"],
        "avg_diastolic": summary["avg_diastolic"],
        "avg_heart_rate": summary["avg_heart_rate"],
        "latest": _sitting(summary["latest"]),
        "recent": [_sitting(s) for s in sessions[:BP_RECENT_SITTINGS]],
        "source": "Withings",
    }


# ── Imaging ──────────────────────────────────────────────────────────────────

def load_imaging(conn, user_id, apoe_hidden: bool) -> list[dict]:
    """Recent imaging studies with their recorded impression or summary.
    APOE filtering runs before slicing to IMAGING_ROWS so a hidden study never
    reduces the visible row count."""
    rows = _rows(conn.execute(
        "SELECT study_type, study_date, body_part, facility_name, description, "
        "report_summary, report_impression "
        "FROM imaging_studies WHERE user_id = ? "
        "ORDER BY study_date DESC, id DESC",
        [user_id],
    ))
    out = []
    for r in rows:
        if apoe_hidden and DISC.mentions_apoe(
            r.get("study_type"), r.get("facility_name"),
            r.get("body_part"), r.get("description"),
            r.get("report_summary"), r.get("report_impression"),
        ):
            continue
        out.append({
            "study_type": (r.get("study_type") or "").upper() or None,
            "study_date": _iso(r.get("study_date")),
            "body_part": _clip(r.get("body_part")),
            "facility_name": _clip(r.get("facility_name")),
            "description": _clip(r.get("description")),
            "impression": _clip(r.get("report_impression") or r.get("report_summary"), IMPRESSION_CHARS),
        })
        if len(out) >= IMAGING_ROWS:
            break
    return out


# ── Genetic–lab comparisons (Genes vs. Reality) ─────────────────────────────

_GENETICS_STATUS_ORDER = {
    "concordant-high": 0,
    "discordant-low": 1,
    "discordant-high": 2,
    "mixed": 3,
}


def _ordinal(n: int) -> str:
    if 11 <= (n % 100) <= 13:
        return f"{n}th"
    return f"{n}{({1: 'st', 2: 'nd', 3: 'rd'}).get(n % 10, 'th')}"


def _format_number(val: Any) -> str:
    """Format a numeric measurement cleanly without scientific notation."""
    if isinstance(val, bool) or val is None:
        return ""
    if isinstance(val, int):
        return f"{val:,}"
    try:
        f = float(val)
    except (TypeError, ValueError):
        return str(val)
    if abs(f) >= 1000:
        return f"{round(f):,}"
    if abs(f) >= 100:
        r = round(f, 1)
        return str(int(r)) if r == int(r) else f"{r:.1f}"
    if abs(f) >= 10:
        r = round(f, 1)
        return str(int(r)) if r == int(r) else f"{r:.1f}"
    r = round(f, 2)
    return str(int(r)) if r == int(r) else f"{r:.2f}".rstrip("0").rstrip(".")


def _format_site_prior(site: dict) -> Optional[str]:
    label = site.get("name") or site.get("rsid")
    if not label:
        return None
    if site.get("alleles"):
        return f"{label} {site['alleles']}"
    gt = str(site.get("genotype") or "").strip()
    # Never print raw numeric VCF genotypes (0/1, 1/1).
    if gt and not all(ch in "0123456789./|" for ch in gt):
        return f"{label} {gt}"
    copies = site.get("copies")
    if copies == 2:
        return f"{label} (2 copies)"
    if copies == 1:
        return f"{label} (1 copy)"
    return str(label)


def _format_prior(row: dict) -> Optional[str]:
    pv = row.get("prior_value") or {}
    if not isinstance(pv, dict):
        return None
    pgx = pv.get("pgx")
    if isinstance(pgx, dict) and pgx.get("gene"):
        bits = [pgx["gene"], pgx.get("diplotype") or ""]
        head = " ".join(b for b in bits if b)
        return f"{head} ({pgx['phenotype']})" if pgx.get("phenotype") else head
    parts: list[str] = []
    prs = pv.get("prs")
    pct = prs.get("percentile") if isinstance(prs, dict) else row.get("prior_percentile")
    if isinstance(pct, (int, float)):
        parts.append(f"{_ordinal(round(pct))} percentile")
    sites = pv.get("sites") or []
    carried = [s for s in sites if isinstance(s, dict) and (s.get("copies") or 0) >= 1]
    if carried:
        formatted = [x for x in (_format_site_prior(s) for s in carried) if x]
        if formatted:
            parts.append(", ".join(formatted))
    elif not prs and sites:
        # Depth-backed 0-copy call (never treat missing/None copies as negative).
        determined_zero = [s for s in sites if isinstance(s, dict) and s.get("copies") == 0]
        if determined_zero and len(determined_zero) == len([s for s in sites if isinstance(s, dict)]):
            parts.append("No variant allele")
    return " · ".join(parts) if parts else None


def _is_out_of_range(v: dict) -> bool:
    val = v.get("value")
    if not isinstance(val, (int, float)):
        return False
    hi, lo = v.get("high"), v.get("low")
    return (hi is not None and val > hi) or (lo is not None and val < lo)


def _format_observed(
    latest_observed: Any,
    entry_spec: Optional[dict],
    lab_unit_pref: str,
    weight_unit_pref: str,
) -> Optional[str]:
    if not isinstance(latest_observed, dict):
        return None
    from . import lab_units
    from .units import format_weight

    obs_specs = {
        o.get("label"): o for o in (entry_spec.get("observed") or [])
        if isinstance(o, dict) and o.get("label")
    } if isinstance(entry_spec, dict) else {}

    items = [(k, v) for k, v in latest_observed.items() if isinstance(v, dict) and v.get("value") is not None]
    if not items:
        return None
    # Prefer primary (non-context_only) entries, and out-of-range measures first.
    primary = [(k, v) for k, v in items if not v.get("context_only") and not obs_specs.get(k, {}).get("context_only")]
    chosen = primary or items
    chosen.sort(key=lambda kv: (0 if _is_out_of_range(kv[1]) else 1))

    parts: list[str] = []
    for k, v in chosen[:2]:
        val = v["value"]
        unit = v.get("unit")
        spec = obs_specs.get(k, {})
        if unit == "diagnosis":
            year = str(v.get("date") or "")[:4]
            parts.append(f"{k}: recorded ({year})" if year.isdigit() else f"{k}: recorded")
            continue
        if unit == "kg" and (k.lower() == "weight" or spec.get("source") == "withings"):
            when = us_date(v.get("date"))
            parts.append(f"{k}: {format_weight(float(val), weight_unit_pref)}" + (f" ({when})" if when else ""))
            continue
        if lab_unit_pref == "us" and spec.get("canonical_id") and isinstance(val, (int, float)):
            conv_val, conv_unit = lab_units.to_us(spec["canonical_id"], float(val))
            if conv_unit is not None:
                val, unit = conv_val, conv_unit
        num = _format_number(val)
        unit_str = f" {unit}" if unit else ""
        when = us_date(v.get("date"))
        parts.append(f"{k}: {num}{unit_str}" + (f" ({when})" if when else ""))
    return " · ".join(parts) if parts else None


def _genetics_display_status(row: dict) -> Optional[str]:
    """Map prior_phenotype_status to a clinically accurate display bucket, or
    None to omit routine/medication rows from the 1-page doctor summary."""
    pv = row.get("prior_value") or {}
    if not isinstance(pv, dict):
        pv = {}
    # Medication-relevance rows (e.g. SLCO1B1) belong in Drug–gene results, not
    # paired against baseline lipids as if they caused the lab value.
    if pv.get("kind") == "medication":
        return None
    status = row.get("status")
    if status == "discordant-low":
        return "discordant-low"
    if status == "discordant-high":
        return "discordant-high"
    if status != "concordant":
        return None
    rule = str(row.get("rule") or "").lower()
    if "mixed" in rule:
        return "mixed"
    level = pv.get("level")
    if level == "high":
        return "concordant-high"
    if level in ("mid", "low"):
        return None
    # Legacy rows without prior_value.level: treat >=90th pct PRS or carried sites as high.
    pct = (pv.get("prs") or {}).get("percentile") if isinstance(pv.get("prs"), dict) else row.get("prior_percentile")
    sites = pv.get("sites") or []
    carried = any(isinstance(s, dict) and (s.get("copies") or 0) >= 1 for s in sites)
    if (isinstance(pct, (int, float)) and pct >= 90) or carried:
        return "concordant-high"
    return None


def load_genetics(conn, user_id, apoe_hidden: bool) -> list[dict]:
    """High-signal genetic-to-measurement rows from prior_phenotype_status,
    filtered through prior_phenotype.load_status (which applies APOE and
    withheld-score disclosure rules)."""
    from . import prior_phenotype as PP
    from .units import units_for

    rows = PP.load_status(conn, user_id)
    if not rows:
        return []
    u = units_for(conn, user_id)
    lab_unit_pref = u["units.labs"]
    weight_unit_pref = u["units.body_weight"]
    map_by_key = {e["key"]: e for e in (PP.load_map().get("entries") or []) if isinstance(e, dict) and e.get("key")}

    out: list[dict] = []
    for r in rows:
        if not r.get("prior_available"):
            continue
        display_status = _genetics_display_status(r)
        if not display_status:
            continue
        if apoe_hidden and (
            DISC.row_is_apoe(r)
            or DISC.mentions_apoe(r.get("entry_key"), r.get("prior_label"), r.get("prior_value"))
        ):
            continue
        prior_text = _format_prior(r)
        entry_spec = map_by_key.get(r["entry_key"])
        obs_text = _format_observed(r.get("latest_observed"), entry_spec, lab_unit_pref, weight_unit_pref)
        if not prior_text or not obs_text:
            continue
        note: Optional[str] = None
        if r.get("apoe_excluded"):
            pv = r.get("prior_value") or {}
            prs_id = (pv.get("prs") or {}).get("pgs_id") if isinstance(pv, dict) else None
            if not prs_id and isinstance(entry_spec, dict):
                prs_id = (entry_spec.get("prior") or {}).get("pgs_id")
            base_id = str(prs_id or "").removesuffix("_xAPOE")
            note = DISC.xapoe_label(base_id) if base_id else None
        out.append({
            "entry_key": r["entry_key"],
            "label": r.get("prior_label") or r["entry_key"],
            "prior": prior_text,
            "note": note,
            "observed": obs_text,
            "status": display_status,
        })
    out.sort(key=lambda x: (_GENETICS_STATUS_ORDER.get(x["status"], 9), str(x["label"]).lower()))
    return out[:GENETICS_ROWS]


# ── GLP-1 ────────────────────────────────────────────────────────

GLP1_MAX_DAYS = 2 * 365    # per-period weight looks back at most this far
GLP1_SYMPTOM_DAYS = 90     # the symptom summary's window
SEVERITY_WORD = {1: "mild", 2: "moderate", 3: "severe"}


def _signed_weight(kg: float, unit: str) -> str:
    """"−2.4 kg", "+0.3 kg"; a change that rounds to nothing carries no sign."""
    from .units import format_weight, weight_value
    body = format_weight(abs(kg), unit)
    v = round(weight_value(kg, unit), 1)
    return ("+" if v > 0 else "−" if v < 0 else "") + body


def load_glp1(conn, user_id, today: date) -> Optional[dict]:
    """The GLP-1 section (HUD-454), or None when the person's own tracking
    toggle is off: the page then has no such section at all. Regimens and
    dose history as logged, per-period weight and body composition from the
    Withings weigh-ins (the 7-day means the GLP-1 page uses), the last 90
    days of side-effect entries counted by symptom, and HbA1c on either side
    of the first dose. Every figure carries its date and its source."""
    from .glp1 import store as G
    from .units import units_for
    if not G.enabled(conn, user_id):
        return None
    regs = G.regimens(conn, user_id)
    ds = G.doses(conn, user_id, limit=100_000)
    stats: dict[int, dict] = {}
    for d in ds:
        st = stats.setdefault(d["regimen_id"], {"taken": 0, "late": 0, "missed": 0, "last": None})
        st[d["status"]] = st.get(d["status"], 0) + 1
        if d["status"] != "missed" and (st["last"] is None or d["local_date"] > st["last"]):
            st["last"] = d["local_date"]
    regimens = []
    for r in regs:    # newest first
        st = stats.get(r["id"], {})
        regimens.append({
            "label": G.R.regimen_label(r["drug_id"], r["custom_name"]),
            "compounded": r["compounded"], "route": r["route"], "dose_mg": r["dose_mg"],
            "schedule": r["schedule"], "interval_days": r["interval_days"],
            "started_on": _iso(r["started_on"]), "ended_on": _iso(r["ended_on"]),
            "doses_taken": st.get("taken", 0) + st.get("late", 0), "doses_missed": st.get("missed", 0),
            "last_dose": _iso(st.get("last")),
        })

    out = {"regimens": regimens, "periods": [], "symptoms": None, "hba1c": None,
           "weight_unit": None, "body_source": None}
    if not regs:
        return out
    unit = units_for(conn, user_id)["units.body_weight"]
    out["weight_unit"] = unit
    start = max(min(r["started_on"] for r in regs), today - timedelta(days=GLP1_MAX_DAYS))
    series = G.series(conn, user_id, start, today)
    for p in series["periods"]:
        row = {"label": p["label"], "started_on": p["started_on"], "ended_on": p["ended_on"],
               "weight_from": p["weight_from"], "weight_to": p["weight_to"], "weight_days": p["weight_days"],
               "weight_start": None, "weight_end": None, "weight_change": None,
               "fat_mass_change": None, "fat_share_pct": p["fat_share_pct"], "source": None}
        if p["weight_change_kg"] is not None:
            from .units import format_weight
            row.update(weight_start=format_weight(p["weight_start_kg"], unit),
                       weight_end=format_weight(p["weight_end_kg"], unit),
                       weight_change=_signed_weight(p["weight_change_kg"], unit), source="Withings")
            if p["fat_mass_change_kg"] is not None:
                row["fat_mass_change"] = _signed_weight(p["fat_mass_change_kg"], unit)
        out["periods"].append(row)
    out["periods"].sort(key=lambda x: x["started_on"], reverse=True)

    since = today - timedelta(days=GLP1_SYMPTOM_DAYS - 1)
    by: dict[str, dict] = {}
    for s in G.symptoms(conn, user_id, since=since, until=today):
        if s["severity"] < 1:
            continue
        b = by.setdefault(s["symptom"], {"symptom": s["symptom"], "days": 0, "worst": 0, "last": None})
        b["days"] += 1
        b["worst"] = max(b["worst"], s["severity"])
        b["last"] = max(b["last"], s["local_date"]) if b["last"] else s["local_date"]
    entries = conn.execute("SELECT COUNT(DISTINCT local_date) AS n FROM glp1_symptoms "
                           "WHERE user_id = ? AND local_date >= ? AND local_date <= ?",
                           [user_id, since, today]).fetchone()
    out["symptoms"] = {
        "start": since.isoformat(), "end": today.isoformat(), "days": GLP1_SYMPTOM_DAYS,
        "days_logged": int(entries["n"]) if entries else 0,
        "items": [{"symptom": b["symptom"], "days": b["days"], "worst": SEVERITY_WORD[b["worst"]],
                   "last": _iso(b["last"])}
                  for b in sorted(by.values(), key=lambda b: (-b["days"], b["symptom"]))],
    }

    h = series.get("hba1c")
    if h:
        def side(x):
            return None if not x else {"date": x["date"], "value": x["value"], "unit": x["unit"]}
        out["hba1c"] = {"first_dose": h["first_dose"], "before": side(h["before"]), "after": side(h["after"]),
                        "source": "Lab report"}
    out["body_source"] = "Withings" if any(p["source"] for p in out["periods"]) else None
    return out


# ── To discuss ───────────────────────────────────────────────────────────────

def _norm(s: Any) -> str:
    return " ".join(str(s or "").lower().replace("-", " ").split())


def _gene_result(g: dict) -> str:
    """"CYP2C19 *1/*1 (Normal Metabolizer)", or a single-variant gene's
    genotype ("VKORC1 −1639 G/A")."""
    from .pgx_display import single_variant_genotype
    if g.get("genotype_label"):
        return f"{g['gene']} {g['genotype_label']}"
    # HUD-112 withholds the label when the call rests on reference-filled
    # positions read depth doesn't confirm; the raw alleles would read as fact.
    if single_variant_genotype(g.get("diplotype"), g.get("status"), g.get("gene")):
        return f"{g['gene']} ({GENOTYPE_UNCONFIRMED})"
    parts = [g["gene"], g.get("diplotype") or ""]
    text = " ".join(p for p in parts if p)
    return f"{text} ({g['phenotype']})" if g.get("phenotype") else text


def build_questions(labs: Optional[dict], pgx: Optional[dict], medications: Optional[dict]) -> list[str]:
    """Short restatements of facts on the page. A critical result gets its
    own line; one other flag on a date reads as a sentence, several share
    one line pointing at the table. A guideline line appears for a drug
    named in the person's medication notes, per guidance row, when one of
    that row's called genes has a phenotype that isn't a normal one."""
    out: list[str] = []
    by_date: dict[str, list[dict]] = {}
    for m in (labs or {}).get("flagged", []):
        v = m["values"][0]
        when = us_date(v["date"])
        if v.get("critical"):
            out.append(Q_LAB_CRITICAL.format(marker=m["name"], date=when))
        elif v.get("flag") in FLAG_WORD:
            by_date.setdefault(when, []).append({"marker": m["name"], "direction": FLAG_WORD[v["flag"]]})
    for when, items in by_date.items():
        if len(items) == 1:
            out.append(Q_LAB.format(date=when, **items[0]))
        else:
            out.append(Q_LAB_GROUP.format(n=len(items), date=when))

    notes = " | ".join(_norm(n.get("title")) + " " + _norm(n.get("detail"))
                       for n in (medications or {}).get("notes", []))
    padded = f" {notes.replace('|', ' ')} "
    called = {g["gene"]: g for g in (pgx or {}).get("genes", []) if g.get("status") == "called"}
    seen = set()
    for g in (pgx or {}).get("genes", []):
        for r in g.get("guidance", []):
            key = (r["drug"], r.get("source"), r["level"], r.get("genes"))
            if key in seen:
                continue
            seen.add(key)
            name = _norm(r["drug"])
            if len(name) < 4 or f" {name} " not in padded:
                continue
            row_genes = [called[x.strip()] for x in str(r.get("genes") or "").split(",") if x.strip() in called]
            if not row_genes or all(gg.get("normal_phenotype") for gg in row_genes):
                continue
            line = Q_DRUG.format(drug=r["drug"][:1].upper() + r["drug"][1:], source=r.get("source") or "PharmCAT",
                                 level=r["level"], gene_results=", ".join(_gene_result(gg) for gg in row_genes))
            if r.get("confirmation"):
                for gg in row_genes:
                    if gg.get("confirmation"):
                        line += " " + Q_DRUG_UNCONFIRMED.format(gene=gg["gene"])
            out.append(line)
    return out


# ── Assembly ─────────────────────────────────────────────────────────────────

def build(conn, user_id, today: date) -> dict:
    """The whole page. A section that failed carries `errors[section]` and
    is null, so the page can say it couldn't be read rather than show it
    empty."""
    hidden = DISC.apoe_hidden(conn, user_id)
    errors: dict[str, str] = {}

    def section(name, fn, *args, default=None):
        val, err = _safe(name, fn, conn, user_id, *args, default=default)
        if err:
            errors[name] = err
        return val

    person = section("person", load_person) or {"date_of_birth": None}
    labs = section("labs", load_labs, hidden)
    blood_pressure = section("blood_pressure", load_blood_pressure, today)
    imaging = section("imaging", load_imaging, hidden)
    medications = section("medications", load_medications)
    allergies = section("allergies", load_allergies)
    supplements = section("supplements", load_supplements)
    pgx = section("pgx", load_pgx)
    genetics = section("genetics", load_genetics, hidden)
    activity = section("activity", load_activity, today)
    glp1 = section("glp1", load_glp1, today)
    questions = build_questions(labs, pgx, medications)
    return {
        "generated_on": today.isoformat(),
        "person": person,
        "labs": labs,
        "blood_pressure": blood_pressure,
        "imaging": imaging,
        "medications": medications,
        "allergies": allergies,
        "supplements": supplements,
        "pgx": pgx,
        "genetics": genetics,
        "activity": activity,
        "glp1": glp1,
        "questions": questions,
        "errors": errors,
    }


def iter_template_text() -> Iterable[str]:
    """Every fixed string this module can put on the page, for the
    no-advice test."""
    yield from TEMPLATES
    yield from FLAG_WORD.values()
    yield from TIER_KEY.values()
    yield from ASSAY_LABEL.values()
    yield from STRAND_NOTES.values()
