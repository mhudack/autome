#!/usr/bin/env python3
"""A DNA insight's verdict carries its own caveat (HUD-371).

Keep qualifiers visible when the verdict appears alone. Preserve existing
qualifiers and leave unqualified findings unchanged.

    .venv/bin/python backend/services/test_verdict_caveats.py
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import dna_insights as D  # noqa: E402
from backend.services import verdict_caveats as C  # noqa: E402
from backend.services.call_quality import UNCONFIRMED_LABEL  # noqa: E402
from backend.services.clinvar_rules import ARRAY_ROW_LABEL  # noqa: E402
from backend.services.evidence_tiers import RISK_LANGUAGE  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


def item(source, id, **extra):
    base = {"source": source, "id": id, "rsid": extra.pop("rsid", f"rs{id}"), "gene": "G"}
    base.update(extra)
    return base


def raw(ids, **extra):
    d = {"domain": "heart-metabolic", "title": "T", "verdict": "variant present — one copy",
         "summary": "You carry one copy of this variant.", "body": "b", "action": None,
         "source_ids": ids, "confidence": "preliminary", "data_refs": []}
    d.update(extra)
    return d


CONFIRM_Q = C.QUALIFIER[C.CONFIRM]
SITE_Q = C.QUALIFIER[C.SITE]
REC_Q = C.QUALIFIER[C.RECOMMENDATION]
LOW_Q = C.LOW_CONFIDENCE_QUALIFIER


# ─── Each kind, from the lead ───────────────────────────────────────────────

LEAD_CASES = [
    # (label, summary, qualifier expected)
    ("clinical test needed", "You carry one copy; a clinical test is needed to confirm it.", CONFIRM_Q),
    ("needs confirmation", "This chip reading needs clinical confirmation before you act on it.", CONFIRM_Q),
    ("should be confirmed", "This should be confirmed by a clinical lab before you act on it.", CONFIRM_Q),
    ("chip result unconfirmed", "This chip result is unconfirmed.", CONFIRM_Q),
    ("key site not determined", "One key position could not be determined, so the result is partial.", SITE_Q),
    ("gene not determined", "The gene's status was not determined from your data.", SITE_Q),
    ("low-confidence site", "The call rests on a low-confidence read at the key site.", LOW_Q),
    ("recommendation not confirmed", "The dosing recommendation isn't confirmed for your result.", REC_Q),
    ("guidance not established", "Guidance for this drug is not yet established for this genotype.", REC_Q),
]


def test_each_kind_from_the_lead():
    for label, summary, q in LEAD_CASES:
        out, added = C.apply("slow metabolizer", summary, [])
        check(f"{label}: the qualifier is appended", added == [q], f"{added!r}")
        check(f"{label}: the verdict text is kept and only extended",
              out == f"slow metabolizer; {q}", repr(out))


# The geneticist's HUD-371 review: each of these got a caveat it must not.
MUST_NOT_FIRE = [
    # confirm: negated, or about a past confirmation
    "No clinical test is needed to confirm this.",
    "You don't need a clinical test to confirm this result.",
    "This result doesn't need confirming.",
    "It does not need to be confirmed before acting.",
    "This was confirmed by a clinical genetic test in 2024.",
    "A clinical test confirmed you carry two copies.",
    # (final round: "...it has not been confirmed by sequencing" moved to MUST_FIRE)
    # site: "not determined by" and "be called" with no site subject
    "Eye color is not determined by a single gene.",
    "Your risk is not determined by genetics alone.",
    "This can't be called a risk factor on its own.",
    # low confidence, negated
    "There is no low-confidence call here.",
    "Every site was read well; nothing here is low-confidence.",
    # QA's HUD-371 review
    "Nothing here needs to be confirmed.",
    "Your risk is not determined by this one variant alone.",
    "Ignore the low-confidence associations in older studies; this one is well replicated.",
]


def test_negated_and_past_sentences_add_nothing():
    for summary in MUST_NOT_FIRE:
        out, added = C.apply("typical genotype", summary, [])
        check(f"no caveat for {summary!r}", added == [] and out == "typical genotype", repr(added))


def test_site_called_needs_a_site_subject():
    _, added = C.apply("typical", "The key site could not be called from your reads.", [])
    check("a site that can't be called is the site kind", added == [SITE_Q], repr(added))
    _, added = C.apply("typical", "One variant was not called in your data.", [])
    check("a variant that was not called is the site kind", added == [SITE_Q], repr(added))


def test_summary_not_determined_beats_low_confidence():
    """The same precedence as the sources path."""
    lead = "One site was not determined and another was called with low confidence."
    _, added = C.apply("slow metabolizer", lead, [])
    check("not determined wins in the lead", added == [SITE_Q], repr(added))
    check("both patterns do match it", C._lead_says(C._LEAD_LOW_CONFIDENCE, lead)
          and C._lead_says(C._LEAD_NOT_DETERMINED, lead))


def test_recommendation_caveat_does_not_hide_the_confirm_caveat():
    chip = {"source": "ClinVar", "confirmation": ARRAY_ROW_LABEL}
    out, added = C.apply("normal metabolizer; recommendation unconfirmed", None, [chip])
    check("the chip caveat is still added", added == [CONFIRM_Q], repr(added))
    check("after the existing one", out == f"normal metabolizer; recommendation unconfirmed; {CONFIRM_Q}", repr(out))
    _, added = C.apply("variant present, unconfirmed", "The dosing recommendation isn't confirmed for your result.",
                       [chip])
    check("a plain 'unconfirmed' does not cover the recommendation", added == [REC_Q], repr(added))


def test_uncertain_significance_is_not_a_caveat():
    out, added = C.apply("uncertain significance", None, [{"source": "APOE not determined"}])
    check("the site caveat is still added", added == [SITE_Q], repr(added))
    _, added = C.apply("intermediate; uncertain call", None, [{"source": "APOE not determined"}])
    check("'uncertain call' still counts", added == [], repr(added))


def test_low_confidence_only_when_the_best_tier_rests_on_it():
    capped = lambda t: {"source": "SNPedia", "evidence_tier": t,
                        "call_quality": {"grade": "capped", "label": "low confidence (in MHC)"}}
    ok = lambda t: {"source": "PharmGKB 1A", "evidence_tier": t, "call_quality": {"grade": "ok", "label": None}}
    _, added = C.apply("poor metabolizer", None, [ok("T1"), capped("T2")])
    check("a weak side source under a strong one adds nothing", added == [], repr(added))
    _, added = C.apply("poor metabolizer", None, [capped("T2"), ok("T3")])
    check("the best tier is all low confidence: added", added == [LOW_Q], repr(added))
    _, added = C.apply("poor metabolizer", None, [capped("T2"), ok("T2")])
    check("one good source at the best tier is enough: nothing", added == [], repr(added))
    _, added = C.apply("poor metabolizer", None, [capped("T2"), capped("T3")])
    check("all capped: added", added == [LOW_Q], repr(added))
    strong = {"source": "PharmCAT", "tier": "guideline", "max_confidence": "established"}
    side = {"source": "GWAS", "tier": "association",
            "call_quality": {"grade": "capped", "label": "low confidence (MHC region)"}}
    _, added = C.apply("poor metabolizer", None, [strong, side])
    check("untiered entries count as one group (the geneticist's probe)", added == [], repr(added))
    chip = {"source": "ClinVar", "evidence_tier": "T3", "confirmation": ARRAY_ROW_LABEL}
    _, added = C.apply("variant present", None, [ok("T1"), chip])
    check("the confirm caveat stays any-source", added == [CONFIRM_Q], repr(added))


def test_worst_case_length():
    v = "x" * 160
    out, added = C.apply(v, "The dosing recommendation isn't confirmed. A clinical test is needed to confirm.",
                         [{"source": "APOE not determined"}])
    check("all three kinds", len(added) == 3, repr(added))
    check(f"worst case is 160 + {C.MAX_ADDED} = {160 + C.MAX_ADDED}", len(out) == 160 + C.MAX_ADDED, str(len(out)))


# ─── Hidden APOE (security review) ──────────────────────────────────────────

HIDDEN_SUMMARY = "Your genetics point to typical cholesterol; a key gene could not be determined."
LDL_GWAS = {"source": "GWAS", "id": 1, "rsid": None, "gene": "G", "trait": "LDL cholesterol"}


def test_hidden_apoe_takes_the_site_caveat_from_sources_only():
    entry = D._source_entry(dict(LDL_GWAS))
    _, added = C.apply("typical", HIDDEN_SUMMARY, [entry], apoe_hidden=True)
    check("no site caveat from an unnamed lead", added == [], repr(added))
    _, added = C.apply("typical", HIDDEN_SUMMARY, [entry], apoe_hidden=False)
    check("the same lead with APOE shown does get it", added == [SITE_Q], repr(added))
    pgx = {"source": "PharmCAT", "tier": "guideline (reference positions unconfirmed)"}
    _, added = C.apply("typical", HIDDEN_SUMMARY, [pgx], apoe_hidden=True)
    check("a not-determined source still carries it when hidden", added == [SITE_Q], repr(added))
    out = D._clean_insight(raw([1], verdict="typical", summary=HIDDEN_SUMMARY, domain="heart-metabolic"),
                           {1: dict(LDL_GWAS)}, apoe_hidden=True)
    check("_clean_insight, hidden: verdict untouched", out["verdict"] == "typical", repr(out["verdict"]))


def test_hidden_apoe_validator_rejects_an_unnamed_not_determined():
    from backend.services.insight_validator import validate_insight
    item = dict(LDL_GWAS, evidence_tier="T3", tier_rule="gwas")
    r = raw([1], verdict="typical", summary=HIDDEN_SUMMARY)
    hidden = validate_insight(r, [item], tier="T3", action_allowed=False, apoe_hidden=True)
    check("rejected when hidden", any("not determined" in p for p in hidden), repr(hidden))
    shown = validate_insight(r, [item], tier="T3", action_allowed=False, apoe_hidden=False)
    check("not this rule when APOE is shown", not any("not determined" in p for p in shown), repr(shown))
    filled = dict(item, source="PharmCAT", reference_positions_depth_confirmed=False)
    ok = validate_insight(r, [filled], tier="T3", action_allowed=False, apoe_hidden=True)
    check("allowed when a cited item is not determined", not any("not determined" in p for p in ok), repr(ok))
    low = dict(item, call_quality={"grade": "demoted", "label": "low confidence (depth 12)"})
    ok = validate_insight(r, [low], tier="T3", action_allowed=False, apoe_hidden=True)
    check("allowed when a cited call is low confidence", not any("not determined" in p for p in ok), repr(ok))
    neg = validate_insight(raw([1], verdict="typical", summary="Eye color is not determined by a single gene."),
                           [item], tier="T3", action_allowed=False, apoe_hidden=True)
    # Final round (security): with APOE hidden, "not determined by" counts too.
    check("hidden: 'not determined by' is rejected as well", any("not determined" in p for p in neg), repr(neg))


def test_the_log_line_carries_counts_not_the_title():
    import logging
    seen = []

    class H(logging.Handler):
        def emit(self, rec):
            seen.append(rec.getMessage())

    h = H()
    D.logger.addHandler(h)
    old = D.logger.level
    D.logger.setLevel(logging.INFO)
    try:
        D._clean_insight(raw([1], title="A distinctive title"),
                         {1: item("ClinVar", 1, review_stars=1, confirmation=UNCONFIRMED_LABEL)}, apoe_hidden=False)
    finally:
        D.logger.removeHandler(h)
        D.logger.setLevel(old)
    lines = [m for m in seen if "verdict caveat" in m]
    check("one line, counts by kind", lines == ["dna_insights: verdict caveat appended: confirm=1 site=0 lowconf=0 rec=0"],
          repr(lines))
    check("no title in any line", not any("distinctive" in m for m in seen), repr(seen))


def test_recommendation_alone_is_not_also_a_confirm():
    """"isn't confirmed" about a recommendation is the recommendation kind,
    not a second "needs clinical confirmation"."""
    out, added = C.apply("slow metabolizer", "The dosing recommendation isn't confirmed for your result.", [])
    check("only the recommendation qualifier", added == [REC_Q], repr(added))


# ─── Each kind, from the sources ────────────────────────────────────────────

SOURCE_CASES = [
    ("rare P/LP call (confirmation)", {"source": "ClinVar ★", "confirmation": UNCONFIRMED_LABEL}, CONFIRM_Q),
    ("chip row (confirmation)", {"source": "ClinVar ★", "confirmation": ARRAY_ROW_LABEL}, CONFIRM_Q),
    ("chip PGx call", {"source": "PharmCAT", "tier": D.CHIP_UNCONFIRMED_PGX_KIND}, CONFIRM_Q),
    ("call_quality unconfirmed label",
     {"source": "ClinVar ★", "call_quality": {"grade": "ok", "label": UNCONFIRMED_LABEL}}, CONFIRM_Q),
    ("call_quality demoted",
     {"source": "SNPedia", "call_quality": {"grade": "demoted", "label": "low confidence (depth 12)"}}, LOW_Q),
    ("call_quality capped",
     {"source": "SNPedia", "call_quality": {"grade": "capped", "label": "low confidence (rare homozygous call)"}},
     LOW_Q),
    ("APOE not determined", {"source": "APOE not determined", "tier": "direct call"}, SITE_Q),
    ("PGx positions unconfirmed", {"source": "PharmCAT", "tier": "guideline (reference positions unconfirmed)"},
     SITE_Q),
]


def test_each_kind_from_the_sources():
    for label, entry, q in SOURCE_CASES:
        out, added = C.apply("slow metabolizer", "Your result is typical.", [entry])
        check(f"{label}: the qualifier is appended", added == [q], f"{added!r}")
        check(f"{label}: appended, not reworded", out == f"slow metabolizer; {q}", repr(out))


def test_two_kinds_both_appended_in_order():
    entries = [{"source": "ClinVar ★", "evidence_tier": "T3", "confirmation": UNCONFIRMED_LABEL},
               {"source": "SNPedia", "evidence_tier": "T2",
                "call_quality": {"grade": "demoted", "label": "low confidence (depth 11)"}}]
    out, added = C.apply("variant present — one copy", None, entries)
    check("confirm then site", added == [CONFIRM_Q, LOW_Q], repr(added))
    check("both on the verdict", out == f"variant present — one copy; {CONFIRM_Q}; {LOW_Q}", repr(out))


def test_not_determined_beats_low_confidence():
    # Both hold: the capped call is all of the best tier (T2), and APOE is
    # not determined.
    entries = [{"source": "APOE not determined", "evidence_tier": "T3"},
               {"source": "SNPedia", "evidence_tier": "T2",
                "call_quality": {"grade": "capped", "label": "low confidence (in MHC)"}}]
    _, added = C.apply("typical", None, entries)
    check("one site qualifier, the stronger one", added == [SITE_Q], repr(added))


# ─── Already qualified: not doubled ─────────────────────────────────────────

ALREADY = [
    ("unconfirmed in the example's own words", "variant present — one copy, unconfirmed",
     "A clinical test is needed to confirm.", []),
    ("needs confirmation", "carrier — one copy, needs confirmation", None,
     [{"source": "ClinVar ★", "confirmation": UNCONFIRMED_LABEL}]),
    ("not determined", "status not determined at a key site", "One key position could not be determined.",
     [{"source": "APOE not determined"}]),
    ("low confidence", "slow metabolizer, low-confidence call", None,
     [{"source": "SNPedia", "call_quality": {"grade": "demoted", "label": "low confidence (depth 12)"}}]),
    ("provisional", "intermediate metabolizer, provisional", None,
     [{"source": "PharmCAT", "tier": "guideline (reference positions unconfirmed)"}]),
    ("recommendation unconfirmed", "slow metabolizer; recommendation unconfirmed",
     "The dosing recommendation isn't confirmed for your result.", []),
]


def test_a_qualified_verdict_is_not_doubled():
    for label, verdict, summary, entries in ALREADY:
        out, added = C.apply(verdict, summary, entries)
        check(f"{label}: nothing added", added == [] and out == verdict, f"{out!r} {added!r}")


def test_idempotent():
    for label, summary, _ in LEAD_CASES:
        once, _ = C.apply("slow metabolizer", summary, [])
        twice, added = C.apply(once, summary, [])
        check(f"{label}: a second pass changes nothing", twice == once and added == [], repr(twice))
    for label, entry, _ in SOURCE_CASES:
        once, _ = C.apply("typical", None, [entry])
        twice, added = C.apply(once, None, [entry])
        check(f"{label}: a second pass changes nothing", twice == once and added == [], repr(twice))


# ─── No qualifier: untouched ────────────────────────────────────────────────

PLAIN = [
    ("plain lead, plain sources", "slow metabolizer", "Caffeine stays in your system longer than average.",
     [{"source": "PharmGKB 1A", "tier": "guideline", "call_quality": {"grade": "ok", "label": None}}]),
    ("an ok PGx call", "normal metabolizer", "Standard dosing applies.",
     [{"source": "PharmCAT", "tier": "guideline"}]),
    ("APOE called", "ε3/ε3", "Your APOE result is the most common one.", [{"source": "APOE ε3/ε3"}]),
    ("confirm used as a plain verb", "typical genotype", "Your two readings confirm the same result.", []),
    ("no summary, no sources", "association reported", None, []),
]


def test_no_qualifier_leaves_the_verdict_alone():
    for label, verdict, summary, entries in PLAIN:
        out, added = C.apply(verdict, summary, entries)
        check(f"{label}: untouched", out == verdict and added == [], f"{out!r} {added!r}")
    out, added = C.apply("", "A clinical test is needed to confirm.", [])
    check("an empty verdict stays empty", out == "" and added == [], repr(out))
    out, added = C.apply(None, "A clinical test is needed to confirm.", [])
    check("a missing verdict stays empty", out == "" and added == [], repr(out))


# ─── The qualifiers themselves ──────────────────────────────────────────────

def test_qualifiers_are_short_and_tier_safe():
    """A qualifier lands on T3 verdicts too: it must not carry the risk
    words the T3 constraint replaces, or it would turn a descriptive
    verdict into the neutral fallback."""
    for q in [*C.QUALIFIER.values(), LOW_Q]:
        check(f"{q!r} has no risk language", not RISK_LANGUAGE.search(q))
        check(f"{q!r} is a few words", len(q.split()) <= 4)


def test_source_markers_match_the_pipeline():
    """The module keeps the evidence-kind strings as literals so it imports
    nothing; these pin them to where the pipeline writes them."""
    check("chip PGx kind", C._CHIP_PGX_KIND == D.CHIP_UNCONFIRMED_PGX_KIND)
    row = {"gene": "CYP2C19", "diplotype": "*1/*1", "phenotype": "Normal metabolizer",
           "n_positions_missing": 3, "missing_depth_ok": False, "status": "called", "assay": "wgs"}
    check("unconfirmed-positions kind", D.pharmcat_signal_item(row)["evidence_kind"]
          == C._PGX_UNCONFIRMED_POSITIONS_KIND)
    check("APOE not-determined label", D._source_entry({"source": "APOE", "rsid": None})["source"]
          == "APOE not determined")
    check("the rare-call label says it needs confirmation", "needs clinical confirmation" in UNCONFIRMED_LABEL)


# ─── Wired into generation ──────────────────────────────────────────────────

def test_clean_insight_appends_from_the_cited_items():
    chunk = {1: item("ClinVar", 1, review_stars=1, confirmation=UNCONFIRMED_LABEL)}
    out = D._clean_insight(raw([1]), chunk, apoe_hidden=False)
    check("stored verdict carries the qualifier", out["verdict"] == f"variant present — one copy; {CONFIRM_Q}",
          repr(out["verdict"]))
    check("the summary is stored as given", out["summary"] == "You carry one copy of this variant.")


def test_clean_insight_appends_from_the_lead():
    chunk = {1: item("SNPedia", 1, magnitude=3)}
    out = D._clean_insight(raw([1], verdict="slow metabolizer",
                               summary="The dosing recommendation isn't confirmed for your result."), chunk, apoe_hidden=False)
    check("lead qualifier reaches the verdict", out["verdict"] == f"slow metabolizer; {REC_Q}", repr(out["verdict"]))


def test_clean_insight_leaves_a_plain_insight_alone():
    chunk = {1: item("PharmGKB", 1, evidence_level="1A")}
    out = D._clean_insight(raw([1], verdict="slow metabolizer",
                               summary="Caffeine stays in your system longer than average."), chunk, apoe_hidden=False)
    check("verdict untouched", out["verdict"] == "slow metabolizer", repr(out["verdict"]))


def test_clean_insight_does_not_double():
    chunk = {1: item("ClinVar", 1, review_stars=1, confirmation=UNCONFIRMED_LABEL)}
    out = D._clean_insight(raw([1], verdict="variant present — one copy, unconfirmed"), chunk, apoe_hidden=False)
    check("model already wrote it", out["verdict"] == "variant present — one copy, unconfirmed", repr(out["verdict"]))


def test_qualifier_survives_the_length_cut():
    chunk = {1: item("ClinVar", 1, review_stars=1, confirmation=UNCONFIRMED_LABEL)}
    long_verdict = "x" * 200
    out = D._clean_insight(raw([1], verdict=long_verdict), chunk, apoe_hidden=False)
    check("the qualifier is never the part cut off", out["verdict"].endswith(f"; {CONFIRM_Q}")
          and out["verdict"].startswith("x" * 160), out["verdict"][-40:])


def test_merge_keeps_a_member_caveat():
    """The merge pass writes a new verdict; a member's source-carried caveat
    comes back even if the merged verdict drops it."""
    a = D._clean_insight(raw([1], title="A"), {1: item("ClinVar", 1, review_stars=1,
                                                         confirmation=UNCONFIRMED_LABEL)}, apoe_hidden=False)
    b = D._clean_insight(raw([2], title="B", verdict="typical"), {2: item("GWAS", 2, trait="t", rsid=None)}, apoe_hidden=False)
    merged = D._merge_groups([a, b], [{"members": [0, 1], "title": "AB", "verdict": "variant present — one copy",
                                       "body": "merged", "summary": "You carry one copy."}], apoe_hidden=False)
    check("merged verdict carries the caveat", merged and merged[0]["verdict"]
          == f"variant present — one copy; {CONFIRM_Q}", repr(merged and merged[0]["verdict"]))
    plain = D._merge_groups([b], [{"members": [0], "title": "B", "verdict": "typical", "body": "b",
                                   "summary": "Nothing unusual."}], apoe_hidden=False)
    check("a plain merge is untouched", plain and plain[0]["verdict"] == "typical", repr(plain and plain[0]["verdict"]))


def test_prompt_asks_for_the_caveat():
    p = D._PROMPT_HEADER
    check("the verdict rule names the caveat", "carries \\\nits own caveat" in p or "its own caveat" in p)
    check("with the brief's example", "variant present — one copy, unconfirmed" in p)
    check("the merge prompt keeps caveats", "keeps every caveat" in D._MERGE_PROMPT)


# ─── PharmCAT calls carry their confirmation (geneticist, HUD-367) ──────────

MH_ROW = {"gene": "RYR1", "diplotype": "Reference/c.7300G>A",
          "phenotype": "Malignant Hyperthermia Susceptibility", "n_positions_missing": 0,
          "missing_depth_ok": None, "missing_min_depth": None, "status": "called"}


def test_chip_mh_call_sets_confirmation():
    chip = D.pharmcat_signal_item(dict(MH_ROW, assay="array"))
    check("chip RYR1 positive carries the array label", chip.get("confirmation") == ARRAY_ROW_LABEL,
          repr(chip.get("confirmation")))
    entry = D._source_entry(dict(chip, id=1))
    check("and the stored source entry keeps it", entry.get("confirmation") == ARRAY_ROW_LABEL)
    out = D._clean_insight(raw([1], verdict="variant present"), {1: dict(chip, id=1)}, apoe_hidden=False)
    check("its verdict says it needs confirmation", out["verdict"] == f"variant present; {CONFIRM_Q}",
          repr(out["verdict"]))
    wgs = D.pharmcat_signal_item(dict(MH_ROW, assay="wgs"))
    check("a sequenced call carries no confirmation", "confirmation" not in wgs)
    check("and its source entry none", "confirmation" not in D._source_entry(dict(wgs, id=2)))


def test_reference_filled_pgx_call_sets_a_provisional_note():
    row = dict(MH_ROW, gene="CYP2C19", diplotype="*2/*2", phenotype="Poor metabolizer", assay="wgs",
               n_positions_missing=2, missing_depth_ok=False)
    filled = D.pharmcat_signal_item(row)
    check("the provisional note is set", filled.get("confirmation") == D.PGX_REFERENCE_UNCONFIRMED_LABEL,
          repr(filled.get("confirmation")))
    check("the module's literal matches it", C._PGX_PROVISIONAL_CONFIRMATION == D.PGX_REFERENCE_UNCONFIRMED_LABEL)
    check("the note carries no number (the validator checks numbers)",
          not any(ch.isdigit() for ch in D.PGX_REFERENCE_UNCONFIRMED_LABEL))
    entry = D._source_entry(dict(filled, id=1))
    check("the stored source entry keeps it", entry.get("confirmation") == D.PGX_REFERENCE_UNCONFIRMED_LABEL)
    _, added = C.apply("poor metabolizer", None, [entry])
    check("it is the site kind, not 'needs clinical confirmation'", added == [SITE_Q], repr(added))
    _, added = C.apply("poor metabolizer", None,
                       [{"source": "PharmCAT", "confirmation": D.PGX_REFERENCE_UNCONFIRMED_LABEL}])
    check("the note alone is enough", added == [SITE_Q], repr(added))
    backed = D.pharmcat_signal_item(dict(row, missing_depth_ok=True))
    check("depth-confirmed positions carry no note", "confirmation" not in backed)


# ─── Scope limits and APOE ──────────────────────────────────────────────────

def test_prompt_puts_scope_limits_in_the_verdict_or_lead():
    p = D._PROMPT_HEADER
    check("rule 15 exists", "15. Scope limits." in p)
    check("it names verdict or summary, never only the body",
          "in the verdict or the summary" in p and "never only in the body" in p)
    rule15 = p.split("15. Scope limits.", 1)[1].split("Findings:", 1)[0]
    check("it defers to the hidden-APOE instruction",
          "not chosen to see APOE" in rule15 and "that instruction wins" in rule15, rule15[-300:])
    note = D._APOE_HIDDEN_NOTE
    check("the hidden-APOE note closes the unnamed route", "Rule 15 never applies" in note and "without naming" in note)
    check("the hidden-APOE note still forbids saying anything is hidden", "hidden or missing" in note)


def test_hidden_apoe_never_reaches_the_source_check():
    """With APOE hidden, nothing appends a site caveat because of APOE: the
    signal drops the APOE item (withheld as not_determined, which the check
    would otherwise read as a key site not determined), so no insight can
    cite it, and an insight citing what is left gets no site caveat."""
    apoe = {"source": "APOE", "id": 0, "rsid": None, "gene": "APOE", "status": "not_determined",
            "diplotype": None, "detail": "APOE not determined"}
    ldl = dict(LDL_GWAS, id=1)
    kept = D._withhold_apoe([dict(apoe), dict(ldl)])
    check("the APOE item is dropped", [it["id"] for it in kept] == [1], repr([it.get("id") for it in kept]))
    chunk = {it["id"]: it for it in kept}
    out = D._clean_insight(raw([0, 1], verdict="typical", summary=HIDDEN_SUMMARY), chunk, apoe_hidden=True)
    check("the insight stands on what is left", out is not None and len(json.loads(out["sources"])) == 1)
    check("and its verdict gets no site caveat", out["verdict"] == "typical", repr(out["verdict"]))
    shown = D._clean_insight(raw([0, 1], verdict="typical", summary="Your result is typical."),
                             {0: dict(apoe), 1: dict(ldl)}, apoe_hidden=False)
    check("control: with APOE shown and cited, the site caveat is added",
          shown["verdict"] == f"typical; {SITE_Q}", repr(shown["verdict"]))


# ─── QA's HUD-371 review ────────────────────────────────────────────────────

def test_merge_keeps_a_members_summary_only_caveat():
    a = D._clean_insight(raw([1], title="A", verdict="slow metabolizer",
                             summary="The dosing recommendation isn't confirmed for your result."),
                         {1: item("SNPedia", 1, magnitude=3)}, apoe_hidden=False)
    check("the member has it", a["verdict"] == f"slow metabolizer; {REC_Q}", repr(a["verdict"]))
    b = D._clean_insight(raw([2], title="B", verdict="slow metabolizer", summary="Caffeine lingers."),
                         {2: item("SNPedia", 2, magnitude=3)}, apoe_hidden=False)
    merged = D._merge_groups([a, b], [{"members": [0, 1], "title": "AB", "verdict": "slow metabolizer",
                                       "body": "merged", "summary": "Caffeine stays in your system longer."}], apoe_hidden=False)
    check("the merged verdict keeps it", merged and merged[0]["verdict"] == f"slow metabolizer; {REC_Q}",
          repr(merged and merged[0]["verdict"]))


def test_merge_judges_low_confidence_on_the_merged_sources():
    weak = D._clean_insight(raw([1], title="W", verdict="poor metabolizer"),
                            {1: item("SNPedia", 1, magnitude=3,
                                     call_quality={"grade": "capped", "label": "low confidence (in MHC)"})}, apoe_hidden=False)
    check("alone, the weak member gets it", weak["verdict"].endswith(LOW_Q), repr(weak["verdict"]))
    strong = D._clean_insight(raw([2], title="S", verdict="poor metabolizer"),
                              {2: item("ClinVar", 2, review_stars=2, gene="BRCA1",
                                       clinical_significance="Pathogenic")}, apoe_hidden=False)
    merged = D._merge_groups([weak, strong], [{"members": [0, 1], "title": "WS", "verdict": "poor metabolizer",
                                               "body": "m", "summary": "s"}], apoe_hidden=False)
    tiers = [s.get("evidence_tier") for s in json.loads(merged[0]["sources"])]
    if len(set(tiers)) > 1:
        check("a strong member's best tier means no low-confidence caveat", merged[0]["verdict"] == "poor metabolizer",
              repr(merged[0]["verdict"]))
    else:
        check("tiers differ in this fixture", False, repr(tiers))


def test_merge_falls_back_to_a_members_summary():
    a = D._clean_insight(raw([1], title="A", verdict="slow metabolizer",
                             summary="The dosing recommendation isn't confirmed for your result."),
                         {1: item("SNPedia", 1, magnitude=3)}, apoe_hidden=False)
    merged = D._merge_groups([a], [{"members": [0], "title": "A", "verdict": "slow metabolizer", "body": "b"}], apoe_hidden=False)
    check("the member's summary is used", merged[0]["summary"] == "The dosing recommendation isn't confirmed for your result.",
          repr(merged[0]["summary"]))
    check("and its caveat reaches the verdict", merged[0]["verdict"] == f"slow metabolizer; {REC_Q}",
          repr(merged[0]["verdict"]))
    from backend.services import verdict_caveats as VC
    check("from the fallback summary itself, not only the member union",
          VC.apply("slow metabolizer", merged[0]["summary"], [])[1] == [REC_Q])


def test_merge_fallback_summary_carries_low_confidence():
    """Low confidence is judged at the merge, not taken from members, so
    the fallback summary is the only place this caveat can come from."""
    a = D._clean_insight(raw([1], title="A", verdict="slow metabolizer",
                             summary="Your genotype was called with low confidence."),
                         {1: item("SNPedia", 1, magnitude=3)}, apoe_hidden=False)
    merged = D._merge_groups([a], [{"members": [0], "title": "A", "verdict": "slow metabolizer", "body": "b"}], apoe_hidden=False)
    check("the fallback summary's caveat reaches the merged verdict",
          merged[0]["verdict"] == f"slow metabolizer; {LOW_Q}", repr(merged[0]["verdict"]))


def test_more_lead_phrasings():
    _, added = C.apply("typical", "This rests on unconfirmed guidance for your genotype.", [])
    check("'unconfirmed guidance' is the recommendation kind", added == [REC_Q], repr(added))
    _, added = C.apply("typical", "This result is unconfirmed.", [])
    check("a bare 'unconfirmed' is the confirm kind", added == [CONFIRM_Q], repr(added))
    _, added = C.apply("typical", "Your genotype was called with low confidence.", [])
    check("'called with low confidence' is low confidence", added == [LOW_Q], repr(added))


def test_trailing_punctuation_is_not_doubled():
    chip = [{"source": "ClinVar", "confirmation": ARRAY_ROW_LABEL}]
    for v in ("variant present.", "variant present;", "variant present, ", "variant present ; "):
        out, _ = C.apply(v, None, chip)
        check(f"{v!r} ends cleanly", out == f"variant present; {CONFIRM_Q}", repr(out))


def test_low_confidence_by_label_alone_and_by_grade_alone():
    _, added = C.apply("typical", None, [{"source": "SNPedia", "call_quality": {"label": "low confidence (depth 12)"}}])
    check("label alone", added == [LOW_Q], repr(added))
    _, added = C.apply("typical", None, [{"source": "SNPedia", "call_quality": {"grade": "demoted"}}])
    check("grade alone", added == [LOW_Q], repr(added))
    _, added = C.apply("typical", None, [{"source": "SNPedia", "call_quality": {"grade": "ok", "label": None}}])
    check("neither", added == [], repr(added))


def test_a_hedge_word_counts_for_its_own_kind_only():
    chip = {"source": "ClinVar", "confirmation": ARRAY_ROW_LABEL}
    apoe = {"source": "APOE not determined"}
    rec = "The dosing recommendation isn't confirmed for your result."
    _, added = C.apply("intermediate, provisional", rec, [chip, apoe])
    check("'provisional' is site only", added == [CONFIRM_Q, REC_Q], repr(added))
    _, added = C.apply("variant present, unconfirmed", rec, [chip, apoe])
    check("'unconfirmed' is confirm only", added == [SITE_Q, REC_Q], repr(added))
    _, added = C.apply("variant present, not clinically confirmed", None, [chip])
    check("'not clinically confirmed' is confirm", added == [], repr(added))
    _, added = C.apply("slow metabolizer; recommendation unconfirmed", rec, [chip])
    check("'recommendation unconfirmed' is rec only", added == [CONFIRM_Q], repr(added))


# ─── Final review round (geneticist, security, QA) ──────────────────────────

MUST_FIRE = [
    # A bare comma ends the negated clause before the claim.
    ("Because the chip did not assay rs429358, APOE could not be determined.", SITE_Q),
    ("No reads covered the position, which could not be called.", SITE_Q),
    ("Without read depth at these positions, the genotype could not be called.", SITE_Q),
    ("If you have not had a clinical test, one is needed to confirm this.", CONFIRM_Q),
    # "without" does not turn a negative claim around.
    ("Without clinical confirmation this remains unconfirmed.", CONFIRM_Q),
    # Present tense "not confirmed": the "not" is the claim.
    ("This variant has not been confirmed.", CONFIRM_Q),
    ("This variant has not yet been clinically confirmed.", CONFIRM_Q),
    ("The result hasn't been confirmed.", CONFIRM_Q),
    ("This does not mean you have the condition, and it has not been confirmed by sequencing.", CONFIRM_Q),
    ("This chip call has not been confirmed by a clinical test.", CONFIRM_Q),
    ("It has not been confirmed by sequencing.", CONFIRM_Q),
    ("The finding hasn't been confirmed by a clinical lab yet.", CONFIRM_Q),
    ("It has not been confirmed by Sanger sequencing.", CONFIRM_Q),
    ("This is not yet clinically confirmed.", CONFIRM_Q),
    ("You can act on this without a clinical test, which under the guideline is needed to confirm only rare variants.",
     CONFIRM_Q),
    ("The call is not yet clinically confirmed.", CONFIRM_Q),
    ("These calls aren't confirmed.", CONFIRM_Q),
    ("Neither APOE site could be read.", SITE_Q),
    ("Act on it only after a clinical test confirms it.", CONFIRM_Q),
    ("Wait until a clinical test confirms it.", CONFIRM_Q),
]


def test_must_fire_sentences():
    for summary, q in MUST_FIRE:
        _, added = C.apply("typical", summary, [])
        check(f"{q!r} for {summary!r}", added == [q], repr(added))


def test_the_negation_window_is_a_few_words():
    """A negator far back in the same clause is about something else."""
    s = "Your result from the older chip that never covered the newer gene panel positions needs clinical confirmation."
    _, added = C.apply("typical", s, [])
    check("a 'never' nine words back does not cancel it", added == [CONFIRM_Q], repr(added))


def test_uncertain_call_is_low_confidence_in_carried():
    # Low confidence is judged on the merged sources, so carried() records
    # no site kind for it; what matters is that it is not "not determined".
    for v in ("intermediate; uncertain call", "intermediate; uncertain-call"):
        c = C.carried(v, None, [], apoe_hidden=False)
        check(f"{v!r} is not carried as 'not determined'", c.get(C.SITE) != SITE_Q, repr(c))
    c = C.carried("intermediate; provisional", None, [], apoe_hidden=False)
    check("control: 'provisional' is", c.get(C.SITE) == SITE_Q, repr(c))
    _, added = C.apply("intermediate; uncertain-call", None, [{"source": "SNPedia", "call_quality": {"grade": "capped"}}])
    check("and it already covers the low-confidence caveat", added == [], repr(added))


def test_hidden_checks_in_carried_and_required():
    c = C.carried("typical; key site not determined", None, [], apoe_hidden=True)
    check("hidden: a verdict's site words are not carried", C.SITE not in c, repr(c))
    c = C.carried("typical; key site not determined", None, [], apoe_hidden=False)
    check("shown: they are", c.get(C.SITE) == SITE_Q, repr(c))
    _, added = C.apply("typical", "Your genotype was called with low confidence.", [], apoe_hidden=True)
    check("hidden: a lead's low confidence is not read either", added == [], repr(added))


def test_also_not_determined_beats_low_confidence():
    capped = {"source": "SNPedia", "evidence_tier": "T2", "call_quality": {"grade": "capped"}}
    _, added = C.apply("typical", None, [capped], also={C.SITE: SITE_Q})
    check("a member's 'not determined' wins over the merged low confidence", added == [SITE_Q], repr(added))


CAPPED = lambda id: item("SNPedia", id, magnitude=3, call_quality={"grade": "capped", "label": "low confidence (in MHC)"})
UNNAMED = "Your cholesterol tilt is typical; a key gene could not be determined."


def test_hidden_flag_through_merge_groups():
    a = D._clean_insight(raw([1], title="A", verdict="typical", summary=UNNAMED), {1: CAPPED(1)}, apoe_hidden=True)
    check("member, hidden: low confidence from its source, not the lead's site",
          a["verdict"] == f"typical; {LOW_Q}", repr(a["verdict"]))
    group = [{"members": [0], "title": "A", "verdict": "typical", "body": "b", "summary": UNNAMED}]
    hidden = D._merge_groups([a], group, apoe_hidden=True)
    check("merge, hidden: no site caveat", hidden and hidden[0]["verdict"] == f"typical; {LOW_Q}",
          repr(hidden and hidden[0]["verdict"]))
    shown = D._merge_groups([a], group, apoe_hidden=False)
    check("merge, shown: the lead's site caveat", shown and shown[0]["verdict"] == f"typical; {SITE_Q}",
          repr(shown and shown[0]["verdict"]))
    # The member carries the same unnamed lead; hidden, it must not reach the
    # union either.
    group2 = [{"members": [0], "title": "A", "verdict": "typical", "body": "b", "summary": "Typical."}]
    hidden2 = D._merge_groups([a], group2, apoe_hidden=True)
    check("hidden: the member's lead adds no site caveat through the union",
          hidden2 and hidden2[0]["verdict"] == f"typical; {LOW_Q}", repr(hidden2 and hidden2[0]["verdict"]))


def test_hidden_flag_through_merge_domain():
    a = D._clean_insight(raw([1], title="A", verdict="typical", summary=UNNAMED), {1: CAPPED(1)}, apoe_hidden=True)
    b = D._clean_insight(raw([2], title="B", verdict="typical", summary="Typical."), {2: CAPPED(2)}, apoe_hidden=True)
    reply = json.dumps([{"members": [0, 1], "title": "AB", "verdict": "typical", "body": "b", "summary": UNNAMED}])
    out = D._merge_domain([a, b], lambda prompt, timeout_ms=0: reply, apoe_hidden=True)
    check("one merged insight", len(out) == 1, repr([o["title"] for o in out]))
    check("hidden through _merge_domain: no site caveat", out[0]["verdict"] == f"typical; {LOW_Q}", repr(out[0]["verdict"]))
    out = D._merge_domain([a, b], lambda prompt, timeout_ms=0: reply, apoe_hidden=False)
    check("shown through _merge_domain: the site caveat", out[0]["verdict"] == f"typical; {SITE_Q}", repr(out[0]["verdict"]))


def test_validate_batch_passes_the_flag_to_clean_insight():
    chunk = [dict(CAPPED(1), evidence_tier="T3", tier_rule="snpedia")]
    parsed = [raw([1], verdict="typical", summary=UNNAMED)]
    accepted, rejected = D._validate_batch(parsed, chunk, {1: chunk[0]}, [], apoe_hidden=True)
    check("accepted: the cited call supports 'not determined'", len(accepted) == 1 and not rejected, repr(rejected))
    check("hidden reached _clean_insight: low confidence, not the lead's site",
          accepted and accepted[0]["verdict"] == f"typical; {LOW_Q}", repr(accepted and accepted[0]["verdict"]))


def test_apoe_hidden_is_a_required_keyword():
    chunk = {1: item("SNPedia", 1, magnitude=3)}
    for name, call in [
        ("_clean_insight", lambda: D._clean_insight(raw([1]), chunk)),
        ("_merge_groups", lambda: D._merge_groups([], [])),
        ("_merge_domain", lambda: D._merge_domain([], lambda *a, **k: "[]")),
        ("_validate_batch", lambda: D._validate_batch([], [], {}, [])),
        ("_members_caveats", lambda: D._members_caveats([])),
        ("_caveat_verdict", lambda: D._caveat_verdict("v", None, [])),
    ]:
        try:
            call()
            check(f"{name} without apoe_hidden raises", False)
        except TypeError:
            check(f"{name} without apoe_hidden raises", True)


def test_validator_hidden_rule_covers_every_field():
    from backend.services.insight_validator import validate_insight
    gwas = dict(LDL_GWAS, evidence_tier="T3", tier_rule="gwas")

    def problems(r, items=(gwas,), hidden=True):
        return [p for p in validate_insight(r, list(items), tier="T3", action_allowed=False, apoe_hidden=hidden)
                if "not determined" in p]

    check("verdict only: rejected", problems(raw([1], verdict="typical; key site not determined",
                                                  summary="Your result is typical.")))
    for field, text in [("body", "The status of a key gene is unknown."),
                        ("technical_detail", "Two positions not determined."),
                        ("what_would_change_this", "A gene that could not be read would change this."),
                        ("title", "Cholesterol (gene withheld)"),
                        ("action", "Ask about the unresolved site.")]:
        check(f"{field}: rejected", problems(raw([1], summary="Typical.", **{field: text})), field)
    check("negated still counts (no key site was left undetermined)",
          problems(raw([1], summary="No key site was left undetermined.")))
    check("shown: the rule does not apply", not problems(raw([1], verdict="typical; key site not determined"),
                                                         hidden=False))
    status = dict(gwas, source="SiteCall", status="not_determined")
    check("allowed on a cited item whose status is not_determined",
          not problems(raw([1], summary=UNNAMED), items=(status,)))
    prov = dict(gwas, source="PharmCAT", confirmation=D.PGX_REFERENCE_UNCONFIRMED_LABEL)
    check("allowed on a cited provisional PGx item", not problems(raw([1], summary=UNNAMED), items=(prov,)))


def test_merge_keeps_a_verdict_only_caveat():
    a = D._clean_insight(raw([1], title="A", verdict="variant present, unconfirmed", summary="You carry one copy."),
                         {1: item("SNPedia", 1, magnitude=3)}, apoe_hidden=False)
    check("the member's verdict stands as written", a["verdict"] == "variant present, unconfirmed", repr(a["verdict"]))
    merged = D._merge_groups([a], [{"members": [0], "title": "A", "verdict": "variant present", "body": "b",
                                    "summary": "You carry one copy."}], apoe_hidden=False)
    check("the merged verdict keeps it", merged[0]["verdict"] == f"variant present; {CONFIRM_Q}",
          repr(merged[0]["verdict"]))


def test_merged_rewrite_is_apoe_checked_when_hidden():
    """The merge writes new text; with APOE hidden it gets the same checks
    as a generated insight, and a hit keeps the domain unmerged."""
    a = D._clean_insight(raw([1], title="A", verdict="typical", summary="Typical."),
                         {1: dict(LDL_GWAS)}, apoe_hidden=True)
    b = D._clean_insight(raw([2], title="B", verdict="typical", summary="Typical."),
                         {2: dict(LDL_GWAS, id=2, rsid="rs2")}, apoe_hidden=True)
    base = {"members": [0, 1], "title": "AB", "verdict": "typical", "body": "Merged.", "summary": "Typical."}
    for label, extra in [("an APOE mention in the body", {"body": "Your APOE ε4 status shapes this."}),
                         ("Alzheimer's in what_would_change_this", {"what_would_change_this": "An Alzheimer's panel."}),
                         ("an unnamed 'not determined' with no supporting source",
                          {"summary": "A key gene could not be determined."})]:
        check(f"hidden, {label}: unmerged", D._merge_groups([a, b], [dict(base, **extra)], apoe_hidden=True) is None)
        out = D._merge_domain([a, b], lambda p, timeout_ms=0, g=dict(base, **extra): json.dumps([g]),
                              apoe_hidden=True)
        check(f"hidden, {label}: _merge_domain keeps both members", [o["title"] for o in out] == ["A", "B"],
              repr([o["title"] for o in out]))
    check("hidden, clean text: merges", len(D._merge_groups([a, b], [base], apoe_hidden=True) or []) == 1)
    check("shown, an APOE mention: merges as before",
          len(D._merge_groups([a, b], [dict(base, body="Your APOE ε4 status shapes this.")], apoe_hidden=False) or []) == 1)


def test_a_later_unnegated_match_still_counts():
    """The first match is negated; every later start is still tried."""
    s = "You don't need a clinical test to confirm the first reading; the second one is needed to confirm."
    _, added = C.apply("typical", s, [])
    check("the second clause's claim counts", added == [CONFIRM_Q], repr(added))


def test_a_members_lead_low_confidence_does_not_reach_the_merge():
    """Low confidence is judged on the merged sources: a member whose lead
    says so, merged with a strong member, does not carry it over."""
    weak = D._clean_insight(raw([1], title="W", verdict="poor metabolizer",
                                summary="Your genotype was called with low confidence."),
                            {1: item("SNPedia", 1, magnitude=3)}, apoe_hidden=False)
    check("alone, its lead gives it the caveat", weak["verdict"] == f"poor metabolizer; {LOW_Q}", repr(weak["verdict"]))
    strong = D._clean_insight(raw([2], title="S", verdict="poor metabolizer", summary="Typical."),
                              {2: item("PharmGKB", 2, evidence_level="1A")}, apoe_hidden=False)
    merged = D._merge_groups([weak, strong], [{"members": [0, 1], "title": "WS", "verdict": "poor metabolizer",
                                               "body": "m", "summary": "Your metabolism is slower than average."}],
                             apoe_hidden=False)
    check("merged: not carried over", merged[0]["verdict"] == "poor metabolizer", repr(merged[0]["verdict"]))


def test_generate_passes_the_hidden_flag_to_the_merge():
    """_generate wires apoe_hidden from the person's disclosure into the
    merge pass. Everything around it is stubbed; the merge records what it
    was given and stops the run."""
    import backend.database as DB
    from backend.services import disclosure as DS, insight_llm as LLM

    class Conn:
        def close(self):
            pass

    class Stop(Exception):
        pass

    seen = {}

    def fake_merge(insights, ask, **kw):
        seen.update(kw, n=len(insights))
        raise Stop()

    sig = {"source": "GWAS", "id": 0, "rsid": None, "gene": "G", "trait": "LDL cholesterol",
           "evidence_tier": "T3", "tier_rule": "gwas"}
    reply = json.dumps([{"domain": "heart-metabolic", "title": "Cholesterol", "verdict": "typical",
                         "confidence": "preliminary", "summary": "Your result is typical.", "body": "b",
                         "action": None, "source_ids": [0], "data_refs": []}])
    saved = {name: getattr(D, name) for name in ("_gather_signal", "_gather_phenotype", "_set_run", "_clear_cancel",
                                                 "_touch_run", "_stop_if_cancelled", "_log_rejections", "_ask",
                                                 "_merge_domain", "_notify_check")}
    saved_db, saved_disc, saved_backend = DB.get_db_connection, DS.apoe_disclosure, LLM.backend
    try:
        for hidden, disclosure in ((True, "hide"), (False, "show")):
            seen.clear()
            D._gather_signal = lambda conn, uid: [dict(sig)]
            D._gather_phenotype = lambda conn, uid: {}
            for name in ("_set_run", "_clear_cancel", "_touch_run", "_stop_if_cancelled", "_log_rejections",
                         "_notify_check"):
                setattr(D, name, lambda *a, **k: None)
            D._ask = lambda prompt, **k: reply
            D._merge_domain = fake_merge
            DB.get_db_connection = lambda: Conn()
            DS.apoe_disclosure = lambda conn, uid, d=disclosure: d
            LLM.backend = lambda: "channel"
            D._generate("7")
            check(f"disclosure {disclosure!r}: the merge ran", seen.get("n") == 1, repr(seen))
            check(f"disclosure {disclosure!r}: apoe_hidden={hidden} reached it", seen.get("apoe_hidden") is hidden,
                  repr(seen))
    finally:
        for name, fn in saved.items():
            setattr(D, name, fn)
        DB.get_db_connection, DS.apoe_disclosure, LLM.backend = saved_db, saved_disc, saved_backend


FINAL_MUST_NOT_FIRE = [
    # "not confirmed" about the research, not the person's call
    "The link to heart disease is not confirmed in other populations.",
    "This association is not yet confirmed by replication.",
    "The effect is not confirmed outside European cohorts.",
    "The association has not been confirmed by later studies.",
    "This variant has not been confirmed by replication.",
    "Your result is not confirmed by other cohorts.",
    "It hasn't been confirmed.",
    # "neither" in other senses
    "Neither site was read with low confidence; both calls are solid.",
    "Neither copy is read as pathogenic in ClinVar.",
    "Neither variant was called a risk allele by the study.",
    # comma asides keep the negation
    "Nothing here, in our view, needs clinical confirmation.",
    "You don't, in this case, need a clinical test to confirm it.",
]


def test_negative_claim_rule_is_the_listed_words_on_the_claim():
    """Rule-level pins for the geneticist's spec: only the listed un- words
    make a claim negative ("until" and "under" do not), and the test is
    run on the claim group, not the whole match."""
    for w in ("unconfirmed", "undetermined", "unresolved", "uncalled", "unknown", "unavailable", "uncertain"):
        check(f"{w!r} is a negative claim", bool(C._NEGATIVE_CLAIM.search(w)))
    for w in ("until", "under", "understand", "unusual"):
        check(f"{w!r} is not", not C._NEGATIVE_CLAIM.search(w))
    # The whole match carries "unresolved"; the claim ("is needed to
    # confirm") does not, so the "without" before the claim negates it.
    s = "The clinical test of an unresolved site without delay is needed to confirm it."
    m = C._LEAD_CONFIRM.search(s)
    check("the claim group is what is judged", C._claim_text(m) == "is needed to confirm", repr(C._claim_text(m)))
    check("so 'without' negates it", not C._lead_says(C._LEAD_CONFIRM, s))


def test_final_round_must_not_fire():
    for summary in FINAL_MUST_NOT_FIRE:
        _, added = C.apply("typical", summary, [], apoe_hidden=False)
        check(f"no caveat for {summary!r}", added == [], repr(added))


def test_comma_aside_rule_keeps_a_real_break():
    _, added = C.apply("typical", "Because the chip did not assay rs429358, APOE could not be determined.", [],
                       apoe_hidden=False)
    check("a long clause after the comma is its own clause", added == [SITE_Q], repr(added))
    check("the comma pair around 'in our view' is not a break",
          C._comma_breaks("Nothing here, in our view, needs it.") == [])
    one = "No reads covered it, which could not be called."
    check("one comma is a break", C._comma_breaks(one) == [one.index(",")], repr(C._comma_breaks(one)))


def test_hidden_rule_catches_not_called_and_determined_by():
    for text in ("The key site was not called.", "There is no call at one position.", "One position is uncalled.",
                 "One key gene was not determined by your sequencing."):
        check(f"hidden check sees {text!r}", C.says_not_determined(text))
    from backend.services.insight_validator import validate_insight
    item = dict(LDL_GWAS, evidence_tier="T3", tier_rule="gwas")
    p = validate_insight(raw([1], summary="One key gene was not determined by your sequencing."), [item],
                         tier="T3", action_allowed=False, apoe_hidden=True)
    check("and the validator rejects it when hidden", any("not determined" in x for x in p), repr(p))
    _, added = C.apply("typical", "Eye color is not determined by a single gene.", [], apoe_hidden=False)
    check("the caveat patterns keep their 'by' exclusion", added == [], repr(added))


def test_non_string_text_fields_are_rejected():
    chunk = {1: item("SNPedia", 1, magnitude=3)}
    for field, value in [("body", ["a key gene was not determined"]), ("summary", {"t": "x"}),
                         ("verdict", 3), ("title", ["T"]), ("action", ["do it"]),
                         ("technical_detail", 1.5), ("what_would_change_this", ["x"])]:
        out = D._clean_insight(raw([1], **{field: value}), chunk, apoe_hidden=False)
        check(f"_clean_insight drops a non-string {field}", out is None, repr(out and out.get(field)))
    ok = D._clean_insight(raw([1], summary=None, action=None, technical_detail=None, what_would_change_this=None),
                          chunk, apoe_hidden=False)
    check("null is fine where the field allows it", ok is not None)
    a = D._clean_insight(raw([1], title="A"), chunk, apoe_hidden=False)
    b = D._clean_insight(raw([2], title="B"), {2: item("SNPedia", 2, magnitude=3)}, apoe_hidden=False)
    for field, value in [("body", ["a key gene was not determined"]), ("summary", ["x"]), ("verdict", ["x"])]:
        g = {"members": [0, 1], "title": "AB", "verdict": "v", "body": "b", "summary": "s", field: value}
        out = D._merge_groups([a, b], [g], apoe_hidden=False)
        check(f"_merge_groups skips a group with a non-string {field}",
              out is not None and sorted(o["title"] for o in out) == ["A", "B"], repr(out and [o["title"] for o in out]))


def test_more_required_keywords():
    from backend.services.insight_validator import validate_insight
    for name, call in [("validate_insight", lambda: validate_insight({}, [], tier="T3", action_allowed=False)),
                       ("carried", lambda: C.carried("v", None, [])),
                       ("missing", lambda: C.missing("v", None, []))]:
        try:
            call()
            check(f"{name} without apoe_hidden raises", False)
        except TypeError:
            check(f"{name} without apoe_hidden raises", True)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
