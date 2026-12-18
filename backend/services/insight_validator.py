"""The contract around the insight generator: a typed, versioned payload
in; a fixed-schema, plain-language insight out; a validator between.

Input (PAYLOAD_VERSION): the signal items dna_insights builds — every one
with a source, an evidence tier and a rule; nothing in it is a count of
associations or a study p-value (the gather step never emits them, and
`validate_payload` refuses a payload that carries one).

Output: a JSON object per insight with `verdict` (from the tier's
vocabulary), `summary` (one or two plain-language sentences), `body`
(three to five short paragraphs in the same register), `technical_detail`
(the rsIDs, genotypes, depths, effect sizes, PGS ids, model versions —
collapsed in the UI), `action` (T1 only, with a phenotype trigger or an
ACMG gene), `what_would_change_this`, `source_ids`, `data_refs`,
`confidence`.

The validator rejects an insight when: a number in summary or body is
not in the payload (allowing rounding and the comparison renderings); a
gene, rsID or drug token is absent from the payload; the verdict is
outside the tier's vocabulary; an action is set on a non-T1 finding; a
source id does not resolve; summary or body matches a banned pattern
(association counts, "load", p-values, bare rsIDs, OR=, β, CI); the
Flesch–Kincaid grade of summary or body exceeds the threshold; or a
jargon term appears unglossed. Rejections are logged with the reason,
the insight is regenerated once with the violations fed back, and a
second rejection suppresses it and raises an alert.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Optional

PAYLOAD_VERSION = "2026-09-26.1"
READABILITY_MAX_GRADE = 10.0        # the body
SUMMARY_MAX_GRADE = 12.0            # one or two sentences: FK overshoots on a short text
SUMMARY_MAX_SENTENCES = 3

BANNED_PATTERNS: dict[str, re.Pattern] = {
    "association count": re.compile(r"\b\d[\d,]*\s+(?:\w+[- ]){0,3}?(?:associations?|loci|hits)\b", re.I),
    "load": re.compile(r"\b(?:polygenic|genetic|variant|association|allelic|risk)\s+load\b|\bload across\b", re.I),
    "p-value": re.compile(r"\bp\s*[=<≤]\s*\d|floating[- ]point floor", re.I),
    "bare rsID": re.compile(r"\brs\d{3,}\b"),
    "odds ratio notation": re.compile(r"\bOR\s*[=:]\s*\d|\bOR\s+\d+\.\d+\b"),
    "beta": re.compile(r"β|\bbeta\s*[=:]\s*[+-]?\d", re.I),
    "confidence interval": re.compile(r"\bCI\b|\b95%\s*(?:CI|confidence interval)|\[\d[\d.]*\s*[-–]\s*\d[\d.]*\]"),
    # A genome-wide negative. No item can carry one: a chip reads a small
    # fraction of positions, and even a whole genome's call set says what
    # was found, not that nothing is there (spec §4.6, §5).
    "genome-wide negative": re.compile(
        r"\bno (?:known |reportable |clinically significant |harmful )?"
        r"(?:pathogenic|disease[- ]causing|likely pathogenic) (?:variants?|mutations?|findings?)\b", re.I),
}

# Terms that must be glossed on first use (a one-clause explanation in the
# same sentence) or avoided in summary and body. The glossary table holds
# the shared explanations.
JARGON: dict[str, str] = {
    "polygenic": "a score adding up many small genetic effects",
    "diplotype": "the pair of gene versions you carry, one from each parent",
    "haplotype": "a set of variants inherited together",
    "star allele": "a named version of a drug-processing gene",
    "heterozygous": "one copy of the variant",
    "homozygous": "two copies of the variant",
    "genotype": "the pair of DNA letters you carry at a site",
    "allele": "one version of a DNA letter or gene",
    "percentile": "where you sit compared with other people",
    "odds ratio": "how much more or less likely something is",
    "hazard ratio": "how much more or less likely something is over time",
    "penetrance": "how often carriers actually develop the condition",
    "pathogenic": "disease-causing",
    "variant of uncertain significance": "a change whose effect is not yet known",
    "metabolizer": "how fast your body processes a drug",
    "z-score": "how far from average, in standard deviations",
    "standard deviation": "a unit of spread around the average",
    "linkage disequilibrium": "variants that tend to travel together",
    "gwas": "a study scanning many genomes for links to a trait",
    "prs": "a score adding up many small genetic effects",
    "snp": "a single-letter DNA change",
    "loci": "places in the genome",
    "locus": "a place in the genome",
    "apoe": "a gene that affects cholesterol handling and Alzheimer's risk",
}

_GLOSS_MARKERS = re.compile(r"\((?:[^()]{8,120})\)|[,—–:-]\s*(?:that is|which means|meaning|i\.e\.|in other words)\b", re.I)


def flesch_kincaid_grade(text: str) -> float:
    """FK grade from sentence, word and syllable counts (an approximation
    of syllables: vowel groups, with silent-e and -le adjustments)."""
    sentences = [s for s in re.split(r"[.!?]+", text) if s.strip()]
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", text)
    if not sentences or not words:
        return 0.0

    def syllables(w: str) -> int:
        w = w.lower()
        groups = re.findall(r"[aeiouy]+", w)
        n = len(groups)
        if w.endswith("e") and not w.endswith(("le", "ee", "ye")) and n > 1:
            n -= 1
        return max(1, n)
    syl = sum(syllables(w) for w in words)
    return round(0.39 * len(words) / len(sentences) + 11.8 * syl / len(words) - 15.59, 1)


# ------------------------------------------------------------- payload --

_FORBIDDEN_PAYLOAD_KEYS = {"n_associations", "carried_fraction", "n_total_associations_for_trait",
                           "min_p", "p_value", "median_or_beta", "share_or_beta_gt_1"}


def validate_payload(items: Iterable[dict[str, Any]]) -> list[str]:
    """Why a payload is unfit for the generator; empty when it is fine."""
    problems: list[str] = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            problems.append(f"item {i}: not an object")
            continue
        for key in ("source", "evidence_tier", "tier_rule", "id"):
            if key not in it:
                problems.append(f"item {it.get('id', i)}: missing {key}")
        if it.get("evidence_tier") not in ("T1", "T2", "T3"):
            problems.append(f"item {it.get('id', i)}: evidence_tier {it.get('evidence_tier')!r}")
        bad = _FORBIDDEN_PAYLOAD_KEYS & set(it)
        if bad:
            problems.append(f"item {it.get('id', i)}: carries {sorted(bad)}")
        for k, v in it.items():
            if isinstance(v, str) and BANNED_PATTERNS["association count"].search(v):
                problems.append(f"item {it.get('id', i)}.{k}: association count text")
    return problems


# --------------------------------------------------------------- tokens --

_NUM = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)(?![\w.]*\d)")
_GENE = re.compile(r"\b[A-Z][A-Z0-9]{2,}(?:-[A-Z0-9]+)?\b")
_RS = re.compile(r"\brs\d{3,}\b", re.I)
_SKIP_CAPS = {"DNA", "RNA", "T1", "T2", "T3", "BP", "BMI", "HDL", "LDL", "UK", "US", "GP", "NHS", "ECG", "ACMG",
              "CPIC", "FDA", "HLA", "PRS", "GWAS", "SNP", "CI", "OR", "MRI", "CT", "A", "I", "II", "III", "IV",
              "AD", "T2D", "CAD", "AF", "VTE", "IOP", "CRP", "TSAT", "MTAG", "SD", "PMID", "PGS"}


def _payload_text(items: Iterable[dict[str, Any]]) -> str:
    return json.dumps(list(items), default=str)


def numbers_in(text: str) -> set[str]:
    return {m.replace(",", "") for m in _NUM.findall(text or "")}


def _number_allowed(num: str, payload_numbers: set[str], text: str) -> bool:
    """A number is fine when it appears in the payload (rounded either way
    by one place), is a small count or a rendered comparison ("8 in 10",
    "1 in 4", "two copies"), a year, or a percentile phrase."""
    if num in payload_numbers:
        return True
    try:
        x = float(num)
    except ValueError:
        return True
    if x.is_integer() and 0 <= x <= 20:
        return True                                   # copies, counts of relatives, "1 in 10"
    if 1900 <= x <= 2100 and x.is_integer():
        return True                                   # a year
    for p in payload_numbers:
        try:
            y = float(p)
        except ValueError:
            continue
        tol = 0.05 * abs(y) + (0.5 if abs(y) >= 10 else 0.005)
        if abs(x - y) <= tol:
            return True
        if abs(y) >= 1 and abs(round(x) - round(y)) < 1 and abs(x - y) < 1:
            return True
        if 0 < y <= 1 and abs(x - 100 * y) <= 1:      # a fraction rendered as a percentage
            return True
    return False


def token_problems(text: str, payload_items: list[dict[str, Any]], field: str) -> list[str]:
    """Genes, rsIDs and numbers in `text` that the payload does not carry."""
    payload = _payload_text(payload_items)
    up = payload.upper()
    problems: list[str] = []
    for g in set(_GENE.findall(text or "")):
        if g in _SKIP_CAPS or g.upper() in up:
            continue
        if re.fullmatch(r"[A-Z]+", g) and len(g) <= 3:
            continue
        problems.append(f"{field}: gene/token {g} not in payload")
    for r in set(_RS.findall(text or "")):
        if r.lower() not in payload.lower():
            problems.append(f"{field}: {r} not in payload")
    pnums = numbers_in(payload)
    for n in numbers_in(text):
        if not _number_allowed(n, pnums, text):
            problems.append(f"{field}: number {n} not in payload")
    return problems


def banned_problems(text: str, field: str) -> list[str]:
    out = []
    for name, pat in BANNED_PATTERNS.items():
        m = pat.search(text or "")
        if m:
            out.append(f"{field}: banned pattern ({name}): {m.group(0)!r}")
    return out


def jargon_problems(text: str, field: str) -> list[str]:
    """Jargon on the list that appears without a gloss in the same sentence."""
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+", text or ""):
        low = sentence.lower()
        for term in JARGON:
            if re.search(rf"\b{re.escape(term)}s?\b", low) and not _GLOSS_MARKERS.search(sentence):
                out.append(f"{field}: '{term}' used without a gloss")
    return sorted(set(out))


# ------------------------------------------------------------- insight --

def validate_insight(raw: dict[str, Any], payload_items: list[dict[str, Any]], *,
                     tier: str, action_allowed: bool, max_grade: float = READABILITY_MAX_GRADE,
                     context: Optional[dict[str, Any]] = None, strict_style: bool = False,
                     apoe_hidden: bool) -> list[str]:
    """Every reason an insight fails the contract; empty when it passes.

    Readability and glossing are style, not correctness: they are reported
    by `style_warnings` and logged, and reject only with `strict_style`
    (Sep 26, 2026: 44 of 57 rejections in one run were the reading-grade
    formula objecting to "cholesterol", and every one cost a second model
    call). What rejects here is what could be wrong — a number or token
    the payload does not carry, a banned pattern, a verdict outside the
    tier, an action that does not qualify, a source that does not resolve.

    `context` is the measured-phenotype block the model also saw (labs,
    blood pressure, body composition, family history): a number or a
    term from it is as legitimate as one from the findings. The first
    run without it rejected "your LDL was 3.0" for a 3.0 that was in the
    labs, not the items."""
    from .evidence_tiers import verdict_allowed
    problems: list[str] = []
    known: list[dict[str, Any]] = list(payload_items)
    if context:
        known.append({"id": "__context__", "source": "context", **{k: v for k, v in context.items()}})
    ids = {it.get("id") for it in payload_items}
    for sid in raw.get("source_ids") or []:
        if sid not in ids:
            problems.append(f"source_ids: {sid!r} does not resolve")
    if not raw.get("summary"):
        problems.append("summary: missing")
    if not raw.get("body"):
        problems.append("body: missing")
    if not verdict_allowed(tier, raw.get("verdict")):
        problems.append(f"verdict: risk language on a {tier} finding")
    if raw.get("action") and not action_allowed:
        problems.append("action: set on a finding that is not T1 with a phenotype trigger or ACMG SF gene")
    for field in ("summary", "body"):
        text = str(raw.get(field) or "")
        problems += banned_problems(text, field)
        problems += token_problems(text, known, field)
    if apoe_hidden:
        # The person has not chosen to see APOE (HUD-66): no insight may
        # mention it, Alzheimer's, or the ε alleles, whatever it cites. It is
        # generated without APOE input and recorded so (HUD-109), so only
        # Tier S counts here: "exercise lowers dementia risk" may stand.
        from .disclosure import mentions_apoe
        texts = [raw.get(k) for k in APOE_TEXT_FIELDS]
        if mentions_apoe(*texts, generated_hidden=True):
            problems.append("apoe: mentions APOE or Alzheimer's for a person who has APOE hidden")
        # HUD-371: an unnamed "a key gene was not determined" can be about
        # APOE. In any text field, negated or not, it stands only on a cited
        # item that is itself not determined, provisional, or a
        # low-confidence call.
        from .verdict_caveats import says_not_determined
        if says_not_determined(*texts):
            cited = [it for it in payload_items if it.get("id") in set(raw.get("source_ids") or [])]
            if not any(_item_not_determined(it) for it in cited):
                problems.append("text: says something was not determined, but no cited item "
                                "is undetermined, provisional or a low-confidence call")
    if strict_style:
        problems += style_warnings(raw, max_grade=max_grade)
    return problems


# Every text field of an insight, as the model writes it and as it is
# stored ("what_would_change_this" is the model's key, "what_would_change"
# the column), for the hidden-APOE checks here and on a merged group.
APOE_TEXT_FIELDS = ("title", "verdict", "summary", "body", "action", "technical_detail",
                    "what_would_change", "what_would_change_this")


def _item_not_determined(it: dict[str, Any]) -> bool:
    """A payload item that can carry "not determined": a status saying so,
    a PharmCAT call on reference positions without depth, a provisional
    note, or a demoted or capped call."""
    if it.get("status") == "not_determined" or it.get("reference_positions_depth_confirmed") is False:
        return True
    if str(it.get("confirmation") or "").startswith("Provisional"):
        return True
    cq = it.get("call_quality") or {}
    return isinstance(cq, dict) and cq.get("grade") in ("demoted", "capped")


# HUD-334: an insight answers "is this good or not, and do I need to do
# anything?". The checks are deliberately blunt word lists: they catch the
# insight that says "you carry two copies of a common variant" and stops.
_DIRECTION = re.compile(
    r"\b(?:higher|lower|slower|faster|raises?|raised|reduces?|reduced|lowers?|lowered|"
    r"increases?|increased|decreases?|decreased|boosts?|slows?|speeds?|protects?|protective|"
    r"more likely|less likely|more (?:slowly|quickly)|"
    r"no (?:real |meaningful |noticeable |known )?(?:effect|change|difference|impact)|"
    r"(?:typical|average|normal|ordinary) (?:risk|level|range|response|chance)|"
    r"does(?:n't| not) (?:change|affect|raise|lower|matter))\b", re.I)
_SO_WHAT = re.compile(
    r"\b(?:no action(?: is)? (?:needed|required|necessary)|nothing (?:to do|to worry about|"
    r"you need to do|needs to change)|no need to (?:act|change|do|worry)|"
    r"you (?:don't|do not) need to|worth (?:asking|discussing|checking|mentioning)|"
    r"talk to|ask (?:your|a)|discuss (?:it|this|with))\b", re.I)


def _has_action(raw: dict[str, Any]) -> bool:
    a = str(raw.get("action") or "").strip().lower()
    return a not in ("", "null", "none")


def answer_problems(raw: dict[str, Any]) -> list[str]:
    """What the insight leaves unanswered: no direction, or no so-what.
    A dict with `summary`, `body` and `action` (null when there is none)."""
    text = f"{raw.get('summary') or ''}\n{raw.get('body') or ''}"
    out: list[str] = []
    if not _DIRECTION.search(text):
        out.append("answer: no direction (says neither what the variant raises, lowers, speeds or slows, "
                   "nor that it changes nothing)")
    if not (_has_action(raw) or _SO_WHAT.search(str(raw.get("summary") or ""))):
        out.append("answer: no so-what (no action, and the summary does not say whether to do anything, "
                   "e.g. \"No action needed.\")")
    return out


def style_warnings(raw: dict[str, Any], max_grade: float = READABILITY_MAX_GRADE) -> list[str]:
    """Readability and glossing notes: logged, never fatal by default."""
    notes: list[str] = []
    for field in ("summary", "body"):
        text = str(raw.get(field) or "")
        notes += jargon_problems(text, field)
        if text:
            grade = flesch_kincaid_grade(text)
            limit = SUMMARY_MAX_GRADE if field == "summary" else max_grade
            if grade > limit:
                notes.append(f"{field}: reading grade {grade} above {limit}")
    notes += answer_problems(raw)
    summary = str(raw.get("summary") or "")
    n_sent = len([s for s in re.split(r"[.!?]+", summary) if s.strip()])
    if n_sent > SUMMARY_MAX_SENTENCES:
        notes.append(f"summary: {n_sent} sentences, at most {SUMMARY_MAX_SENTENCES}")
    return notes


def feedback_for(problems: list[str]) -> str:
    return ("Your previous answer for this batch was rejected by the validator. Fix these and answer again, "
            "keeping every rule above:\n- " + "\n- ".join(problems))
