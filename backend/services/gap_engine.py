"""Required-panel / data-gap engine (#75).

Turns "a feature can't compute" into a precise, de-duplicated instruction: which
canonical markers are missing vs stale, the lab test that supplies each, and a
consolidated order list (one line per source test). Data-driven and keyed to
canonical biomarker IDs (#71) so any feature can reuse it.
"""

from datetime import date as date_type, datetime, timedelta

STALE_AFTER = timedelta(days=365)

# feature -> required markers (canonical_id, the test that supplies it, LOINC).
FEATURE_PANELS = {
    "biological_age": {
        "label": "Biological Age panel",
        "requires_dob": True,
        "markers": [
            {"canonical_id": "albumin", "test": "Liver & kidney panel (LFT / U&E)", "loinc": "1751-7"},
            {"canonical_id": "alkaline_phosphatase", "test": "Liver & kidney panel (LFT / U&E)", "loinc": "6768-6"},
            {"canonical_id": "creatinine", "test": "Liver & kidney panel (LFT / U&E)", "loinc": "2160-0"},
            {"canonical_id": "glucose", "test": "Metabolic panel (glucose)", "loinc": "2345-7"},
            {"canonical_id": "c_reactive_protein", "test": "hs-CRP", "loinc": "1988-5"},
            {"canonical_id": "lymphocyte_percent", "test": "FBC with differential", "loinc": "736-9"},
            {"canonical_id": "white_blood_cell_count", "test": "FBC with differential", "loinc": "6690-2"},
            {"canonical_id": "mcv", "test": "FBC with differential", "loinc": "787-2"},
            {"canonical_id": "rdw", "test": "FBC with differential", "loinc": "788-0"},
        ],
    },
}


def _latest_by_canonical(conn, user_id: str, canonical_ids: list) -> dict:
    """{canonical_id: latest test_date} for markers the user has (#71 backfill)."""
    if not canonical_ids:
        return {}
    rows = conn.execute(
        """
        SELECT DISTINCT ON (b.canonical_id) b.canonical_id, r.test_date
        FROM blood_test_results b
        JOIN blood_test_reports r ON b.report_id = r.id
        WHERE r.user_id = %s AND b.canonical_id = ANY(%s) AND b.value IS NOT NULL
        ORDER BY b.canonical_id, r.test_date DESC
        """,
        (user_id, canonical_ids),
    ).fetchall()
    out = {}
    for r in rows:
        d = str(r["test_date"]).split(" ")[0].split("T")[0]
        try:
            out[r["canonical_id"]] = date_type.fromisoformat(d)
        except ValueError:
            out[r["canonical_id"]] = None
    return out


def _has_dob(conn, user_id: str) -> bool:
    row = conn.execute(
        "SELECT date_of_birth FROM user_profile WHERE user_id = %s", (user_id,)
    ).fetchone()
    return bool(row and row["date_of_birth"])


def analyze(conn, user_id: str, feature: str) -> dict:
    """Return the gap analysis for a feature: missing/stale markers, a
    consolidated order list (deduped by source test), and the standing panel."""
    spec = FEATURE_PANELS.get(feature)
    if not spec:
        return {"feature": feature, "unknown_feature": True}

    markers = spec["markers"]
    present = _latest_by_canonical(conn, user_id, [m["canonical_id"] for m in markers])
    today = datetime.now().date()

    missing, stale = [], []
    gaps_by_test: dict = {}
    for m in markers:
        cid = m["canonical_id"]
        d = present.get(cid)
        if d is None:
            missing.append(cid)
            state = "missing"
        elif (today - d) > STALE_AFTER:
            stale.append(cid)
            state = "stale"
        else:
            continue
        g = gaps_by_test.setdefault(m["test"], {"test": m["test"], "markers": [], "loincs": []})
        g["markers"].append(cid)
        if m.get("loinc"):
            g["loincs"].append(m["loinc"])
        g["state"] = "stale" if state == "stale" and not any(
            mm["canonical_id"] in missing for mm in markers if mm["test"] == m["test"]
        ) else "missing"

    total = len(markers)
    have = [m["canonical_id"] for m in markers if present.get(m["canonical_id"]) is not None]

    dob_missing = spec.get("requires_dob") and not _has_dob(conn, user_id)

    order_list = list(gaps_by_test.values())
    if dob_missing:
        order_list.append({"test": "Set your date of birth in Profile",
                           "markers": ["date_of_birth"], "loincs": [], "state": "missing"})

    standing_panel = sorted({m["test"] for m in markers})

    return {
        "feature": feature,
        "panel_label": spec["label"],
        "complete": not missing and not stale and not dob_missing,
        "missing": missing,
        "stale": stale,
        "have": have,                         # markers on file (stale ones included)
        "have_count": len(have),
        "total_count": total,
        "dob_missing": bool(dob_missing),
        "order_list": order_list,             # consolidated, deduped by test
        "standing_panel": standing_panel,     # copyable list of tests to always book
    }
