"""A verdict carries its own caveat (HUD-371).

The verdict is the line people scan, and search results, MCP answers and
the doctor summary can show it with nothing else. When the lead (`summary`)
or the cited sources say a result is unconfirmed, rests on a site that was
not determined or was called with low confidence, or carries a
recommendation that isn't confirmed, a verdict without that qualifier reads
stronger than the finding is.

The prompt asks the model to put the qualifier in the verdict. This module
is the deterministic check behind it: it finds the kinds of qualifier the
lead or the sources carry, and appends a short standard one to the verdict
for each kind the verdict lacks. It never rewords the verdict; it only adds
"; <qualifier>" at the end, and a verdict that already says it is left as
it is, so running it twice changes nothing.

Kinds:
  confirm         a clinical test is still needed to confirm (a rare P/LP
                  call, a genotyping-chip call, a chip PGx call). Any one
                  cited source carrying it is enough.
  site            a key site was not determined (APOE not determined, PGx
                  positions filled as reference without depth): any one
                  source. Or the insight rests on a low-confidence call
                  (call_quality demoted/capped): only when every source at
                  the insight's best evidence tier is one, the same "what
                  the strongest support allows" reading as _union_cap.
                  Not determined wins over low confidence, from the lead
                  and from the sources alike.
  recommendation  the recommendation isn't confirmed (lead text only: no
                  source field says it)

The lead is read clause by clause, and a clause negated just before the
match ("no clinical test is needed to confirm", "nothing here is
low-confidence") does not count; neither does a past confirmation ("was
confirmed by a clinical test"), only a forward-pointing one ("is needed to
confirm", "should be confirmed"). When the person has APOE hidden, the site
kind comes from the cited sources only, never the lead: an unnamed "a key
gene was not determined" there can be about APOE (HUD-66, HUD-109).

It reads source entries in their stored shape (`_source_entry` output).
It runs only at generation (_clean_insight, _merge_groups), never on rows
already in the table. The prompt version is unchanged. New insights
carry the caveats, and the ones already stored change only at their next
regeneration, which is the user's call: the operator's Regenerate, a new
genome import for that person, or a version bump
(test_pipeline_version_pins).

Pure: no database, no network.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional

CONFIRM, SITE, RECOMMENDATION = "confirm", "site", "recommendation"
KINDS = (CONFIRM, SITE, RECOMMENDATION)

# The standard qualifier per kind. `site` has two: a site with no call is
# not the same statement as a site called with low confidence.
QUALIFIER = {
    CONFIRM: "needs clinical confirmation",
    SITE: "key site not determined",
    RECOMMENDATION: "recommendation unconfirmed",
}
LOW_CONFIDENCE_QUALIFIER = "low-confidence call"

# Stored evidence kinds (the source entry's "tier") that carry a qualifier.
# Kept as literals so this module imports nothing; the test pins them to
# the constants in dna_insights.
_CHIP_PGX_KIND = "guideline (array genotype, not clinically confirmed)"
_PGX_UNCONFIRMED_POSITIONS_KIND = "guideline (reference positions unconfirmed)"
# The `confirmation` a PharmCAT call on reference-filled positions carries
# (dna_insights.PGX_REFERENCE_UNCONFIRMED_LABEL): a site that was assumed,
# not read, so the site kind rather than "needs clinical confirmation".
_PGX_PROVISIONAL_CONFIRMATION = ("Provisional · some positions assumed reference without "
                                 "read-depth confirmation")
_LOW_GRADES = ("demoted", "capped")
_TIER_RANK = {"T1": 0, "T2": 1, "T3": 2}

# ─── What already counts as the qualifier in a verdict ──────────────────────

_VERDICT_HAS_REC = re.compile(
    r"\b(?:recommendations?|guidance|advice)\b[^;,.]{0,30}?\b(?:unconfirmed|not\s+(?:yet\s+)?confirmed)\b"
    r"|\bunconfirmed\s+(?:recommendations?|guidance|advice)\b", re.IGNORECASE)
_VERDICT_HAS_CONFIRM = re.compile(
    r"\bunconfirmed\b|\bnot\s+(?:yet\s+)?(?:clinically\s+)?confirmed\b"
    r"|\bneeds?\s+(?:a\s+)?(?:clinical\s+)?(?:confirmation|confirming|test)\b"
    r"|\bconfirmation\s+(?:needed|required|pending)\b|\bto\s+be\s+confirmed\b|\bunverified\b",
    re.IGNORECASE)
_VERDICT_HAS_SITE = re.compile(
    r"\bnot\s+determined\b(?!\s+by\b)|\bundetermined\b|\bindeterminate\b|\blow[- ]confidence\b"
    r"|\bnot\s+called\b|\bno\s+call\b|\buncertain[- ]call\b|\bprovisional\b|\bunresolved\b",
    re.IGNORECASE)


def _verdict_has(kind: str, verdict: str) -> bool:
    if kind == RECOMMENDATION:
        return bool(_VERDICT_HAS_REC.search(verdict))
    if kind == CONFIRM:
        # "recommendation unconfirmed" is the other kind's caveat; it says
        # nothing about whether the call itself is confirmed.
        return bool(_VERDICT_HAS_CONFIRM.search(_VERDICT_HAS_REC.sub(" ", verdict)))
    return bool(_VERDICT_HAS_SITE.search(verdict))


# ─── What in the lead says a qualifier applies ──────────────────────────────

_NEG = r"(?:isn['’]t|is\s+not|aren['’]t|are\s+not|not\s+yet|hasn['’]t\s+been|has\s+not\s+been|wasn['’]t|was\s+not|not)"
_LEAD_REC = re.compile(
    rf"\b(?:recommendations?|guidance|guidelines?|advice|dosing\s+advice)\b[^.;]{{0,60}}?"
    rf"(?:\b{_NEG}\s+(?:\w+\s+){{0,2}}?(?:confirmed|established|settled)\b|\bunconfirmed\b)"
    rf"|\bunconfirmed\s+(?:recommendations?|guidance|advice)\b",
    re.IGNORECASE)
# Forward-pointing only: something still has to confirm it. "Was confirmed
# by", "a clinical test confirmed" and "has not been confirmed by" are
# statements about the past and never match.
# "Has not been / is not (yet) confirmed" counts when it is about the
# person's call (a call, variant, genotype, result, finding or reading
# within about 30 characters before it), when it says "clinically
# confirmed", or when it names a clinical method after "by" (a clinical
# test or lab, confirmatory or diagnostic testing, sequencing, Sanger).
# "Not confirmed by replication" or "in other populations" is about the
# research and stays quiet. (Final review: "it has not been confirmed by
# sequencing" now counts, reversing the first round.)
_CALL_SUBJECT = r"(?:calls?|variants?|genotypes?|results?|findings?|readings?)"
_NOT_FORMS = (r"(?:(?:has|have)\s+not\s+(?:yet\s+)?been|(?:hasn['’]t|haven['’]t)\s+(?:yet\s+)?been"
              r"|(?:is|are)\s+not(?:\s+yet)?|(?:isn['’]t|aren['’]t)(?:\s+yet)?)")
_BY_CLINICAL = (r"\s+by\s+(?:an?\s+)?(?:clinical(?:\s+genetic)?\s+(?:tests?|testing|lab(?:oratory)?)"
                r"|(?:confirmatory|diagnostic)\s+(?:tests?|testing)|(?:Sanger\s+)?sequencing|Sanger)")
_BY_OK = rf"(?:{_BY_CLINICAL}|(?!\s+by\b))"
# A named group v<n> marks where the claim starts, which is where negation
# is judged: in "if you have not had a clinical test, one is needed to
# confirm" the claim is "is needed", not "clinical test".
_LEAD_CONFIRM = re.compile(
    r"\b(?:clinical|confirmatory|diagnostic|clinical[- ]grade|medical)\s+(?:genetic\s+)?tests?\b"
    r"[^.;]{0,40}?\b(?P<v1>(?:is|are|would\s+be|will\s+be)\s+(?:still\s+)?(?:needed|required)\s+to\s+confirm)\b"
    r"|\b(?:needs?|requires?|would\s+need)\s+(?:a\s+)?(?:clinical|confirmatory|diagnostic)\s+(?:genetic\s+)?"
    r"tests?\s+to\s+confirm\b"
    r"|\b(?:is|are)\s+(?:still\s+)?(?:needed|required)\s+to\s+confirm\b"
    r"|\bneeds?\s+(?:to\s+be\s+)?(?:clinical(?:ly)?\s+)?confirm(?:ed|ation|ing)\b"
    r"|\b(?:requires?|would\s+need)\s+(?:clinical\s+)?confirmation\b"
    r"|\b(?:should|must|has\s+to|have\s+to|would\s+need\s+to)\s+be\s+(?:clinically\s+)?confirmed\b"
    r"|\bconfirmation\s+(?:is\s+)?(?:still\s+)?(?:needed|required)\b"
    rf"|\b{_CALL_SUBJECT}\b[^.;]{{0,30}}?\b(?P<v2>{_NOT_FORMS}\s+(?:clinically\s+)?confirmed)\b{_BY_OK}"
    rf"|\b(?P<v3>{_NOT_FORMS}\s+clinically\s+confirmed)\b{_BY_OK}"
    rf"|\b(?P<v4>{_NOT_FORMS}\s+(?:clinically\s+)?confirmed){_BY_CLINICAL}\b"
    r"|\b(?:only\s+(?:after|once|when)|until)\s+(?:a\s+)?(?:clinical|confirmatory|diagnostic)\s+(?:genetic\s+)?"
    r"tests?\s+confirms?\b"
    r"|\bunconfirmed\b",
    re.IGNORECASE)
_SITE_SUBJECT = r"(?:sites?|positions?|genotypes?|calls?|variants?|alleles?|reads?)"
_LEAD_NOT_DETERMINED = re.compile(
    r"\b(?:could\s+not|couldn['’]t|can['’]t|cannot)\s+be\s+(?:determined|read)\b(?!\s+by\b)"
    rf"|\b{_SITE_SUBJECT}\b[^.;]{{0,40}}?\b(?P<v1>(?:could\s+not|couldn['’]t|can['’]t|cannot)\s+be\s+called)\b"
    rf"|\b{_SITE_SUBJECT}\b[^.;]{{0,40}}?\b(?P<v2>(?:(?:was|were|is|are)\s+not|wasn['’]t|weren['’]t|isn['’]t|aren['’]t)"
    r"\s+called)\b"
    r"|\bneither\b[^.;]{0,40}?\b(?:could|can)\s+be\s+(?:read|determined|called)\b"
    r"|\bneither\b[^.;]{0,40}?\b(?:was|were|is|are)\s+(?:determined|called)\b(?!\s+(?:a|an|as|with|by)\b)"
    r"|\b(?:was|were|is|are)\s+not\s+determined\b(?!\s+by\b)"
    r"|\b(?:wasn['’]t|weren['’]t|isn['’]t|aren['’]t)\s+determined\b(?!\s+by\b)"
    r"|\bnot\s+determined\b(?!\s+by\b)|\bundetermined\b",
    re.IGNORECASE)
# About a call, not anything low-confidence: "ignore the low-confidence
# associations" is about the literature.
_LEAD_LOW_CONFIDENCE = re.compile(
    rf"\blow[- ]confidence\s+(?:{_SITE_SUBJECT}|readings?|genotyping)\b"
    r"|\b(?:called|read|genotyped)\s+with\s+low\s+confidence\b", re.IGNORECASE)

# A negator in the few words before a claim turns the clause around: "no
# clinical test is needed", "you don't need", "nothing here is".
_NEGATOR = re.compile(r"\b(?:no|not|never|without|nothing|none|neither|nor)\b|n['’]t\b", re.IGNORECASE)
# A claim that is itself negative ("unconfirmed", "could not be called") is
# not turned around by "without": "without clinical confirmation this
# remains unconfirmed" still says it.
_NEGATIVE_CLAIM = re.compile(r"\bun(?:confirmed|determined|resolved|called|known|available|certain)\b",
                             re.IGNORECASE)
_NEGATOR_NOT_WITHOUT = re.compile(r"\b(?:no|not|never|nothing|none|neither|nor)\b|n['’]t\b", re.IGNORECASE)
# Clause breaks: punctuation, a spaced dash, " and "/" but " (one half's
# "not" is not the other's), and a comma (so "because the chip did not
# assay it, APOE could not be determined" keeps its claim) unless it opens
# or closes an aside of four words or fewer: "nothing here, in our view,
# needs clinical confirmation" stays one negated clause.
_CLAUSE_BREAK = re.compile(r"[.;:!?]|\s[—–-]\s|\s(?:and|but)\s", re.IGNORECASE)
_ASIDE_MAX_WORDS = 4
_NEG_WINDOW_WORDS = 6


def _comma_breaks(text: str) -> list[int]:
    """Positions of the commas that end a clause: every comma except the
    two around a short aside."""
    commas = [i for i, c in enumerate(text) if c == ","]
    aside: set[int] = set()
    for a, b in zip(commas, commas[1:]):
        between = text[a + 1:b]
        if not _CLAUSE_BREAK.search(between) and len(between.split()) <= _ASIDE_MAX_WORDS:
            aside.update((a, b))
    return [i for i in commas if i not in aside]


def _clause_before(text: str, start: int) -> str:
    cut = 0
    for m in _CLAUSE_BREAK.finditer(text, 0, start):
        cut = max(cut, m.end())
    for i in _comma_breaks(text):
        if i < start:
            cut = max(cut, i + 1)
    return text[cut:start]


def _negated(text: str, start: int, claim: str = "") -> bool:
    before = _clause_before(text, start)
    words = " ".join(before.split()[-_NEG_WINDOW_WORDS:])
    negator = _NEGATOR_NOT_WITHOUT if _NEGATIVE_CLAIM.search(claim) else _NEGATOR
    return bool(negator.search(words))


def _claim_start(m: re.Match) -> int:
    starts = [m.start(g) for g in m.re.groupindex if g.startswith("v") and m.group(g) is not None]
    return min(starts) if starts else m.start()


def _claim_text(m: re.Match) -> str:
    claims = [m.group(g) for g in m.re.groupindex if g.startswith("v") and m.group(g) is not None]
    return claims[0] if claims else m.group(0)


def _lead_says(pattern: re.Pattern, text: str) -> bool:
    """Whether some un-negated match of `pattern` is in `text`. Every start
    position is tried, so an early match negated in its clause cannot hide
    a later one that is not."""
    text = text or ""
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if m is None:
            return False
        if not _negated(text, _claim_start(m), _claim_text(m)):
            return True
        pos = m.start() + 1


# For a person with APOE hidden (insight_validator.validate_insight and the
# merge's APOE check): any statement that something was not determined,
# negated or not, and wider than the caveat patterns. A false hit drops one
# insight; a miss can hint at a hidden result (security review, HUD-371).
_HIDDEN_SITE_WORDS = r"(?:genes?|sites?|positions?|genotypes?|calls?|loc(?:us|i)|alleles?|variants?|status)"
_HIDDEN_NOT_DETERMINED = re.compile(
    # No "determined by" exclusion here (security, final round): "one key
    # gene was not determined by your sequencing" is the statement to stop.
    r"\bnot\s+determined\b|\bundetermined\b|\bindeterminate\b|\bnot\s+determinable\b"
    r"|\bnot\s+called\b|\bno\s+call\b|\buncalled\b"
    r"|\b(?:could\s+not|couldn['’]t|can['’]t|cannot)\s+(?:be\s+)?(?:determined|read|called)\b"
    r"|\b(?:could\s+not|couldn['’]t|can['’]t|cannot)\s+determine\b"
    rf"|\b{_HIDDEN_SITE_WORDS}\b[^.;]{{0,30}}?\b(?:unavailable|unknown|unresolved|withheld|not\s+available)\b"
    rf"|\b(?:unavailable|unknown|unresolved|withheld)\s+{_HIDDEN_SITE_WORDS}\b"
    r"|\bneither\b[^.;]{0,40}?\b(?:could|can|was|were|is|are)\s+(?:be\s+)?(?:read|determined|called)\b",
    re.IGNORECASE)


def says_not_determined(*texts: Any) -> bool:
    """Whether any text says, negated or not, that a gene, site or call was
    not determined, unavailable, unknown, unresolved or withheld. Used only
    when APOE is hidden, where an unnamed "a key gene was not determined"
    can be about APOE."""
    return any(isinstance(t, str) and _HIDDEN_NOT_DETERMINED.search(t) for t in texts)


# ─── Sources ────────────────────────────────────────────────────────────────

def _is_low_confidence(entry: dict[str, Any]) -> bool:
    cq = entry.get("call_quality") or {}
    if not isinstance(cq, dict):
        return False
    label = str(cq.get("label") or "")
    return cq.get("grade") in _LOW_GRADES or label.startswith(("low confidence", "low-confidence"))


def _not_determined(entry: dict[str, Any]) -> bool:
    src = str(entry.get("source") or "")
    tier = str(entry.get("tier") or "")
    return ((src.startswith("APOE") and "not determined" in src)
            or tier == _PGX_UNCONFIRMED_POSITIONS_KIND
            or entry.get("confirmation") == _PGX_PROVISIONAL_CONFIRMATION)


def supports_not_determined(entry: dict[str, Any]) -> bool:
    """A stored source entry that can carry "not determined": not
    determined itself, provisional, or a low-confidence call."""
    return isinstance(entry, dict) and (_not_determined(entry) or _is_low_confidence(entry))


def _needs_confirmation(entry: dict[str, Any]) -> bool:
    confirmation = entry.get("confirmation")
    if confirmation and confirmation != _PGX_PROVISIONAL_CONFIRMATION:
        return True
    if str(entry.get("tier") or "") == _CHIP_PGX_KIND:
        return True
    cq = entry.get("call_quality") or {}
    return isinstance(cq, dict) and "needs clinical confirmation" in str(cq.get("label") or "")


def _rests_on_low_confidence(entries: list[dict[str, Any]]) -> bool:
    """Every source at the insight's best evidence tier is a demoted or
    capped call (entries with no tier count as one group). A strong source
    beside a weak one is what the insight rests on, as in _union_cap."""
    if not entries:
        return False
    ranked = [(_TIER_RANK.get(str(e.get("evidence_tier") or ""), 3), e) for e in entries]
    best = min(r for r, _ in ranked)
    return all(_is_low_confidence(e) for r, e in ranked if r == best)


def required(summary: Optional[str], sources: Iterable[dict[str, Any]],
             apoe_hidden: bool = False) -> dict[str, str]:
    """{kind: standard qualifier} for every kind the lead or the sources
    carry. Not determined beats low confidence wherever it comes from."""
    entries = [e for e in (sources or []) if isinstance(e, dict)]
    text = summary or ""
    out: dict[str, str] = {}
    if _lead_says(_LEAD_REC, text):
        out[RECOMMENDATION] = QUALIFIER[RECOMMENDATION]
    # "the recommendation isn't confirmed" is not a second, confirm-kind
    # statement about the call.
    if _lead_says(_LEAD_CONFIRM, _LEAD_REC.sub(" ", text)) or any(_needs_confirmation(e) for e in entries):
        out[CONFIRM] = QUALIFIER[CONFIRM]
    lead_site = not apoe_hidden
    if any(_not_determined(e) for e in entries) or (lead_site and _lead_says(_LEAD_NOT_DETERMINED, text)):
        out[SITE] = QUALIFIER[SITE]
    elif _rests_on_low_confidence(entries) or (lead_site and _lead_says(_LEAD_LOW_CONFIDENCE, text)):
        out[SITE] = LOW_CONFIDENCE_QUALIFIER
    return out


def carried(verdict: Optional[str], summary: Optional[str], sources: Iterable[dict[str, Any]], *,
            apoe_hidden: bool) -> dict[str, str]:
    """{kind: qualifier} one insight carries anywhere: its lead, its
    sources, or its own verdict. What a merge must not lose."""
    out = required(summary, sources, apoe_hidden)
    v = verdict or ""
    for kind in (RECOMMENDATION, CONFIRM):
        if kind not in out and _verdict_has(kind, v):
            out[kind] = QUALIFIER[kind]
    if not apoe_hidden and out.get(SITE) != QUALIFIER[SITE] and _VERDICT_HAS_SITE.search(v):
        low_only = re.search(r"low[- ]confidence|uncertain[- ]call", v, re.IGNORECASE) and not re.search(
            r"not\s+determined|undetermined|indeterminate|not\s+called|no\s+call|provisional|unresolved",
            v, re.IGNORECASE)
        if not low_only:
            out[SITE] = QUALIFIER[SITE]
    return out


def missing(verdict: Optional[str], summary: Optional[str],
            sources: Iterable[dict[str, Any]], *, apoe_hidden: bool,
            also: Optional[dict[str, str]] = None) -> list[str]:
    """The standard qualifiers the verdict lacks, in KINDS order. `also`
    adds kinds from elsewhere (a merge's members); not determined still
    beats low confidence."""
    v = verdict or ""
    need = dict(also or {})
    for kind, q in required(summary, sources, apoe_hidden).items():
        if kind == SITE and need.get(SITE) == QUALIFIER[SITE]:
            continue
        need[kind] = q
    return [need[k] for k in KINDS if k in need and not _verdict_has(k, v)]


def apply(verdict: Optional[str], summary: Optional[str],
          sources: Iterable[dict[str, Any]], apoe_hidden: bool = False,
          also: Optional[dict[str, str]] = None) -> tuple[str, list[str]]:
    """(verdict with each missing qualifier appended, the qualifiers added).
    The verdict's own text is kept exactly; an empty verdict stays empty
    (there is nothing for a qualifier to qualify, and the page shows the
    title instead)."""
    v = (verdict or "").rstrip()
    if not v:
        return verdict or "", []
    add = missing(v, summary, list(sources or []), apoe_hidden=apoe_hidden, also=also)
    if not add:
        return verdict or "", []
    return v.rstrip(" ;,.") + "; " + "; ".join(add), add


def counts(added: Iterable[str]) -> str:
    """'confirm=1 site=0 lowconf=0 rec=0' for a log line: kinds only, never
    the insight's title or text."""
    a = list(added)
    return (f"confirm={int(QUALIFIER[CONFIRM] in a)} site={int(QUALIFIER[SITE] in a)} "
            f"lowconf={int(LOW_CONFIDENCE_QUALIFIER in a)} rec={int(QUALIFIER[RECOMMENDATION] in a)}")


# Worst case: a 160-character verdict plus all three kinds (the two site
# qualifiers are exclusive, and the longer one counts).
MAX_ADDED = len("; " + QUALIFIER[CONFIRM]) + max(len("; " + QUALIFIER[SITE]), len("; " + LOW_CONFIDENCE_QUALIFIER)) \
    + len("; " + QUALIFIER[RECOMMENDATION])
