"""The PGS Catalog as a table, and the rule that picks the panel from it.

Two halves. `pull()` pages https://www.pgscatalog.org/rest/score/all and
/trait/all into a dated snapshot; `store_pull()` writes one row per score
into pgs_catalog_scores (trait, sample sizes, ancestry at each stage,
publication, method, GRCh38 scoring-file URL) and records the pull. A
snapshot is also vendored under backend/data/pgs_catalog so the selection
regenerates identically without the network — the migration loads that.

The selection is the SQL view `pgs_selected` (SELECTED_VIEW_SQL), so the
rule is the same thing whether it is read from psql, the CLI or the
scorer. Its inputs are the catalog table and `pgs_overrides`; the rule:

  * development ancestry EUR, or multi-ancestry including EUR (the
    catalog's MAO class, or a mixed cohort at least 20% EUR)
  * training n >= 50,000 (GWAS n, or the development cohort for scores
    fitted on individual-level data, which the catalog records with an
    empty GWAS stage — the Privé 2022 set is the case)
  * n_variants >= 1,000
  * per EFO trait, the top 2 by training n, ties broken by n_variants,
    then pgs_id so the order is total
  * plus every `pgs_overrides` include (families kept whole for
    cross-trait comparability, and trait-coverage picks), minus every
    exclude; an include never bypasses the ancestry rule unless the
    override says `allow_ancestry_mismatch`.

`panel` is a coarse audience tag (screening / clinical / biomarker / fun)
derived from the catalog's trait categories and a short label list, so
get_prs can default to the two that matter clinically.
"""

from __future__ import annotations

import glob
import gzip
import hashlib
import json
import os
import re
import time
import urllib.request
from typing import Any, Iterable, Optional

RULE_VERSION = "2026-09-27.1"
MIN_TRAINING_N = 50_000
MIN_VARIANTS = 1_000
PER_TRAIT = 2
EUR_CLASSES = ("EUR", "multi_incl_EUR")
MULTI_MIN_EUR_SHARE = 20.0   # % of the development cohort that must be EUR for "multi-ancestry incl. EUR"
API = "https://www.pgscatalog.org/rest"
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "pgs_catalog")

DISEASE_CATEGORIES = {"Other disease", "Neurological disorder", "Cardiovascular disease",
                      "Digestive system disorder", "Immune system disorder", "Metabolic disorder",
                      "Sex-specific PGS"}
MEASUREMENT_CATEGORIES = {"Other measurement", "Hematological measurement", "Cardiovascular measurement",
                          "Lipid or lipoprotein measurement", "Body measurement", "Inflammatory measurement",
                          "Liver enzyme measurement", "Response to drug"}
FUN_CATEGORIES = {"Other trait", "Biological process"}

# Diseases with a screening or prevention pathway a clinician acts on.
CLINICAL_LABELS = ("coronary artery disease", "coronary heart disease", "myocardial infarction",
                   "type 2 diabetes", "type 1 diabetes", "atrial fibrillation", "breast carcinoma", "breast cancer",
                   "prostate carcinoma", "prostate cancer", "colorectal cancer", "colorectal carcinoma",
                   "colon cancer", "venous thromboembolism", "hypertension", "stroke", "alzheimer",
                   "melanoma", "abdominal aortic aneurysm", "glaucoma", "osteoporosis", "chronic kidney disease",
                   "heart failure", "lung carcinoma", "lung cancer", "hypercholesterolemia", "celiac",
                   "inflammatory bowel disease", "crohn", "ulcerative colitis", "hypothyroidism", "gout",
                   "obesity", "peripheral arter", "aortic stenosis", "cardiomyopathy")
# Traits that are interesting rather than medical, even when the catalog files
# them under a measurement or body category.
FUN_LABELS = ("height", "hair colo", "eye colo", "skin colo", "coffee", "tea consumption", "educational",
              "intelligence", "cognitive", "chronotype", "morning", "handedness", "freckl", "balding",
              "tanning", "risk-taking", "risk taking", "neuroticism", "extraversion", "openness",
              "conscientiousness", "agreeableness", "wellbeing", "well-being", "loneliness", "income",
              "reaction time", "musical", "sleep duration", "snoring", "bitter taste", "cilantro",
              "male-pattern", "facial", "voice", "cannabis", "smoking", "alcohol consumption", "alcohol intake",
              "physical activity", "television", "screen time", "diet", "vegetarian", "caffeine")

# Task 5 of the ticket: traits the panel must cover, by catalog label.
REQUIRED_TRAIT_LABELS = (
    "bipolar disorder", "schizophrenia", "attention deficit-hyperactivity disorder", "anxiety disorder",
    "insomnia", "migraine disorder", "Parkinson disease", "hypothyroidism", "thyrotoxicosis",
    "type 1 diabetes mellitus", "celiac disease", "ulcerative colitis", "Crohn disease",
    "rheumatoid arthritis", "psoriasis", "gout", "stroke disorder", "heart failure", "essential hypertension",
    "high density lipoprotein cholesterol measurement", "triglyceride measurement",
    "apolipoprotein B measurement", "lipoprotein A measurement", "body mass index", "HbA1c measurement",
    "metabolic dysfunction-associated steatotic liver disease", "exocrine pancreatic carcinoma",
    "lung carcinoma", "urinary bladder carcinoma", "kidney cancer", "glioma", "osteoarthritis",
    "heel bone mineral density", "Myopia", "obstructive sleep apnea syndrome",
)

# Task 3: homogeneous families, by publication and method, plus named scores.
FAMILIES = (
    {"family": "prive2022-ldpred2", "publication": "PGP000263", "method_like": "LDpred2",
     "categories": DISEASE_CATEGORIES, "reason": "Privé 2022 LDpred2 disease set (cross-trait comparability)"},
    {"family": "monti2024-ldpred2", "publication": "PGP000517", "method_like": "LDpred2",
     "reason": "Monti 2024 LDpred2 set"},
    {"family": "weissbrod2022-sbayesr", "publication": "PGP000332", "method_like": "SBayesR",
     "reason": "Weissbrod 2022 SBayesR set (biomarkers)"},
    {"family": "khera2018", "pgs_ids": ("PGS000013", "PGS000014", "PGS000015", "PGS000016", "PGS000017", "PGS000018"),
     "reason": "Khera 2018 genome-wide scores (PGS000018 is Inouye 2018 CAD, listed with them)"},
    {"family": "gigastroke", "pgs_ids": ("PGS002724",), "reason": "GIGASTROKE integrative PGS, EUR"},
    {"family": "pgc", "cohort": "PGC", "reason": "Psychiatric Genomics Consortium scores"},
    {"family": "igap", "cohort": "IGAP", "reason": "IGAP Alzheimer's disease scores"},
)
FORCE_EXCLUDE = (
    {"pgs_id": "PGS000050", "reason": "development ancestry EAS with no multi-ancestry flag; the reference is EUR"},
)


# ------------------------------------------------------------------ pull --

def pull(limit: int = 250, log=None) -> dict[str, Any]:
    """Every score and trait record from the REST API, paged. Returns the
    snapshot dict that `store_pull` and the vendored file share."""
    def page(path: str) -> list:
        out, offset = [], 0
        while True:
            url = f"{API}/{path}?limit={limit}&offset={offset}"
            data = None
            for attempt in range(4):
                try:
                    with urllib.request.urlopen(url, timeout=90) as r:
                        data = json.load(r)
                    break
                except Exception as e:  # noqa: BLE001
                    if log:
                        log(f"{url}: {e} (attempt {attempt + 1})")
                    time.sleep(3 * (attempt + 1))
            if data is None:
                raise RuntimeError(f"PGS Catalog pull failed at {url}")
            out.extend(data["results"])
            offset += limit
            if offset >= data["count"] or not data.get("next"):
                return out
    scores = page("score/all")
    traits = page("trait/all")
    return {"pulled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "n_scores": len(scores), "n_traits": len(traits), "scores": scores, "traits": traits}


def save_snapshot(snapshot: dict, path: Optional[str] = None) -> str:
    path = path or os.path.join(DATA_DIR, f"pgs_catalog_{snapshot['pulled_at'][:10]}.json.gz")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with gzip.open(path, "wt") as f:
        json.dump(snapshot, f)
    return path


def load_snapshot(path: Optional[str] = None) -> dict:
    """The vendored snapshot (newest by name) or the one at `path`."""
    if path is None:
        files = sorted(glob.glob(os.path.join(DATA_DIR, "pgs_catalog_*.json.gz")))
        if not files:
            raise FileNotFoundError("no vendored PGS Catalog snapshot under backend/data/pgs_catalog")
        path = files[-1]
    with gzip.open(path, "rt") as f:
        return json.load(f)


def snapshot_sha(snapshot: dict) -> str:
    h = hashlib.sha256()
    for s in sorted(snapshot["scores"], key=lambda x: x["id"]):
        h.update(json.dumps(s, sort_keys=True).encode())
    return h.hexdigest()[:16]


# ----------------------------------------------------------------- parse --

def ancestry_class(dist: Optional[dict]) -> str:
    """EUR / multi_incl_EUR / other / NR from a catalog ancestry
    distribution ({"EUR": 100} percentages). MAO is the catalog's own
    'multi-ancestry including European'; MAE excludes it."""
    if not dist:
        return "NR"
    present = {k for k, v in dist.items() if v and float(v) > 0}
    if not present or present <= {"NR"}:
        return "NR"
    if present - {"NR"} == {"EUR"}:
        return "EUR"
    if float(dist.get("EUR") or 0) >= MULTI_MIN_EUR_SHARE or float(dist.get("MAO") or 0) > 0:
        return "multi_incl_EUR"
    return "other"


def panel_for(trait_name: str, categories: Iterable[str]) -> str:
    cats = set(categories or ())
    label = (trait_name or "").lower()
    if any(k in label for k in FUN_LABELS):
        return "fun"
    if cats & DISEASE_CATEGORIES:
        return "clinical" if any(k in label for k in CLINICAL_LABELS) else "screening"
    if cats & MEASUREMENT_CATEGORIES:
        return "biomarker"
    # "Other trait" / "Biological process" is where the catalog files both
    # hair colour and hypoglycaemia; without a label match it reads as
    # screening rather than fun.
    return "screening"


def _cohorts(s: dict) -> list[str]:
    out = []
    for stage in ("samples_variants", "samples_training"):
        for x in s.get(stage) or []:
            for c in x.get("cohorts") or []:
                out.append(f"{c.get('name_short') or ''} {c.get('name_full') or ''}".strip())
    return out


# Trailing provenance the ontologies append: "[NCIT: P378]", "(CDISC)".
# A parenthesized tag counts only after a full stop, so "(MCH)" stays.
_SOURCE_TAG = re.compile(r"(\s*\[[^\]]*\]|(?<=\.)\s*\(\s*[A-Z]{2,}[A-Z0-9 ,:_-]*\))\s*$")


def trait_description(s: dict, traits_by_id: dict) -> Optional[str]:
    """The ontology's one-line definition of the score's primary trait, with
    the trailing source tag ("[NCIT: P378]") taken off. None when the
    ontology gives none."""
    efos = s.get("trait_efo") or []
    if not efos:
        return None
    primary = efos[0]
    text = (traits_by_id.get(primary.get("id")) or {}).get("description") or primary.get("description")
    if not text:
        return None
    while _SOURCE_TAG.search(text):
        text = _SOURCE_TAG.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def parse_score(s: dict, traits_by_id: dict) -> dict[str, Any]:
    """One catalog record → one pgs_catalog_scores row."""
    anc = s.get("ancestry_distribution") or {}
    gwas = anc.get("gwas") or {}
    dev = anc.get("dev") or {}
    ev = anc.get("eval") or {}
    efos = [t["id"] for t in s.get("trait_efo") or []]
    primary = efos[0] if efos else None
    cats = sorted({c for e in efos for c in (traits_by_id.get(e) or {}).get("trait_categories") or []})
    trait_name = (traits_by_id.get(primary) or {}).get("label") if primary else None
    trait_name = trait_name or s.get("trait_reported")
    dev_dist = dev.get("dist") or gwas.get("dist") or {}
    pub = s.get("publication") or {}
    hm38 = ((s.get("ftp_harmonized_scoring_files") or {}).get("GRCh38") or {}).get("positions")
    gwas_n = int(gwas.get("count") or 0)
    dev_n = int(dev.get("count") or 0)
    row = {
        "pgs_id": s["id"],
        "name": s.get("name"),
        "trait_efo": primary,
        "trait_efo_all": efos,
        "trait_name": trait_name,
        "trait_reported": s.get("trait_reported"),
        "trait_description": trait_description(s, traits_by_id),
        "trait_categories": cats,
        "n_variants": int(s.get("variants_number") or 0),
        "gwas_n": gwas_n,
        "dev_n": dev_n,
        "training_n": max(gwas_n, dev_n),
        "ancestry_gwas": gwas.get("dist") or {},
        "ancestry_dev": dev.get("dist") or {},
        "ancestry_eval": ev.get("dist") or {},
        "dev_ancestry_class": ancestry_class(dev_dist),
        "catalog_eval_count": int(ev.get("count") or 0),
        "publication_id": pub.get("id"),
        "first_author": pub.get("firstauthor"),
        "pmid": pub.get("PMID"),
        "doi": pub.get("doi"),
        "journal": pub.get("journal"),
        "publication": {"id": pub.get("id"), "first_author": pub.get("firstauthor"), "pmid": pub.get("PMID"),
                        "doi": pub.get("doi"), "journal": pub.get("journal"), "title": pub.get("title")},
        "method_name": s.get("method_name"),
        "method_params": s.get("method_params"),
        "scoring_file_url": hm38,
        "scoring_file_url_raw": s.get("ftp_scoring_file"),
        "genome_build": s.get("variants_genomebuild"),
        "weight_type": s.get("weight_type"),
        "cohorts": _cohorts(s),
        "date_release": s.get("date_release"),
        "panel": panel_for(trait_name, cats),
    }
    from .prs_polarity import apply_catalog_override
    return apply_catalog_override(row, traits_by_id)


def parse_snapshot(snapshot: dict) -> list[dict]:
    traits_by_id = {t["id"]: t for t in snapshot["traits"]}
    return [parse_score(s, traits_by_id) for s in snapshot["scores"]]


# ----------------------------------------------------------------- store --

_COLS = ("pgs_id", "name", "trait_efo", "trait_efo_all", "trait_name", "trait_reported", "trait_description",
         "trait_categories",
         "n_variants", "gwas_n", "dev_n", "training_n", "ancestry_gwas", "ancestry_dev", "ancestry_eval",
         "dev_ancestry_class", "catalog_eval_count", "publication_id", "first_author", "pmid", "doi", "journal",
         "publication", "method_name", "method_params", "scoring_file_url", "scoring_file_url_raw",
         "genome_build", "weight_type", "cohorts", "date_release", "panel")
_JSON_COLS = {"trait_efo_all", "trait_categories", "ancestry_gwas", "ancestry_dev", "ancestry_eval",
              "publication", "cohorts"}


def store_pull(conn, snapshot: dict, *, source: str = "api") -> dict[str, Any]:
    """Upsert every score; record the pull. Idempotent for the same snapshot."""
    sha = snapshot_sha(snapshot)
    pulled_at = snapshot["pulled_at"]
    rows = parse_snapshot(snapshot)
    cols = ", ".join(_COLS) + ", pulled_at"
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLS if c != "pgs_id") + ", pulled_at = EXCLUDED.pulled_at"
    pg_cur = getattr(conn, "_cursor", None)
    if pg_cur is not None and any("psycopg2" in c.__module__ for c in type(pg_cur).__mro__):
        from psycopg2.extras import execute_values
        # Last-write-wins dedupe by pgs_id so a duplicate in a live paginated pull
        # never triggers CardinalityViolation inside a single INSERT .. ON CONFLICT batch.
        deduped = list({r["pgs_id"]: r for r in rows}.values())
        batch = [
            tuple(json.dumps(r[c]) if c in _JSON_COLS else r[c] for c in _COLS) + (pulled_at,)
            for r in deduped
        ]
        if batch:
            execute_values(
                pg_cur,
                f"INSERT INTO pgs_catalog_scores ({cols}) VALUES %s "
                f"ON CONFLICT (pgs_id) DO UPDATE SET {updates}",
                batch,
                page_size=500,
            )
    else:
        marks = ", ".join("?" for _ in _COLS) + ", ?"
        for r in rows:
            vals = [json.dumps(r[c]) if c in _JSON_COLS else r[c] for c in _COLS] + [pulled_at]
            conn.execute(f"INSERT INTO pgs_catalog_scores ({cols}) VALUES ({marks}) "
                         f"ON CONFLICT (pgs_id) DO UPDATE SET {updates}", vals)
    conn.execute("INSERT INTO pgs_catalog_pulls (pulled_at, source, n_scores, n_traits, snapshot_sha, rule_version) "
                 "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (snapshot_sha) DO UPDATE SET pulled_at = EXCLUDED.pulled_at",
                 [pulled_at, source, len(rows), len(snapshot["traits"]), sha, RULE_VERSION])
    seed_overrides(conn, rows, snapshot)
    conn.commit()
    return {"pulled_at": pulled_at, "n_scores": len(rows), "n_traits": len(snapshot["traits"]), "snapshot_sha": sha}


# ------------------------------------------------------------- overrides --

def family_members(rows: list[dict]) -> list[dict]:
    """(pgs_id, family, reason) for every FAMILIES entry, resolved against
    the parsed catalog rows — deterministic for a given snapshot."""
    out = []
    for fam in FAMILIES:
        for r in rows:
            if "pgs_ids" in fam:
                if r["pgs_id"] not in fam["pgs_ids"]:
                    continue
            elif "publication" in fam:
                if r["publication_id"] != fam["publication"]:
                    continue
                if fam.get("method_like") and fam["method_like"].lower() not in (r["method_name"] or "").lower():
                    continue
                if fam.get("categories") and not (set(r["trait_categories"]) & fam["categories"]):
                    continue
            elif "cohort" in fam:
                if not any(fam["cohort"] in c for c in r["cohorts"]):
                    continue
            else:
                continue
            out.append({"pgs_id": r["pgs_id"], "family": fam["family"], "reason": fam["reason"]})
    return out


def rule_selected_ids(rows: list[dict]) -> dict[str, int]:
    """The rule half of the selection in Python: pgs_id → best rank. The
    SQL view is the implementation the app uses; this mirrors it so the
    trait-coverage picks can be computed at seed time and the test can
    hold the two to the same numbers."""
    by_trait: dict[str, list[dict]] = {}
    for r in rows:
        if r["dev_ancestry_class"] not in EUR_CLASSES or r["training_n"] < MIN_TRAINING_N \
                or r["n_variants"] < MIN_VARIANTS or not r["scoring_file_url"]:
            continue
        for efo in r["trait_efo_all"]:
            by_trait.setdefault(efo, []).append(r)
    best: dict[str, int] = {}
    for efo, cands in by_trait.items():
        cands.sort(key=lambda r: (-r["training_n"], -r["n_variants"], r["pgs_id"]))
        for rank, r in enumerate(cands[:PER_TRAIT], start=1):
            best[r["pgs_id"]] = min(best.get(r["pgs_id"], rank), rank)
    return best


def coverage_picks(rows: list[dict], snapshot: dict, already: set[str]) -> list[dict]:
    """For each REQUIRED_TRAIT_LABELS entry with no selected score, the best
    candidate: EUR-class and thresholds first; failing that the best
    EUR-class score of any size, with the relaxation in the reason."""
    label_to_efo = {t["label"].lower(): t["id"] for t in snapshot["traits"]}
    picks = []
    for label in REQUIRED_TRAIT_LABELS:
        efo = label_to_efo.get(label.lower())
        if not efo:
            picks.append({"pgs_id": None, "family": "trait-coverage", "reason": f"{label}: no catalog trait with that label"})
            continue
        with_trait = [r for r in rows if efo in r["trait_efo_all"] and r["scoring_file_url"]]
        if any(r["pgs_id"] in already for r in with_trait):
            continue
        eur = [r for r in with_trait if r["dev_ancestry_class"] in EUR_CLASSES]
        strict = [r for r in eur if r["training_n"] >= MIN_TRAINING_N and r["n_variants"] >= MIN_VARIANTS]
        pool, note = (strict, "") if strict else (eur, "; thresholds relaxed, nothing EUR-trained meets them")
        if not pool:
            picks.append({"pgs_id": None, "family": "trait-coverage", "reason": f"{label}: no EUR-trained score in the catalog"})
            continue
        pool.sort(key=lambda r: (-r["training_n"], -r["n_variants"], r["pgs_id"]))
        r = pool[0]
        picks.append({"pgs_id": r["pgs_id"], "family": "trait-coverage", "reason": f"required trait: {label}{note}"})
        already.add(r["pgs_id"])
    return picks


def seed_overrides(conn, rows: list[dict], snapshot: dict) -> dict[str, int]:
    """Write the ticket's forced includes and excludes as seeded override
    rows. Seeded rows are rewritten on every pull (so a re-pull keeps
    families whole); rows someone added by hand (seeded = FALSE) are
    never touched. Gaps in required-trait coverage are logged as rows
    with a NULL pgs_id so they are visible, not silent."""
    conn.execute("DELETE FROM pgs_overrides WHERE seeded")
    n_inc = n_exc = n_gap = 0
    seen: set[str] = set()
    manual_excluded = {r["pgs_id"] for r in conn.execute(
        "SELECT pgs_id FROM pgs_overrides WHERE NOT seeded AND action = 'exclude'").fetchall()}
    for m in family_members(rows):
        if m["pgs_id"] in seen or m["pgs_id"] in manual_excluded:
            continue
        seen.add(m["pgs_id"])
        conn.execute("INSERT INTO pgs_overrides (pgs_id, action, family, reason, seeded) VALUES (?, 'include', ?, ?, TRUE) "
                     "ON CONFLICT (pgs_id) DO NOTHING", [m["pgs_id"], m["family"], m["reason"]])
        n_inc += 1
    already = set(rule_selected_ids(rows)) | seen
    for p in coverage_picks(rows, snapshot, already):
        if p["pgs_id"] is None:
            conn.execute("INSERT INTO pgs_override_gaps (family, reason, rule_version) VALUES (?, ?, ?)",
                         [p["family"], p["reason"], RULE_VERSION])
            n_gap += 1
            continue
        if p["pgs_id"] in seen or p["pgs_id"] in manual_excluded:
            continue
        seen.add(p["pgs_id"])
        conn.execute("INSERT INTO pgs_overrides (pgs_id, action, family, reason, seeded) VALUES (?, 'include', ?, ?, TRUE) "
                     "ON CONFLICT (pgs_id) DO NOTHING", [p["pgs_id"], p["family"], p["reason"]])
        n_inc += 1
    for x in FORCE_EXCLUDE:
        conn.execute("INSERT INTO pgs_overrides (pgs_id, action, family, reason, seeded) VALUES (?, 'exclude', 'ancestry-mismatch', ?, TRUE) "
                     "ON CONFLICT (pgs_id) DO UPDATE SET action = 'exclude', reason = EXCLUDED.reason, seeded = TRUE",
                     [x["pgs_id"], x["reason"]])
        n_exc += 1
    return {"includes": n_inc, "excludes": n_exc, "gaps": n_gap}


# ------------------------------------------------------------------ view --

SELECTED_VIEW_SQL = f"""
CREATE OR REPLACE VIEW pgs_selected AS
WITH cand AS (
    SELECT c.pgs_id, t.efo AS trait_efo,
           ROW_NUMBER() OVER (PARTITION BY t.efo ORDER BY c.training_n DESC, c.n_variants DESC, c.pgs_id) AS rank_in_trait
    FROM pgs_catalog_scores c
    CROSS JOIN LATERAL jsonb_array_elements_text(c.trait_efo_all) AS t(efo)
    WHERE c.dev_ancestry_class IN ('EUR', 'multi_incl_EUR')
      AND c.training_n >= {MIN_TRAINING_N}
      AND c.n_variants >= {MIN_VARIANTS}
      AND c.scoring_file_url IS NOT NULL
),
by_rule AS (
    SELECT pgs_id, MIN(rank_in_trait) AS rank_in_trait
    FROM cand WHERE rank_in_trait <= {PER_TRAIT} GROUP BY pgs_id
)
SELECT c.pgs_id, c.trait_efo, c.trait_name, c.trait_efo_all, c.trait_categories,
       COALESCE(o.panel, c.panel) AS panel,
       c.n_variants, c.gwas_n, c.dev_n, c.training_n, c.dev_ancestry_class, c.ancestry_dev, c.ancestry_gwas,
       c.catalog_eval_count, c.publication, c.first_author, c.pmid, c.method_name, c.scoring_file_url,
       c.pulled_at,
       CASE WHEN r.pgs_id IS NOT NULL THEN 'rule' ELSE 'override' END AS selected_by,
       r.rank_in_trait, o.family, o.reason AS override_reason,
       '{RULE_VERSION}' AS rule_version
FROM pgs_catalog_scores c
LEFT JOIN by_rule r ON r.pgs_id = c.pgs_id
LEFT JOIN pgs_overrides o ON o.pgs_id = c.pgs_id
WHERE (r.pgs_id IS NOT NULL OR o.action = 'include')
  AND COALESCE(o.action, '') <> 'exclude'
  AND (c.dev_ancestry_class IN ('EUR', 'multi_incl_EUR') OR COALESCE(o.allow_ancestry_mismatch, FALSE))
  AND c.scoring_file_url IS NOT NULL
ORDER BY c.pgs_id
"""


def selected(conn) -> list[dict]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM pgs_selected").fetchall()]
    for r in rows:
        for k in ("trait_efo_all", "trait_categories", "ancestry_dev", "ancestry_gwas", "publication"):
            if isinstance(r.get(k), str):
                try:
                    r[k] = json.loads(r[k])
                except Exception:
                    pass
    return rows


def selection_summary(conn) -> dict[str, Any]:
    rows = selected(conn)
    by_panel: dict[str, int] = {}
    by_sel: dict[str, int] = {}
    for r in rows:
        by_panel[r["panel"]] = by_panel.get(r["panel"], 0) + 1
        key = r["selected_by"] if r["selected_by"] == "rule" else f"override:{r.get('family')}"
        by_sel[key] = by_sel.get(key, 0) + 1
    gaps = [dict(g) for g in conn.execute("SELECT reason FROM pgs_override_gaps WHERE rule_version = ?", [RULE_VERSION]).fetchall()]
    pull = conn.execute("SELECT pulled_at, n_scores, snapshot_sha FROM pgs_catalog_pulls ORDER BY pulled_at DESC LIMIT 1").fetchone()
    return {"n_selected": len(rows), "by_panel": by_panel, "by_selected": by_sel, "n_variants_total": sum(r["n_variants"] for r in rows),
            "traits": len({r["trait_efo"] for r in rows}), "gaps": [g["reason"] for g in gaps],
            "pull": dict(pull) if pull else None, "rule_version": RULE_VERSION}


def selection_hash(conn) -> str:
    """Identity of the selected set: ids and scoring-file URLs, so a
    changed pull or override changes the scoring config hash."""
    h = hashlib.sha256(RULE_VERSION.encode())
    for r in conn.execute("SELECT pgs_id, scoring_file_url FROM pgs_selected ORDER BY pgs_id").fetchall():
        h.update(f"{r['pgs_id']}|{r['scoring_file_url']}".encode())
    return h.hexdigest()[:16]
