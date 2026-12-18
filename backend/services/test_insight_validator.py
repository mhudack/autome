#!/usr/bin/env python3
"""The validator around the insight generator, against known-bad outputs
including known-jargony ones.

    .venv/bin/python backend/services/test_insight_validator.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import insight_validator as V  # noqa: E402

PAYLOAD = [
    {"id": 1, "source": "PRS", "evidence_tier": "T1", "tier_rule": "prs: n=388,324, externally validated",
     "trait": "Late-onset Alzheimer's disease", "pgs_id": "PGS000334", "percentile": 45.4, "coverage": 1.0},
    {"id": 2, "source": "ClinVar", "evidence_tier": "T1", "tier_rule": "clinvar: P/LP, >= 2 stars, ACMG SF v3.2 gene",
     "rsid": "rs1800562", "gene": "HFE", "genotype": "0/1", "depth": 38, "significance": "Pathogenic"},
]


def test_acceptance_rejections():
    bad = {"summary": "You carry 273 associations for intelligence.", "body": "Body text here.",
           "verdict": "typical", "source_ids": [1]}
    problems = V.validate_insight(bad, PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)
    assert any("association count" in p for p in problems), problems
    assert any("number 273" in p for p in problems), problems
    bad = {"summary": "Your rs1800562 variant matters.", "body": "Body.", "verdict": "carrier", "source_ids": [2]}
    problems = V.validate_insight(bad, PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)
    assert any("bare rsID" in p for p in problems), problems


def test_good_plain_language_passes():
    good = {"summary": "You carry one copy of a change in a gene that controls iron. On its own it rarely causes harm.",
            "body": "One copy of this change is common. It does not usually raise iron on its own.\n\n"
                    "Your last two iron readings were normal, which fits.\n\nA yearly check is enough.",
            "verdict": "carrier — one copy", "source_ids": [2], "action": "Ask for ferritin with the next blood test.",
            "technical_detail": "rs1800562 (HFE C282Y) 0/1, depth 38; ClinVar Pathogenic, 2 stars."}
    problems = V.validate_insight(good, PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)
    assert problems == [], problems


def test_rules_each_bite():
    base = {"summary": "Your score sits a little above average.", "body": "That is a small tilt, not a diagnosis.",
            "verdict": "typical", "source_ids": [1]}
    p = V.validate_insight(dict(base, verdict="elevated risk"), PAYLOAD, tier="T3", action_allowed=False, apoe_hidden=False)
    assert any("verdict" in x for x in p)
    p = V.validate_insight(dict(base, action="Do something"), PAYLOAD, tier="T2", action_allowed=False, apoe_hidden=False)
    assert any("action" in x for x in p)
    p = V.validate_insight(dict(base, source_ids=[99]), PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)
    assert any("does not resolve" in x for x in p)
    p = V.validate_insight(dict(base, body="Your LDLR gene is affected."), PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)
    assert any("LDLR" in x for x in p), "a gene absent from the payload"
    p = V.validate_insight(dict(base, body="The study found p=4.9e-324, the floating-point floor."), PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)
    assert any("p-value" in x for x in p)
    p = V.validate_insight(dict(base, body="OR=1.32, β 0.04, 95% CI [1.1-1.5]."), PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)
    assert any("odds ratio" in x for x in p) and any("beta" in x for x in p) and any("confidence interval" in x for x in p)
    jarg = dict(base, body="Your polygenic score is in the 45th percentile of the diplotype.")
    assert not any("polygenic" in x for x in V.validate_insight(jarg, PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)), "style never rejects by default"
    w = V.style_warnings(jarg)
    assert any("polygenic" in x for x in w) and any("diplotype" in x for x in w), "but it is noted"
    assert any("polygenic" in x for x in V.validate_insight(jarg, PAYLOAD, tier="T1", action_allowed=True, strict_style=True, apoe_hidden=False))
    ok = V.style_warnings(dict(base, body="Your polygenic score (a score adding up many small genetic effects) sits near the middle."))
    assert not any("polygenic" in x for x in ok), "glossed in the same sentence"
    assert any("at most 3" in x for x in V.style_warnings(dict(base, summary="One. Two. Three. Four.")))
    assert not any("at most" in x for x in V.style_warnings(dict(base, summary="One. Two. Three.")))
    # A measured value from the context block is a legitimate number.
    ctx = {"blood": [{"biomarker": "LDL", "value": 3.7, "unit": "mmol/L", "date": "2026-05-01"}]}
    p = V.validate_insight(dict(base, body="Your LDL measured 3.7 in May."), PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)
    assert any("number 3.7" in x for x in p), "without the context the number is unknown"
    p = V.validate_insight(dict(base, body="Your LDL measured 3.7 in May."), PAYLOAD, tier="T1", action_allowed=True, context=ctx, apoe_hidden=False)
    assert not any("number 3.7" in x for x in p), "with the context it is known"


def test_numbers_and_renderings():
    pnums = V.numbers_in(V._payload_text(PAYLOAD))
    assert V._number_allowed("45", pnums, "") and V._number_allowed("45.4", pnums, "")
    assert V._number_allowed("8", pnums, "8 in 10"), "a comparison rendering"
    assert V._number_allowed("2018", pnums, ""), "a year"
    assert not V._number_allowed("273", pnums, "")
    assert not V._number_allowed("0.038", pnums, "")


def test_readability_and_payload():
    assert V.flesch_kincaid_grade("The cat sat on the mat. It was warm.") < 5
    dense = ("Notwithstanding the aforementioned considerations, the polygenic architecture demonstrably "
             "encompasses heterogeneous pleiotropic contributions necessitating multivariate interpretation.")
    assert V.flesch_kincaid_grade(dense) > 15
    raw = {"summary": "Fine.", "body": dense, "verdict": "typical", "source_ids": [1]}
    assert not any("reading grade" in x for x in V.validate_insight(raw, PAYLOAD, tier="T1", action_allowed=True, apoe_hidden=False)), "readability is a warning"
    assert any("reading grade" in x for x in V.style_warnings(raw))
    assert V.validate_payload(PAYLOAD) == []
    bad = [dict(PAYLOAD[0], n_associations=273), {"id": 3, "source": "GWAS"}]
    problems = V.validate_payload(bad)
    assert any("n_associations" in p for p in problems) and any("missing evidence_tier" in p for p in problems)


def test_answers_is_this_good_or_not():
    """HUD-334: the folate-enzyme insight that said only "two copies of a common, milder variant"."""
    vague = {"summary": "You carry two copies of a common, milder version of a folate enzyme gene.",
             "body": "Many people carry it. Your folate was in range.", "action": None}
    problems = V.answer_problems(vague)
    assert any("no direction" in p for p in problems) and any("no so-what" in p for p in problems), problems
    good = {"summary": "This version makes the enzyme work a little slower, which can nudge folate use up. "
                       "Your folate is in range. No action needed.",
            "body": "It is a small effect.", "action": None}
    assert V.answer_problems(good) == [], V.answer_problems(good)
    with_action = dict(vague, summary="This version makes the enzyme slower.", action="Ask for a folate test.")
    assert V.answer_problems(with_action) == []
    assert any("no so-what" in p for p in V.answer_problems(dict(good, summary="This makes the enzyme slower.")))
    assert any("answer:" in x for x in V.style_warnings(vague)), "reported with the style notes, not fatal"
    # Loose words that are not answers (QA/PM review): none of these may pass.
    for summ in ("You carry two copies of a common variant that many people get.",
                 "Slower enzyme. Don't take action.", "Many people keep this one for life."):
        assert any("no so-what" in p for p in V.answer_problems({"summary": summ, "body": "", "action": "  "})), summ
    assert any("no so-what" in p for p in V.answer_problems(
        {"summary": "Slower enzyme.", "body": "No action needed.", "action": "null"})), "summary only"
    assert V.answer_problems({"summary": "No effect on folate. Nothing to worry about.", "body": "", "action": None}) == []
    assert any("no direction" in p for p in V.answer_problems(
        {"summary": "You may have more of it. No action needed.", "body": "Common.", "action": None}))
    assert V.answer_problems({"summary": "", "body": "", "action": None}) and V.answer_problems({})
    assert any("answer:" in x for x in V.validate_insight(
        dict(vague, verdict="typical", source_ids=[1]), PAYLOAD, tier="T1", action_allowed=False,
        apoe_hidden=False, strict_style=True))


def test_prompt_asks_the_question():
    from backend.services import dna_insights
    for needle in ("is this good or not", "No action needed.", "Never say it for an ACMG gene", "which direction"):
        assert needle in dna_insights._PROMPT_HEADER, needle


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn(); print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1; print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
