#!/usr/bin/env python3
"""APOE in text: the two tiers and provenance (HUD-109 §3, §9.15–16).

Tier S is hidden in every piece of a person's text while APOE is not shown.
Tier P only in text generated while APOE was shown or of unknown
provenance. The patterns are written once (backend/services/disclosure.py)
and run in Python (re), in SQLite (the regexp_like/regexp_replace functions
sqlite_functions() registers) and in Postgres (AREs, `\\y` for `\\b`). This
file checks Python and SQLite agree on the corpus; the Postgres half runs
the same corpus in CI's `rls` job (backend/services/test_sql_reader_rls.py
imports CORPUS from here).

    .venv/bin/python backend/services/test_apoe_text.py
"""

from __future__ import annotations

import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")

from backend.services import disclosure as DISC  # noqa: E402

# (text, tier S?, tier P?) — P only matters where S is false.
TIER_S_HITS = (
    "APOE", "ApoE4 carrier", "apo E3", "APOE-ε4", "APOE ɛ4", "APOE Ε4", "apoE e4", "APOE epsilon 4",
    "ε4", "ɛ2 allele", "ε3/ε4", "epsilon 2", "epsilon-4", "e3/e4", "E3 / E4", "e2e4", "you are e3e4",
    "E4 carrier", "e4 non-carrier", "e2 homozygote", "E4 positive", "e3 status",
    "apolipoprotein E", "Apolipoprotein-E",
    "Alzheimer's disease", "Alzheimer’s", "alzheimers", "late-onset Alzheimer disease",
    "dysbetalipoproteinemia", "familial dysbetalipoproteinaemia", "type III hyperlipoproteinemia",
    "type 3 hyperlipoproteinaemia", "broad beta disease", "remnant removal disease",
    "lipoprotein glomerulopathy", "APOE3-Ch", "APOE Christchurch", "Christchurch variant",
    "TOMM40 523 poly-T", "TOMM40 '523 poly T length", "rs10524523",
    "amyloid beta", "amyloid-β", "amyloid plaques", "amyloid PET", "amyloid positivity",
    "Aβ42", "Aβ40", "Aβ42/40", "p-tau217", "ptau181", "p-tau 231", "mild cognitive impairment",
    "rs429358", "rs7412", "rs769449", "rs4420638", "rs62117160", "rs4803766",
    "PGS000334", "PGS004092 percentile",
)
TIER_P_HITS = (
    "regular exercise lowers dementia risk", "dementia", "all-cause dementia", "Dementia risk",
    "cognitive decline", "slower cognitive decline with exercise",
    "PGS000019", "PGS000061 percentile", "PGS002269",
    "frontotemporal. Dementia",        # a qualifier in another sentence doesn't count
    "Protecting vascular health lowers your dementia risk",   # not adjacent: qualifies nothing
    "vascular dementia and all-cause dementia",               # the second is unqualified
    "frontotemporal lobar degeneration and dementia",
)
NEVER = (
    "apolipoprotein B", "ApoB", "apoA1", "apo(a)", "Lp(a)", "apoptosis", "APOB",
    "TOMM40", "APOC1", "APOC2 deficiency", "NECTIN2",
    "frontotemporal dementia", "dementia with Lewy bodies", "Lewy body dementia", "vascular dementia",
    "Parkinson's disease dementia", "Parkinson’s dementia", "Huntington's disease",
    "Lewy body dementia risk", "dementia with Lewy body", "Parkinson disease dementia",
    "vitamin E", "vitamin E 400", "E3 ubiquitin ligase", "PKC epsilon", "epsilon-aminocaproic acid",
    "transthyretin amyloidosis", "AL amyloidosis", "serum amyloid A",
    "IgE", "HbE", "e-cigarette", "rs74", "rs7400", "longevity", "eye color", "PGS000125",
)
CORPUS = ([(t, True, None) for t in TIER_S_HITS] + [(t, False, True) for t in TIER_P_HITS]
          + [(t, False, False) for t in NEVER])

_fails: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  ok   {name}")
    else:
        _fails.append(name)
        print(f"  FAIL {name}" + (f": {detail!r}" if detail is not None else ""))


def test_python_tiers():
    print("Python")
    for text, s, p in CORPUS:
        if s:
            check(f"S {text!r}", DISC.tier_s(text))
        else:
            check(f"not S {text!r}", not DISC.tier_s(text))
            check(f"{'P' if p else 'not P'} {text!r}", DISC.tier_p(text) == p)


def _sqlite():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    DISC.sqlite_functions(conn)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT, b TEXT, prov TEXT)")
    return conn


def test_sqlite_agrees_with_python():
    print("SQLite agrees with Python")
    conn = _sqlite()
    for i, (text, _, _) in enumerate(CORPUS):
        conn.execute("INSERT INTO t (id, a) VALUES (?, ?)", (i, text))
    s_sql = f"regexp_like(COALESCE(a, ''), '{DISC.TIER_S_SQL}', 'i')"
    p_sql = f"regexp_like(regexp_replace(COALESCE(a, ''), '{DISC.MASK_SQL}', ' ', 'gi'), '{DISC.TIER_P_SQL}', 'i')"
    got = {r["a"]: (bool(r["s"]), bool(r["p"])) for r in conn.execute(f"SELECT a, {s_sql} AS s, {p_sql} AS p FROM t")}
    bad = [t for t, _, _ in CORPUS if got[t] != (DISC.tier_s(t), DISC.tier_p(t))]
    check("every corpus line: SQLite (Postgres pattern, \\y) == Python", not bad, bad)
    # text_sql over two columns joined: no pattern crosses the join, so the
    # result equals checking each column on its own.
    conn.execute("DELETE FROM t")
    pairs = [("frontotemporal", "dementia"), ("TOMM40", "523"), ("cognitive", "decline"), ("apo", "E4"),
             ("type III", "hyperlipoproteinemia"), ("ApoE4", "fine"), ("fine", "dementia")]
    for i, (a, b) in enumerate(pairs):
        conn.execute("INSERT INTO t (id, a, b) VALUES (?, ?, ?)", (i, a, b))
    hits = {(r["a"], r["b"]) for r in conn.execute(f"SELECT a, b FROM t WHERE {DISC.text_sql(('a', 'b'))}")}
    want = {(a, b) for a, b in pairs if DISC.mentions_apoe(a, b)}
    check("text_sql over joined columns == mentions_apoe per column", hits == want, (hits, want))


def test_prefilters_are_implied_by_the_tiers():
    """SQL runs each expensive pattern only where its cheap prefilter
    matches: every match of a tier must match its prefilter, or SQL and
    Python part ways."""
    import re
    print("Prefilters")
    pre_s = re.compile(DISC.S_PREFILTER, re.I)
    pre_p = re.compile(DISC.P_PREFILTER, re.I)
    for text, s, p in CORPUS:
        if DISC.tier_s(text):
            check(f"S prefilter passes {text!r}", bool(pre_s.search(text)) or bool(re.search(DISC.RSID_PREFILTER, text, re.I))
                  or bool(re.search(DISC.PGS_PREFILTER, text, re.I)))
        if DISC.tier_p(text):
            check(f"P prefilter passes {text!r}", bool(pre_p.search(text)))


def test_sql_patterns_survive_the_connection_wrapper():
    print("SQL patterns")
    for name, pat in (("TIER_S", DISC.TIER_S_SQL), ("TIER_P", DISC.TIER_P_SQL), ("MASK", DISC.MASK_SQL)):
        check(f"{name}: no ? or % (the wrapper rewrites both, even in literals)", "?" not in pat and "%" not in pat)
        check(f"{name}: Postgres word boundaries, never \\b (backspace in an ARE)", "\\b" not in pat)
    check("the Tier S rsIDs are generated from the list",
          all(r in DISC.TIER_S for r in ("rs769449", "rs62117160", "rs10524523")))
    check("every Alzheimer's score id is Tier S", all(p in DISC.TIER_S for p in DISC.ALZHEIMER_PGS_IDS))
    check("every other gated score id is Tier P, not S",
          all(p in DISC.TIER_P and p not in DISC.TIER_S for p in DISC.REGION_PGS_IDS))


def test_provenance():
    """§9.16: by who wrote it, under which preference."""
    print("Provenance")
    exercise = {"title": "Move more", "body": "regular exercise lowers dementia risk"}
    ftd = {"title": "Frontotemporal dementia", "body": "x"}
    apoe = {"title": "APOE ɛ4", "body": "x"}
    for prov, hidden_gen in (("hide", True), ("ask", True), ("show", False), (None, False)):
        check(f"exercise/dementia generated under {prov!r}: {'shown' if hidden_gen else 'hidden'}",
              DISC.insight_is_apoe({**exercise, DISC.PROVENANCE: prov}) == (not hidden_gen))
        check(f"frontotemporal dementia under {prov!r}: shown", not DISC.insight_is_apoe({**ftd, DISC.PROVENANCE: prov}))
        check(f"APOE ɛ4 under {prov!r}: hidden", DISC.insight_is_apoe({**apoe, DISC.PROVENANCE: prov}))
    check("a row without the column is unknown provenance: hidden", DISC.insight_is_apoe(exercise))
    # The same in SQL, with the provenance column.
    conn = _sqlite()
    rows = [(1, "regular exercise lowers dementia risk", "hide"), (2, "regular exercise lowers dementia risk", "ask"),
            (3, "regular exercise lowers dementia risk", "show"), (4, "regular exercise lowers dementia risk", None),
            (5, "Frontotemporal dementia", None), (6, "Frontotemporal dementia", "hide"),
            (7, "APOE ɛ4", "hide"), (8, "APOE ɛ4", None)]
    conn.executemany("INSERT INTO t (id, a, prov) VALUES (?, ?, ?)", rows)
    hidden = {r[0] for r in conn.execute(f"SELECT id FROM t WHERE {DISC.text_sql(('a',), 'prov')}")}
    check("SQL: hidden = generated under show or unknown for dementia; APOE always",
          hidden == {3, 4, 7, 8}, hidden)
    py = {i for i, a, prov in rows if DISC.insight_is_apoe({"title": a, DISC.PROVENANCE: prov})}
    check("SQL and Python agree on provenance", hidden == py, (hidden, py))


def test_validator_holds_hidden_generation_to_tier_s():
    from backend.services.insight_validator import validate_insight
    print("Validator")
    ok = {"title": "Exercise", "summary": "Regular exercise lowers dementia risk.", "body": "Walk daily.",
          "verdict": "x", "source_ids": []}
    bad = {**ok, "summary": "Your APOE ɛ4 raises risk."}
    v_ok = validate_insight(ok, [], tier="T3", action_allowed=False, apoe_hidden=True)
    v_bad = validate_insight(bad, [], tier="T3", action_allowed=False, apoe_hidden=True)
    check("dementia in text generated while hidden passes", not any(p.startswith("apoe:") for p in v_ok), v_ok)
    check("APOE ɛ4 in text generated while hidden is rejected", any(p.startswith("apoe:") for p in v_bad), v_bad)


def test_the_in_app_model_is_told_not_to_infer_apoe():
    """§4.4: the accepted residual's third condition."""
    from backend.services import dna_insights
    note = dna_insights._APOE_HIDDEN_NOTE
    check("the hidden note forbids inferring APOE from neighboring variants",
          "infer" in note and "neighboring variants" in note and "TOMM40" in note)
    from backend.routers.mcp import TOOL_DESCRIPTIONS
    desc = TOOL_DESCRIPTIONS["get_genetic_risk"]["description"]
    check("get_genetic_risk tells the model not to infer it from neighbors", "neighboring variants" in desc, desc[:200])


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                _fails.append(f"{name}: {type(e).__name__}: {e}")
    print(f"\n{'all passed' if not _fails else f'{len(_fails)} failed: ' + ', '.join(_fails[:10])}")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(_run())
