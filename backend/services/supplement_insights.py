"""Supplement intelligence: N=1 lab impact, DNA/CPIC context, intake tips, and stack overlaps.

Connects a person's supplement & medication stack (`supplement_definitions` +
`supplement_periods`) with:
  1. Longitudinal blood tests (`blood_tests.load_trends`) — Before vs. On-Supplement
     deltas and trend points with period markers.
  2. Pharmacogenomics (`pharmcat_diplotypes` + `pharmcat_recommendations`, non-normal
     genes only) and curated genetic variant/exclusion rules (`supplement_engine`).
  3. Stack-wide active ingredient overlaps (e.g. Vitamin D3 or Magnesium appearing in
     multiple active bottles).
  4. Blood draw dates for timeline markers.

Every query is strictly owner-scoped (`user_id = ?`) and APOE-filtered through
`services.disclosure`. Pure matching/delta helpers are separated so unit tests
can pin them without a database.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any, Optional

from . import disclosure as DISC
from . import pgx_display
from . import supplement_engine as SE
from . import supplement_stack as S

# ─── Curated supplement / drug → canonical ingredient key & target biomarkers ─

# Maps normalized keyword patterns (matched on word boundaries against name or
# active_ingredients) to (ingredient_key, list of biomarker name substrings/aliases).
SUPPLEMENT_BIOMARKER_RULES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    # Vitamins & Minerals
    ("vitamin_d3", ("vitamin d", "vitamin d3", "cholecalciferol", "d3", "ergocalciferol"),
     ("vitamin d", "25-oh vitamin d", "25-hydroxyvitamin d", "calcium")),
    ("vitamin_b12", ("vitamin b12", "b12", "methylcobalamin", "cyanocobalamin", "adenosylcobalamin", "hydroxocobalamin"),
     ("vitamin b12", "active b12", "holotranscobalamin", "homocysteine", "mcv")),
    ("methylfolate", ("methylfolate", "5-mthf", "5-methyltetrahydrofolate", "folate", "folic acid"),
     ("folate", "folic acid", "homocysteine", "mcv")),
    ("iron", ("iron", "ferrous", "ferric", "heme iron", "iron bisglycinate"),
     ("ferritin", "iron", "transferrin saturation", "tsat", "hemoglobin", "haemoglobin")),
    ("magnesium", ("magnesium", "mag glycinate", "mag threonate", "magtein", "magnesium l-threonate", "magnesium citrate", "magnesium malate", "magnesium taurate"),
     ("magnesium", "hba1c", "glucose")),
    ("zinc", ("zinc",),
     ("zinc", "copper", "testosterone")),
    ("copper", ("copper",),
     ("copper", "ceruloplasmin", "zinc")),
    ("selenium", ("selenium", "selenomethionine"),
     ("selenium", "tsh", "free t3", "free t4")),
    ("calcium", ("calcium",),
     ("calcium", "corrected calcium", "vitamin d")),
    ("potassium", ("potassium",),
     ("potassium",)),
    ("iodine", ("iodine", "kelp"),
     ("tsh", "free t4", "free t3")),
    ("vitamin_a", ("vitamin a", "retinol", "retinyl"),
     ("vitamin a", "retinol")),
    ("vitamin_c", ("vitamin c", "ascorbic acid"),
     ("ferritin", "hs-crp", "uric acid")),
    ("vitamin_e", ("vitamin e", "tocopherol", "tocotrienol"),
     ("vitamin e", "hs-crp")),
    ("vitamin_k2", ("vitamin k2", "k2", "mk-7", "mk-4", "menaquinone"),
     ("vitamin d", "calcium")),
    ("boron", ("boron",),
     ("free testosterone", "testosterone", "shbg", "estradiol")),

    # Lipids & Cardiometabolic (Supplements + Rx)
    ("omega_3", ("omega-3", "omega 3", "fish oil", "epa", "dha", "krill oil", "algae oil", "icosapent", "vascepa", "lovaza"),
     ("triglycerides", "apob", "apolipoprotein b", "ldl cholesterol", "hdl cholesterol", "hs-crp", "omega-3 index")),
    ("statin", ("rosuvastatin", "crestor", "atorvastatin", "lipitor", "simvastatin", "zocor", "pravastatin", "pravachol", "pitavastatin", "lovastatin", "fluvastatin", "red yeast rice"),
     ("apolipoprotein b", "apob", "ldl cholesterol", "non-hdl cholesterol", "total cholesterol", "triglycerides", "alt", "ast", "hba1c")),
    ("ezetimibe", ("ezetimibe", "zetia"),
     ("apolipoprotein b", "apob", "ldl cholesterol", "non-hdl cholesterol", "total cholesterol")),
    ("bempedoic_acid", ("bempedoic acid", "nexletol", "nexlizet"),
     ("apolipoprotein b", "apob", "ldl cholesterol", "uric acid", "hs-crp")),
    ("pcsk9", ("evolocumab", "repatha", "alirocumab", "praluent", "inclisiran", "leqvio"),
     ("apolipoprotein b", "apob", "ldl cholesterol", "lipoprotein(a)")),
    ("bergamot", ("bergamot", "citrus bergamot"),
     ("apolipoprotein b", "apob", "ldl cholesterol", "triglycerides", "total cholesterol")),
    ("berberine", ("berberine",),
     ("hba1c", "glucose", "fasting glucose", "insulin", "apolipoprotein b", "ldl cholesterol", "triglycerides")),
    ("metformin", ("metformin", "glucophage"),
     ("hba1c", "glucose", "fasting glucose", "insulin", "vitamin b12")),
    ("glp1", ("semaglutide", "ozempic", "wegovy", "tirzepatide", "mounjaro", "zepbound", "liraglutide", "retatrutide"),
     ("hba1c", "glucose", "fasting glucose", "insulin", "triglycerides", "alt", "hs-crp")),
    ("psyllium", ("psyllium", "metamucil", "soluble fiber", "beta-glucan", "inulin"),
     ("ldl cholesterol", "apolipoprotein b", "hba1c")),
    ("niacin", ("niacin", "nicotinic acid", "vitamin b3"),
     ("hdl cholesterol", "triglycerides", "lipoprotein(a)", "ldl cholesterol", "hba1c")),
    ("chromium", ("chromium",),
     ("hba1c", "glucose", "insulin")),
    ("coq10", ("coq10", "coenzyme q10", "ubiquinol", "ubiquinone"),
     ("coq10", "hs-crp")),

    # Liver, Inflammation, Methylation, Performance, Hormones
    ("nac", ("nac", "n-acetyl cysteine", "n-acetylcysteine", "n-acetyl-cysteine"),
     ("alt", "ast", "ggt", "homocysteine")),
    ("milk_thistle", ("milk thistle", "silymarin"),
     ("alt", "ast", "ggt", "bilirubin")),
    ("tudca", ("tudca", "tauroursodeoxycholic"),
     ("alt", "ast", "ggt", "alkaline phosphatase")),
    ("curcumin", ("curcumin", "turmeric"),
     ("hs-crp", "crp", "esr")),
    ("tmg", ("tmg", "trimethylglycine", "betaine"),
     ("homocysteine",)),
    ("creatine", ("creatine",),
     ("creatinine", "egfr", "cystatin c")),
    ("taurine", ("taurine",),
     ("alt", "triglycerides", "glucose")),
    ("glycine", ("glycine",),
     ("hba1c", "glucose", "homocysteine")),
    ("ashwagandha", ("ashwagandha",),
     ("cortisol", "testosterone", "tsh")),
    ("tongkat_ali", ("tongkat ali", "eurycoma"),
     ("testosterone", "free testosterone", "shbg")),
    ("levothyroxine", ("levothyroxine", "synthroid", "tirosint", "liothyronine", "armour thyroid"),
     ("tsh", "free t4", "free t3")),
    ("testosterone_rx", ("testosterone", "trt", "enclomiphene", "clomiphene", "hcg"),
     ("testosterone", "free testosterone", "estradiol", "hematocrit", "haematocrit", "psa", "lh", "fsh", "shbg")),
    ("allopurinol", ("allopurinol", "zyloprim", "febuxostat", "tart cherry"),
     ("uric acid", "urate")),
    ("sglt2", ("empagliflozin", "jardiance", "dapagliflozin", "farxiga", "canagliflozin"),
     ("hba1c", "glucose", "egfr", "uric acid", "hematocrit")),
    ("rapamycin", ("rapamycin", "sirolimus"),
     ("hba1c", "glucose", "ldl cholesterol", "triglycerides", "wbc", "hs-crp")),
)

# Brand-name → generic CPIC drug aliases (mirrors DrugLookupCard.tsx)
DRUG_ALIASES: dict[str, str] = {
    "lipitor": "atorvastatin",
    "zocor": "simvastatin",
    "crestor": "rosuvastatin",
    "pravachol": "pravastatin",
    "plavix": "clopidogrel",
    "prilosec": "omeprazole",
    "nexium": "esomeprazole",
    "prevacid": "lansoprazole",
    "protonix": "pantoprazole",
    "advil": "ibuprofen",
    "motrin": "ibuprofen",
    "aleve": "naproxen",
    "celebrex": "celecoxib",
    "mobic": "meloxicam",
    "coumadin": "warfarin",
    "lexapro": "escitalopram",
    "celexa": "citalopram",
    "zoloft": "sertraline",
    "prozac": "fluoxetine",
    "paxil": "paroxetine",
    "elavil": "amitriptyline",
    "tylenol3": "codeine",
    "ultram": "tramadol",
    "nolvadex": "tamoxifen",
    "imuran": "azathioprine",
    "prograf": "tacrolimus",
    "zyloprim": "allopurinol",
    "tegretol": "carbamazepine",
    "dilantin": "phenytoin",
    "zofran": "ondansetron",
    "red yeast rice": "lovastatin",
}

# Canonical nutrient aliases for stack overlap detection
_NUTRIENT_CANON: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Vitamin D3", ("vitamin d3", "vitamin d", "cholecalciferol", "d3")),
    ("Vitamin K2", ("vitamin k2", "k2", "mk-7", "mk-4", "menaquinone")),
    ("Vitamin B12", ("vitamin b12", "b12", "methylcobalamin", "cyanocobalamin")),
    ("Vitamin B6", ("vitamin b6", "b6", "pyridoxine", "p-5-p", "pyridoxal")),
    ("Folate", ("folate", "folic acid", "methylfolate", "5-mthf", "l-methylfolate")),
    ("Vitamin C", ("vitamin c", "ascorbic acid")),
    ("Vitamin A", ("vitamin a", "retinol", "retinyl", "beta-carotene", "beta carotene")),
    ("Vitamin E", ("vitamin e", "tocopherol", "tocotrienol")),
    ("Magnesium", ("magnesium", "magtein")),
    ("Zinc", ("zinc",)),
    ("Copper", ("copper",)),
    ("Selenium", ("selenium", "selenomethionine")),
    ("Iron", ("iron", "ferrous", "ferric")),
    ("Calcium", ("calcium",)),
    ("Omega-3", ("omega-3", "omega 3", "fish oil", "epa", "dha")),
    ("Creatine", ("creatine",)),
    ("CoQ10", ("coq10", "coenzyme q10", "ubiquinol", "ubiquinone")),
    ("NAC", ("nac", "n-acetyl cysteine", "n-acetylcysteine")),
    ("Curcumin", ("curcumin", "turmeric")),
    ("Berberine", ("berberine",)),
    ("Glycine", ("glycine",)),
    ("Taurine", ("taurine",)),
    ("Boron", ("boron",)),
    ("Iodine", ("iodine",)),
)


def _word_match(pattern: str, text: str) -> bool:
    if not pattern or not text:
        return False
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(pattern)}(?![a-z0-9])", text, re.IGNORECASE))


def parse_json_list(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    if not raw or not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (ValueError, TypeError):
        return []


def infer_ingredient_keys(name: str, active_ingredients: Optional[list[dict]] = None) -> list[str]:
    """Match a supplement's name & active ingredients to known ingredient keys."""
    texts = [name or ""]
    for ing in active_ingredients or []:
        if isinstance(ing, dict) and isinstance(ing.get("name"), str):
            texts.append(ing["name"])
    haystack = " | ".join(t for t in texts if t)
    keys: list[str] = []
    for key, patterns, _markers in SUPPLEMENT_BIOMARKER_RULES:
        if any(_word_match(p, haystack) for p in patterns):
            if key not in keys:
                keys.append(key)
    return keys


def intake_tip_for(name: str, active_ingredients: Optional[list[dict]] = None) -> Optional[str]:
    for key in infer_ingredient_keys(name, active_ingredients):
        tip = SE.SUPPLEMENT_INTAKE_TIPS.get(key)
        if tip:
            return tip
    return None


def _canonical_nutrients_all(label: str) -> list[str]:
    out: list[str] = []
    for canon, aliases in _NUTRIENT_CANON:
        if any(_word_match(a, label) for a in aliases):
            out.append(canon)
    return out


def _norm_unit_for_overlap(unit: Any) -> Optional[str]:
    if not unit or not isinstance(unit, str):
        return None
    try:
        return S.normalize_unit(unit)
    except S.SupplementInvalid:
        return unit.strip().lower() or None


def detect_stack_overlaps(supplements: list[dict]) -> list[dict]:
    """Find active nutrients present in 2+ active supplements/medications."""
    buckets: dict[str, list[dict]] = {}
    for s in supplements:
        sid = s["id"]
        sname = s["name"]
        freq = (s.get("frequency") or "daily").strip().lower()
        is_daily = freq == "daily"
        ings = parse_json_list(s.get("active_ingredients"))
        seen_for_supp: set[str] = set()

        for ing in ings:
            if not isinstance(ing, dict) or not ing.get("name"):
                continue
            for canon in _canonical_nutrients_all(str(ing["name"])):
                if canon in seen_for_supp:
                    continue
                seen_for_supp.add(canon)
                amt = ing.get("amount")
                unit = _norm_unit_for_overlap(ing.get("unit"))
                dtext = (
                    f"{S.format_amount(float(amt))} {unit}"
                    if isinstance(amt, (int, float)) and unit
                    else None
                )
                buckets.setdefault(canon, []).append({
                    "id": sid,
                    "name": sname,
                    "amount": float(amt) if isinstance(amt, (int, float)) else None,
                    "unit": unit,
                    "dose_text": dtext,
                    "is_daily": is_daily,
                })

        # Fallback: infer ALL matching nutrients from supplement name when not already listed
        name_matches = [c for c in _canonical_nutrients_all(sname) if c not in seen_for_supp]
        for canon_from_name in name_matches:
            seen_for_supp.add(canon_from_name)
            # Only attribute the product's single headline dose when it's a single-nutrient name
            single_match = len(name_matches) == 1 and not ings
            unit = None
            total_amt: Optional[float] = None
            if single_match:
                m_amt = s.get("morning_amount")
                e_amt = s.get("evening_amount")
                unit = _norm_unit_for_overlap(s.get("dose_unit"))
                if unit and (m_amt is not None or e_amt is not None):
                    total_amt = float(m_amt or 0) + float(e_amt or 0)
                else:
                    parts = []
                    for slot in (s.get("morning_dose"), s.get("evening_dose")):
                        p = S.parse_text_dose(slot) if slot else None
                        if p:
                            parts.append(p)
                    if parts and len({u for _, u in parts}) == 1:
                        unit = _norm_unit_for_overlap(parts[0][1])
                        total_amt = sum(a for a, _ in parts)
            dtext = (
                f"{S.format_amount(total_amt)} {unit}"
                if total_amt is not None and unit
                else (s.get("morning_dose") or s.get("evening_dose") if single_match else None)
            )
            buckets.setdefault(canon_from_name, []).append({
                "id": sid,
                "name": sname,
                "amount": total_amt,
                "unit": unit,
                "dose_text": dtext,
                "is_daily": is_daily,
            })

    overlaps = []
    for ingredient, items in sorted(buckets.items()):
        if len(items) < 2:
            continue
        # Only sum to /day when EVERY item is daily and shares one normalized unit
        all_daily = all(i["is_daily"] for i in items)
        units = {i["unit"] for i in items if i["amount"] is not None and i["unit"]}
        total_text: Optional[str] = None
        if all_daily and len(units) == 1 and all(i["amount"] is not None for i in items):
            u = next(iter(units))
            total_val = sum(i["amount"] for i in items if i["amount"] is not None)
            total_text = f"{S.format_amount(total_val)} {u}/day"
        overlaps.append({
            "ingredient": ingredient,
            "items": [{"id": i["id"], "name": i["name"], "dose": i["dose_text"]} for i in items],
            "total_text": total_text,
        })
    return overlaps


# ─── Before vs. On-Supplement Lab Impact ─────────────────────────────────────


def _iso_day(v: Any) -> Optional[str]:
    if not v:
        return None
    if isinstance(v, date):
        return v.isoformat()
    return str(v)[:10]


def _biomarker_matches_aliases(biomarker_name: str, aliases: tuple[str, ...]) -> bool:
    bn = (biomarker_name or "").strip().lower()
    if not bn:
        return False
    for a in aliases:
        al = a.lower()
        if bn == al or _word_match(al, bn):
            return True
    return False


def compute_lab_impact(
    supplement_name: str,
    periods: list[dict],
    trends: list[dict],
    *,
    active_ingredients: Optional[list[dict]] = None,
    target_biomarkers: Optional[list[str]] = None,
    apoe_hidden: bool = True,
) -> list[dict]:
    """Match a supplement to relevant biomarker trends and compute before/on deltas.

    Pure function over normalized `blood_tests.load_trends()` output and the
    supplement's periods. Returns a list of biomarker impact cards.
    """
    pinned = [t.strip().lower() for t in (target_biomarkers or []) if isinstance(t, str) and t.strip()]
    pinned_set = set(pinned)

    # Collect auto-matched biomarker aliases from curated rules
    auto_aliases: list[str] = []
    haystack_texts = [supplement_name or ""]
    for ing in active_ingredients or []:
        if isinstance(ing, dict) and isinstance(ing.get("name"), str):
            haystack_texts.append(ing["name"])
    haystack = " | ".join(haystack_texts)
    for _key, patterns, markers in SUPPLEMENT_BIOMARKER_RULES:
        if any(_word_match(p, haystack) for p in patterns):
            for m in markers:
                if m not in auto_aliases:
                    auto_aliases.append(m)

    # Sort periods to determine the active (or most recent past) contiguous stint.
    # Open periods are ordered newest-start first so multiple open periods pick
    # the newest one, and an undated active period does NOT fall through to an
    # older ended stint.
    dated_periods = [
        {
            "id": p.get("id") or 0,
            "start_date": _iso_day(p.get("start_date")),
            "end_date": _iso_day(p.get("end_date")),
            "morning_dose": p.get("morning_dose"),
            "evening_dose": p.get("evening_dose"),
            "end_reason": p.get("end_reason"),
        }
        for p in periods
    ]
    open_periods = sorted(
        [p for p in dated_periods if not p["end_date"]],
        key=lambda p: (p["start_date"] or "", p["id"]),
        reverse=True,
    )
    active = open_periods[0] if open_periods else None

    def _walk_contiguous_start(anchor_start: str) -> str:
        """Walk backward across contiguous periods (gap <= 2 days) to find stint start."""
        cur = anchor_start
        closed_with_dates = sorted(
            [p for p in dated_periods if p["start_date"] and p["end_date"]],
            key=lambda p: (p["end_date"], p["start_date"]),
            reverse=True,
        )
        changed = True
        while changed:
            changed = False
            for prev in closed_with_dates:
                if prev["start_date"] >= cur:
                    continue
                try:
                    gap = (date.fromisoformat(cur) - date.fromisoformat(prev["end_date"])).days
                except ValueError:
                    continue
                if -1 <= gap <= 2:
                    cur = prev["start_date"]
                    changed = True
        return cur

    if active is not None:
        stint_end: Optional[str] = None
        stint_start = _walk_contiguous_start(active["start_date"]) if active["start_date"] else None
    else:
        # Past supplement: pick the most recent completed stint (never span an off-supplement gap)
        closed_dated = sorted(
            [p for p in dated_periods if p["start_date"] and p["end_date"]],
            key=lambda p: (p["end_date"], p["start_date"], p["id"]),
            reverse=True,
        )
        if closed_dated:
            latest_closed = closed_dated[0]
            stint_end = latest_closed["end_date"]
            stint_start = _walk_contiguous_start(latest_closed["start_date"])
        else:
            stint_start = None
            stint_end = None

    matched: list[dict] = []
    seen_names: set[str] = set()

    for trend in trends:
        bname = trend.get("biomarker_name") or ""
        if not bname:
            continue
        if apoe_hidden and DISC.mentions_apoe(bname):
            continue
        bn_lower = bname.lower()
        is_pinned = bn_lower in pinned_set
        is_auto = bool(auto_aliases) and _biomarker_matches_aliases(bname, tuple(auto_aliases))
        if not is_pinned and not is_auto:
            continue
        if bn_lower in seen_names:
            continue
        seen_names.add(bn_lower)

        pts = [
            {
                "date": _iso_day(pt.get("date")),
                "value": pt.get("value"),
                "flag": pt.get("flag"),
                "range_low": pt.get("range_low"),
                "range_high": pt.get("range_high"),
                "range_comparator": pt.get("range_comparator"),
            }
            for pt in (trend.get("data_points") or [])
            if pt.get("value") is not None and pt.get("date")
        ]
        if not pts:
            continue
        pts.sort(key=lambda x: x["date"])

        before_pt = None
        on_pt = None
        if stint_start:
            before_candidates = [pt for pt in pts if pt["date"] < stint_start]
            if before_candidates:
                before_pt = before_candidates[-1]
            on_candidates = [
                pt for pt in pts
                if pt["date"] >= stint_start and (not stint_end or pt["date"] <= stint_end)
            ]
            if on_candidates:
                on_pt = on_candidates[-1]
        latest_pt = pts[-1]

        delta = None
        pct_change = None
        if before_pt and on_pt and before_pt["value"] is not None and on_pt["value"] is not None:
            delta = round(float(on_pt["value"]) - float(before_pt["value"]), 3)
            if float(before_pt["value"]) != 0:
                pct_change = round((delta / abs(float(before_pt["value"]))) * 100.0, 1)

        matched.append({
            "biomarker_name": bname,
            "category": trend.get("category"),
            "unit": trend.get("unit"),
            "pinned": is_pinned,
            "before": before_pt,
            "on_supplement": on_pt,
            "latest": latest_pt,
            "delta": delta,
            "pct_change": pct_change,
            "stint_start": stint_start,
            "stint_end": stint_end,
            "data_points": pts,
        })

    # Pinned markers first, then markers with both before & on points, then most data points
    matched.sort(
        key=lambda m: (
            0 if m["pinned"] else 1,
            0 if (m["before"] and m["on_supplement"]) else 1,
            -len(m["data_points"]),
            m["biomarker_name"].lower(),
        )
    )
    return matched[:12]


# ─── DNA & CPIC Context Matching ─────────────────────────────────────────────


def _is_normal_phenotype(phenotype: Optional[str]) -> bool:
    raw = (phenotype or "").strip()
    if not raw:
        return False
    parts = [p.strip() for p in re.split(r"[;|]+", raw) if p.strip()]
    return bool(parts) and all(re.match(r"^(?:likely\s+)?normal\b", p, re.IGNORECASE) for p in parts)


def _is_non_normal_gene(g: dict) -> bool:
    status = (g.get("status") or "called").lower()
    if status not in ("called", "ambiguous"):
        return False
    pheno = (g.get("phenotype") or "").strip()
    if pheno:
        if re.search(r"indeterminate", pheno, re.IGNORECASE):
            return False
        return not _is_normal_phenotype(pheno)
    # Single-variant PharmCAT genes (e.g. VKORC1, IFNL3) carry no phenotype string
    # but have a called genotype_label via pgx_display.
    return pgx_display.display_fields(g).get("genotype_label") is not None


def _run_with_savepoint(conn, name: str, fn, default):
    """Run an optional DB read inside a SAVEPOINT so a SQL error on Postgres
    never aborts the caller's surrounding transaction."""
    try:
        conn.execute(f"SAVEPOINT {name}")
        val = fn()
        conn.execute(f"RELEASE SAVEPOINT {name}")
        return val
    except Exception:
        try:
            conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
            conn.execute(f"RELEASE SAVEPOINT {name}")
        except Exception:
            pass
        return default


# Map our rule ingredient keys to any alternate keys used in GENE_SUPPLEMENT_MAP
_GENE_MAP_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "vitamin_b12": ("vitamin_b12", "methylcobalamin"),
}


def _resolve_drug_candidates(name: str) -> list[str]:
    clean = (name or "").strip().lower()
    if not clean:
        return []
    out = [clean]
    compact = re.sub(r"[^a-z0-9]", "", clean)
    if compact in DRUG_ALIASES:
        out.append(DRUG_ALIASES[compact])
    for alias, generic in DRUG_ALIASES.items():
        if " " in alias and alias in clean and generic not in out:
            out.append(generic)
    for tok in re.split(r"[^a-z0-9]+", clean):
        if tok in DRUG_ALIASES and DRUG_ALIASES[tok] not in out:
            out.append(DRUG_ALIASES[tok])
    return out


def match_dna_for_stack(
    conn,
    user_id: int,
    supplements: list[dict],
) -> dict[int, list[dict]]:
    """Return {supplement_id: [context_badge, ...]} for CPIC, gene variants, and exclusions."""
    if not supplements:
        return {}

    result: dict[int, list[dict]] = {}

    # 1. PharmCAT CPIC pharmacogenes (non-normal genes + called single-variant genes)
    def _load_pgx():
        g_rows = [
            dict(r) for r in conn.execute(
                "SELECT gene, diplotype, phenotype, status, assay, n_positions_missing, missing_depth_ok "
                "FROM pharmcat_diplotypes WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        ]
        r_rows = [
            dict(r) for r in conn.execute(
                "SELECT drug, source, genes, classification, recommendation "
                "FROM pharmcat_recommendations WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        ]
        return g_rows, r_rows

    gene_rows, rec_rows = _run_with_savepoint(conn, "sp_supp_pgx", _load_pgx, ([], []))

    gene_rows = DISC.drop_apoe(gene_rows)
    rec_rows = DISC.drop_apoe(rec_rows)
    non_normal_genes = {g["gene"].upper(): g for g in gene_rows if _is_non_normal_gene(g)}

    for s in supplements:
        sid = s["id"]
        sname = (s.get("name") or "").strip()
        if len(sname) >= 4 and non_normal_genes and rec_rows:
            candidates = _resolve_drug_candidates(sname)
            seen_cpic: set[tuple[str, str]] = set()
            for rec in rec_rows:
                genes_list = [g.strip().upper() for g in re.split(r"[,;/\s]+", rec.get("genes") or "") if g.strip()]
                hit_genes = [non_normal_genes[g] for g in genes_list if g in non_normal_genes]
                if not hit_genes:
                    continue
                raw_drug = (rec.get("drug") or "").strip().lower()
                tokens = [t.strip() for t in re.split(r"[,;/]+", raw_drug) if len(t.strip()) >= 4]
                if not any(any(_word_match(tok, c) for c in candidates) for tok in tokens):
                    continue
                key = (raw_drug, ",".join(sorted(g["gene"] for g in hit_genes)))
                if key in seen_cpic:
                    continue
                seen_cpic.add(key)
                gene_summary = ", ".join(
                    f"{g['gene']} ({pgx_display.display_fields(g).get('genotype_label') or g.get('phenotype') or g.get('diplotype')})"
                    for g in hit_genes
                )
                rec_text = " ".join((rec.get("recommendation") or "").split())
                if len(rec_text) > 300:
                    cut = rec_text[:297].rsplit(" ", 1)[0].rstrip(" ,;:")
                    rec_text = (cut or rec_text[:297].rstrip()) + "…"
                detail_head = f"{rec.get('drug')}: {gene_summary}" + (
                    f" ({rec.get('classification')})" if rec.get("classification") else ""
                )
                result.setdefault(sid, []).append({
                    "kind": "cpic",
                    "gene": ", ".join(g["gene"] for g in hit_genes),
                    "label": f"CPIC · {', '.join(g['gene'] for g in hit_genes)}",
                    "detail": f"{detail_head} — {rec_text}" if rec_text else detail_head,
                    "severity": "warn",
                    "link": "/dna?tab=medications",
                })

    # 2. Genetic exclusions & Gene-Supplement variants (each guarded by SAVEPOINT)
    exclusions = _run_with_savepoint(
        conn, "sp_supp_excl", lambda: SE._detect_genetic_conditions(conn, user_id), []
    )

    def _load_gene_hits():
        hits: dict[str, list[dict]] = {}
        rsids = list(SE.GENE_SUPPLEMENT_MAP.keys())
        calls = SE._fetch_calls(conn, user_id, rsids)
        present = SE._genome_present(conn, user_id)
        confirmed = SE._confirmed_reference(conn, user_id, [r for r in rsids if r not in calls])
        for rsid, info in SE.GENE_SUPPLEMENT_MAP.items():
            copies = SE.marker_copies(info, calls.get(rsid), present, rsid in confirmed)
            need = int(info.get("min_copies", 1))
            if copies is not None and copies >= need:
                hits.setdefault(info["ingredient_key"], []).append({
                    "gene": info["gene"],
                    "rsid": rsid,
                    "copies": copies,
                    "reasoning": info["reasoning"],
                })
        return hits

    gene_hits_by_ingredient = _run_with_savepoint(conn, "sp_supp_genes", _load_gene_hits, {})

    for s in supplements:
        sid = s["id"]
        ings = parse_json_list(s.get("active_ingredients"))
        keys = infer_ingredient_keys(s.get("name") or "", ings)
        if not keys:
            continue

        # Check exclusions first
        for ex in exclusions:
            excluded = set(ex.get("excluded_supplements") or [])
            if any(k in excluded for k in keys):
                sev = ex.get("severity") if ex.get("severity") in ("info", "warn", "alert") else "alert"
                lbl = ex.get("badge_label") or (
                    f"Note · {ex.get('condition_name')}" if sev == "info" else f"Caution · {ex.get('condition_name')}"
                )
                result.setdefault(sid, []).append({
                    "kind": "exclusion",
                    "gene": ex.get("condition_name") or "Genetic note",
                    "label": lbl,
                    "detail": ex.get("exclude_reason") or "",
                    "severity": sev,
                    "link": "/dna",
                })

        # Check matching genetic variants (expanding aliases like vitamin_b12 -> methylcobalamin)
        seen_genes: set[str] = set()
        for k in keys:
            for lookup_k in _GENE_MAP_KEY_ALIASES.get(k, (k,)):
                for gh in gene_hits_by_ingredient.get(lookup_k, []):
                    if gh["gene"] in seen_genes:
                        continue
                    seen_genes.add(gh["gene"])
                    result.setdefault(sid, []).append({
                        "kind": "gene",
                        "gene": gh["gene"],
                        "label": f"DNA · {gh['gene']}",
                        "detail": gh["reasoning"],
                        "severity": "info",
                        "link": "/dna",
                    })

    return result


def load_blood_draw_dates(conn, user_id: int) -> list[dict]:
    """Distinct blood test report dates for this person, oldest first."""
    rows = conn.execute(
        """
        SELECT id, test_date, lab_name
        FROM blood_test_reports
        WHERE user_id = ? AND test_date IS NOT NULL
        ORDER BY test_date ASC, id ASC
        """,
        (user_id,),
    ).fetchall()
    by_date: dict[str, dict] = {}
    for r in rows:
        d = _iso_day(r["test_date"])
        if not d:
            continue
        if d not in by_date:
            by_date[d] = {
                "date": d,
                "report_id": int(r["id"]),
                "lab_name": r["lab_name"] if "lab_name" in r.keys() else None,
            }
    return list(by_date.values())
