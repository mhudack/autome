#!/usr/bin/env python3
"""The DNA insights pipeline, without a database or a channel.

Everything here was found by the September 2026 genetics audit and none of it
had a test: citations were resolved against the whole signal set rather than
the batch the model saw, so a hallucinated small id from batch twelve borrowed
an expert-panel source from batch one; the confidence clamp covered GWAS only,
so a zero-star ClinVar entry could be "established"; a merge inherited the
strongest member's confidence across heterogeneous sources and overlapping
groups silently dropped support; SNPedia summaries went into the prompt as
plain values with no boundary between data and instruction.

    .venv/bin/python backend/services/test_dna_insights.py
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import dna_insights as D  # noqa: E402

SERVICE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dna_insights.py")
ROUTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "routers", "insights.py")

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


def raw(ids, confidence="established", **extra):
    d = {"domain": "heart-metabolic", "title": "T", "verdict": "v", "body": "b",
         "action": None, "source_ids": ids, "confidence": confidence, "data_refs": []}
    d.update(extra)
    return d


# ─── _parse_insights ────────────────────────────────────────────────────────

def test_parse_insights():
    check("bare array", D._parse_insights('[{"a": 1}]') == [{"a": 1}])
    check("fenced array", D._parse_insights('```json\n[{"a": 1}]\n```') == [{"a": 1}])
    check("prose around the array",
          D._parse_insights('Here you go:\n[{"a": 1}, {"b": 2}]\nDone.') == [{"a": 1}, {"b": 2}])
    check("non-object entries are dropped", D._parse_insights('[1, "x", {"a": 1}]') == [{"a": 1}])
    check("empty array", D._parse_insights("[]") == [])
    for bad in ("no json here", "{}", "", None):
        try:
            D._parse_insights(bad)
            check(f"raises on {bad!r}", False)
        except ValueError:
            check(f"raises on {bad!r}", True)
        except Exception as e:
            check(f"raises ValueError on {bad!r}", False, repr(e))


# ─── _clean_insight: citation scope ─────────────────────────────────────────

def test_citations_resolve_against_the_batch_only():
    """The audit's H1: the chunk the model saw, not the global set."""
    chunk = {i: item("GWAS", i, trait=f"trait {i}", rsid=None) for i in range(25, 50)}
    chunk[30] = item("ClinVar", 30, review_stars=2, review_status="reviewed by expert panel")
    dropped = []
    out = D._clean_insight(raw([3, 30, 99, "30", True]), chunk, dropped, apoe_hidden=False)
    check("the in-batch id resolves", out is not None and len(json.loads(out["sources"])) == 1)
    check("ids outside the batch are dropped and counted", sorted(map(str, dropped)) == ["3", "30", "99", "True"],
          str(dropped))
    check("an all-foreign citation list drops the insight",
          D._clean_insight(raw([1, 2, 3]), chunk, apoe_hidden=False) is None)
    check("no citations drops the insight", D._clean_insight(raw([]), chunk, apoe_hidden=False) is None)
    check("no title drops the insight", D._clean_insight(raw([30], title=""), chunk, apoe_hidden=False) is None)
    check("no body drops the insight", D._clean_insight(raw([30], body=None), chunk, apoe_hidden=False) is None)
    dup = D._clean_insight(raw([30, 30, 30]), chunk, apoe_hidden=False)
    check("a repeated id is one source", dup is not None and len(json.loads(dup["sources"])) == 1)
    check("a bad domain files under other",
          D._clean_insight(raw([30], domain="nonsense"), chunk, apoe_hidden=False)["domain"] == "other")
    refs = D._clean_insight(raw([30], data_refs=["blood_tests", "made_up", 3]), chunk, apoe_hidden=False)
    check("data_refs are validated keys, not model text",
          json.loads(refs["data_refs"]) == [{"label": "Labs", "path": "/blood"}])


# ─── Confidence caps ────────────────────────────────────────────────────────

CAP_CASES = [
    # (label, item, cap)
    ("GWAS", item("GWAS", 1, trait="height", rsid=None), "preliminary"),
    ("PRS", item("PRS", 1, trait="height", rsid=None), "preliminary"),
    ("ClinVar zero stars", item("ClinVar (no assertion criteria)", 1, review_stars=0), "likely"),
    ("ClinVar one star", item("ClinVar", 1, review_stars=1), "established"),
    ("ClinVar two stars", item("ClinVar", 1, review_stars=2), "established"),
    ("SNPedia magnitude 2.5", item("SNPedia", 1, magnitude=2.5, strand="forward"), "likely"),
    ("SNPedia magnitude 4", item("SNPedia", 1, magnitude=4.0, strand="forward"), "likely"),
    ("SNPedia strand ambiguous", item("SNPedia", 1, magnitude=4.0, strand="ambiguous"), "preliminary"),
    ("PharmGKB 1A", item("PharmGKB", 1, evidence_level="1A", strand="forward"), "established"),
    ("PharmGKB 1B", item("PharmGKB", 1, evidence_level="1B", strand="complement"), "established"),
    ("PharmGKB 2A", item("PharmGKB", 1, evidence_level="2A", strand="forward"), "likely"),
    ("PharmGKB 2B", item("PharmGKB", 1, evidence_level="2B", strand=None), "likely"),
    ("PharmGKB 1A strand ambiguous", item("PharmGKB", 1, evidence_level="1A", strand="ambiguous"), "likely"),
    ("ClinGen Pathogenic", item("ClinGen", 1, classification="Pathogenic"), "established"),
    ("ClinGen Likely Pathogenic", item("ClinGen", 1, classification="Likely Pathogenic"), "established"),
    ("ClinGen Uncertain", item("ClinGen", 1, classification="Uncertain Significance"), "preliminary"),
    ("PharmCAT", item("PharmCAT", 1, rsid=None, diplotype="*1/*15"), "established"),
    ("unknown source", item("Somewhere", 1), "preliminary"),
]


def test_item_caps():
    for label, it, cap in CAP_CASES:
        check(f"cap for {label} is {cap}", D._item_max_confidence(it) == cap,
              D._item_max_confidence(it))


def test_clean_insight_applies_every_cap():
    """The model claims 'established' for each; the cap is what survives."""
    for label, it, cap in CAP_CASES:
        out = D._clean_insight(raw([1], confidence="established"), {1: it}, apoe_hidden=False)
        check(f"claimed established over {label} becomes {cap}", out["confidence"] == cap, out["confidence"])
        check(f"rank agrees for {label}", out["rank"] == D._CONF_RANK[cap])
    # A claim below the cap is kept, and nonsense is preliminary.
    strong = {1: item("PharmCAT", 1, rsid=None)}
    check("a lower claim is kept",
          D._clean_insight(raw([1], confidence="preliminary"), strong, apoe_hidden=False)["confidence"] == "preliminary")
    check("an invalid claim is preliminary",
          D._clean_insight(raw([1], confidence="certain"), strong, apoe_hidden=False)["confidence"] == "preliminary")
    check("a missing claim is preliminary",
          D._clean_insight(raw([1], confidence=None), strong, apoe_hidden=False)["confidence"] == "preliminary")
    # The union: one establishing source lifts the ceiling for the set.
    mixed = {1: item("GWAS", 1, trait="x", rsid=None), 2: item("ClinVar", 2, review_stars=1)}
    check("GWAS plus a starred ClinVar entry may be established",
          D._clean_insight(raw([1, 2]), mixed, apoe_hidden=False)["confidence"] == "established")
    weak = {1: item("GWAS", 1, trait="x", rsid=None), 2: item("SNPedia", 2, magnitude=5)}
    check("GWAS plus SNPedia caps at likely",
          D._clean_insight(raw([1, 2]), weak, apoe_hidden=False)["confidence"] == "likely")


def test_source_entries_carry_tier_and_cap():
    out = D._clean_insight(raw([1, 2]), {
        1: item("GWAS", 1, trait="LDL cholesterol", rsid=None),
        2: item("ClinVar", 2, review_stars=1, review_status="criteria provided, single submitter",
                evidence_kind="reviewed", last_evaluated="2024-01-01"),
    }, apoe_hidden=False)
    sources = json.loads(out["sources"])
    by_src = {s["source"].split(" ")[0]: s for s in sources}
    check("GWAS source carries its trait", by_src["GWAS"].get("trait") == "LDL cholesterol")
    check("GWAS source carries a tier", by_src["GWAS"].get("tier") == "association")
    check("ClinVar source carries its tier", by_src["ClinVar"].get("tier") == "reviewed")
    check("every source carries max_confidence",
          all(s.get("max_confidence") in D._CONF_RANK for s in sources))
    check("the ClinVar label carries stars and status", "★" in by_src["ClinVar"]["source"]
          and "single submitter" in by_src["ClinVar"]["source"])


# ─── Merge ──────────────────────────────────────────────────────────────────

def cleaned(id, source, confidence, **extra):
    """A stored insight as _clean_insight would have written it."""
    it = item(source, id, **extra)
    out = D._clean_insight(raw([id], confidence=confidence), {id: it}, apoe_hidden=False)
    assert out is not None
    out["title"] = f"insight {id}"
    return out


def test_merge_rejects_overlapping_groups():
    ins = [cleaned(0, "GWAS", "preliminary", trait="a", rsid=None),
           cleaned(1, "GWAS", "preliminary", trait="b", rsid=None),
           cleaned(2, "GWAS", "preliminary", trait="c", rsid=None)]
    groups = [{"members": [0, 1], "title": "x", "body": "y"},
              {"members": [1, 2], "title": "z", "body": "w"}]
    check("overlap returns None", D._merge_groups(ins, groups, apoe_hidden=False) is None)
    ok = D._merge_groups(ins, [{"members": [0, 1], "title": "x", "body": "y"}], apoe_hidden=False)
    check("a clean grouping merges", ok is not None and len(ok) == 2)
    check("the unplaced member passes through", ok is not None and ok[1]["title"] == "insight 2")


def test_merge_confidence_is_capped_by_the_union():
    est = cleaned(0, "PharmCAT", "established", rsid=None)
    gwas = cleaned(1, "GWAS", "preliminary", trait="t", rsid=None)
    snp = cleaned(2, "SNPedia", "likely", magnitude=4, strand="forward")
    unrev = cleaned(3, "ClinVar (no assertion criteria)", "likely", review_stars=0)

    out = D._merge_groups([est, gwas], [{"members": [0, 1], "title": "x", "body": "y",
                                         "confidence": "established"}], apoe_hidden=False)
    check("PharmCAT plus GWAS keeps established", out[0]["confidence"] == "established")

    out = D._merge_groups([snp, gwas], [{"members": [0, 1], "title": "x", "body": "y",
                                         "confidence": "established"}], apoe_hidden=False)
    check("SNPedia plus GWAS is at most likely, whatever the group claims",
          out[0]["confidence"] == "likely")

    out = D._merge_groups([gwas, cleaned(4, "PRS", "preliminary", trait="t", rsid=None)],
                          [{"members": [0, 1], "title": "x", "body": "y", "confidence": "established"}], apoe_hidden=False)
    check("GWAS plus PRS stays preliminary", out[0]["confidence"] == "preliminary")

    out = D._merge_groups([unrev, gwas], [{"members": [0, 1], "title": "x", "body": "y"}], apoe_hidden=False)
    check("unreviewed ClinVar plus GWAS is likely", out[0]["confidence"] == "likely")

    # Strongest member wins within the cap: a preliminary GWAS member does
    # not drag an established PharmCAT member down.
    out = D._merge_groups([gwas, est], [{"members": [0, 1], "title": "x", "body": "y"}], apoe_hidden=False)
    check("the strongest member's confidence is the group's", out[0]["confidence"] == "established")
    check("the group's rank agrees", out[0]["rank"] == 0)
    sources = json.loads(out[0]["sources"])
    check("sources are unioned", len(sources) == 2)
    check("the merged domain is the first member's", out[0]["domain"] == "heart-metabolic")


def test_merge_ignores_bad_members_and_dedupes_sources():
    a = cleaned(0, "ClinVar", "established", review_stars=1, rsid="rs1")
    b = cleaned(1, "ClinVar", "established", review_stars=1, rsid="rs1")
    out = D._merge_groups([a, b], [{"members": [0, 1, 1, 7, -1, "0", True], "title": "x", "body": "y"}], apoe_hidden=False)
    check("bad member ids are skipped, valid ones kept", out is not None and len(out) == 1)
    check("identical citations are deduped", len(json.loads(out[0]["sources"])) == 1)
    out = D._merge_groups([a, b], [{"members": [0], "body": "y"}], apoe_hidden=False)
    check("a group without a title is skipped and its members pass through", len(out) == 2)
    out = D._merge_groups([a, b], [], apoe_hidden=False)
    check("no groups means nothing changes", [o["title"] for o in out] == ["insight 0", "insight 1"])


def test_merge_domain_falls_back_on_failure():
    ins = [cleaned(0, "GWAS", "preliminary", trait="a", rsid=None),
           cleaned(1, "GWAS", "preliminary", trait="b", rsid=None)]

    def boom(prompt, timeout_ms=0):
        raise RuntimeError("channel down")
    check("a failing ask returns the unmerged list", D._merge_domain(ins, boom, apoe_hidden=False) is ins)

    def overlap(prompt, timeout_ms=0):
        return json.dumps([{"members": [0, 1], "title": "x", "body": "y"},
                           {"members": [1], "title": "z", "body": "w"}])
    check("an overlapping reply returns the unmerged list", D._merge_domain(ins, overlap, apoe_hidden=False) is ins)
    check("a singleton is not sent anywhere", D._merge_domain(ins[:1], boom, apoe_hidden=False) == ins[:1])

    sent = {}

    def capture(prompt, timeout_ms=0):
        sent["prompt"] = prompt
        return "[]"
    D._merge_domain(ins, capture, apoe_hidden=False)
    check("the merge prompt carries no phenotype block",
          "MEASURED PHENOTYPE" not in sent["prompt"] and "rules 8" not in sent["prompt"])


# ─── Chunking ───────────────────────────────────────────────────────────────

def test_chunks_cover_every_item_once():
    for n in (0, 1, 24, 25, 26, 99, 100):
        items = [{"id": i} for i in range(n)]
        chunks = D._chunk(items, 25)
        flat = [it["id"] for c in chunks for it in c]
        check(f"{n} items: coverage", flat == list(range(n)))
        check(f"{n} items: no chunk is empty", all(chunks) if n else chunks == [])
        check(f"{n} items: no chunk exceeds the size", all(len(c) <= 25 for c in chunks))
        ids = [set(it["id"] for it in c) for c in chunks]
        check(f"{n} items: disjoint",
              sum(len(s) for s in ids) == len(set().union(*ids)) if ids else True)
    try:
        D._chunk([{"id": 0}], 0)
        check("zero size is refused", False)
    except ValueError:
        check("zero size is refused", True)


# ─── Prompt invariants ──────────────────────────────────────────────────────

def test_prompt_header_names_what_it_receives():
    header = D._PROMPT_HEADER
    for src in D.SOURCES:
        check(f"header names source {src!r}", f'"{src}"' in header)
    for key in D.DATA_REFS:
        check(f"header lists data_ref {key!r}", f'"{key}"' in header)
    for slug, _ in D.DOMAINS:
        check(f"header lists domain {slug!r}", f'"{slug}"' in header)
    check("data_refs are in rule 8's block", "data_refs" in header.split("8. A MEASURED")[1])


def test_no_association_counts_reach_the_reader():
    header = D._PROMPT_HEADER
    check("rule 6 forbids counts", "NEVER state" in header and "how many associations" in header)
    check("rule 6 forbids p-values", "Never quote or comment on a p-value" in header)
    check("the count fields are gone from the prompt", "carried_fraction" not in header
          and "n_raise" not in header)
    check("the merge prompt forbids reintroducing counts",
          "Never introduce a count of associations" in D._MERGE_PROMPT)
    bad = [
        "You carry 273 associations for intelligence at p=4e-42",
        "1,384 associations for brain attributes — large load across every structural measure",
        "p=4.9e-324 — the floating-point floor",
        "12 genome-wide significant loci for smoking",
        "you carry 41 of the catalog's 80 hits",
        "a high polygenic load",
        "P < 5 × 10^-8 in the study",
    ]
    for text in bad:
        check(f"flagged: {text[:40]}", D._count_language(text) is not None, text)
    good = [
        "2 effect alleles at rs12206087, β=+0.038 unit [0.032-0.044] (Savage 2018)",
        "your calibrated score sits at the 84th percentile",
        "1 copy of the CYP2C19*2 allele; 3 relatives with the condition",
        "Loci present for nicotine dependence; no calibrated score available.",
        "an iron load test", "measured 4.1 mmol/L in 2026",
    ]
    for text in good:
        check(f"passes: {text[:40]}", D._count_language(text) is None, D._count_language(text))
    items = {1: {"source": "GWAS", "trait": "x", "gene": None, "rsid": None}}
    dropped = D._clean_insight({"domain": "brain", "title": "Brain structure", "verdict": "large load",
                                "body": "You carry 1,384 associations for brain attributes.",
                                "source_ids": [1]}, items, apoe_hidden=False)
    check("an insight stating a count is dropped", dropped is None)
    kept = D._clean_insight({"domain": "brain", "title": "Brain structure", "verdict": "loci present",
                             "body": "Loci present; no calibrated score available.",
                             "source_ids": [1]}, items, apoe_hidden=False)
    check("a neutral note is kept", kept is not None and kept["confidence"] == "preliminary")
    base = [{"domain": "brain", "title": "A", "verdict": "", "confidence": "preliminary", "body": "a",
             "action": None, "sources": json.dumps([{"source": "GWAS", "cap": "preliminary"}]),
             "data_refs": "[]", "rank": 2},
            {"domain": "brain", "title": "B", "verdict": "", "confidence": "preliminary", "body": "b",
             "action": None, "sources": json.dumps([{"source": "GWAS", "cap": "preliminary"}]),
             "data_refs": "[]", "rank": 2}]
    merged = D._merge_groups(base, [{"members": [0, 1], "title": "AB",
                                     "body": "Together 300 associations across the brain."}], apoe_hidden=False)
    check("a merge that reintroduces a count keeps the unmerged list", merged is None)


def test_absence_is_not_reference_in_the_prompt():
    header = D._PROMPT_HEADER
    check("APOE is a source", "APOE" in D.SOURCES)
    check("rule 11 makes the APOE item the only basis", 'source "APOE" is the ONLY basis' in header)
    check("rule 11 forbids negatives without depth", "Never write that the person does not carry" in header
          and '"not determined"' in header)
    check("PharmCAT established needs depth-confirmed reference positions",
          "reference_positions_depth_confirmed" in header)
    called = {"source": "APOE", "status": "called", "diplotype": "ε3/ε4"}
    check("a called APOE can be established", D._item_max_confidence(called) == "established")
    check("an undetermined APOE is preliminary",
          D._item_max_confidence(dict(called, status="not_determined")) == "preliminary")
    src = service_src()
    gather = src[src.index("def _gather_signal("):src.index("def _chunk(")]
    check("PharmCAT items carry the reference-position check", "reference_positions_depth_confirmed" in gather)
    check("the APOE item comes from the stored call", "load_apoe(conn, user_id)" in gather)
    items = {1: {"source": "ClinVar", "rsid": "rs1", "depth": 31, "review_stars": 2},
             2: {"source": "SNPedia", "rsid": "rs2", "depth": 44, "magnitude": 3.0}}
    ins = D._clean_insight({"domain": "heart-metabolic", "title": "T", "body": "b", "source_ids": [1, 2]}, items, apoe_hidden=False)
    check("min and mean depth are stored", ins["min_depth"] == 31 and ins["mean_depth"] == 37.5)
    check("depth rides on the stored source", json.loads(ins["sources"])[0].get("depth") == 31)
    none = D._clean_insight({"domain": "other", "title": "T", "body": "b", "source_ids": [3]},
                            {3: {"source": "GWAS", "trait": "x"}}, apoe_hidden=False)
    check("no cited call, no depth", none["min_depth"] is None and none["mean_depth"] is None)


def test_tiers_are_input_not_output():
    header = D._PROMPT_HEADER
    check("rule 12 says the tier is assigned by rule", "you cannot raise or lower it" in header)
    check("the T3 vocabulary is in the prompt", "descriptive only" in header)
    items = {1: {"source": "SNPedia", "rsid": "rs1", "magnitude": 2.0, "gene": "CSF2RA"}}
    ins = D._clean_insight({"domain": "brain", "title": "CSF2RA", "verdict": "3x schizophrenia risk",
                            "body": "b", "source_ids": [1]}, items, apoe_hidden=False)
    check("a SNPedia-only insight is T3", ins["evidence_tier"] == "T3", ins["evidence_tier"])
    check("and its risk-language verdict is replaced",
          ins["verdict"] == "association reported; not established for you", ins["verdict"])
    items = {2: {"source": "ClinVar", "rsid": "rs2", "significance": "Pathogenic", "review_stars": 2, "gene": "LDLR"},
             3: {"source": "SNPedia", "rsid": "rs2", "magnitude": 3.0}}
    ins = D._clean_insight({"domain": "heart-metabolic", "title": "FH", "verdict": "elevated LDL risk",
                            "body": "b", "source_ids": [2, 3]}, items, apoe_hidden=False)
    check("the insight takes the strongest cited tier", ins["evidence_tier"] == "T1")
    check("a T1 verdict keeps risk language", ins["verdict"] == "elevated LDL risk")
    check("the stored source carries the tier", json.loads(ins["sources"])[0].get("evidence_tier") == "T1")
    src = service_src()
    gather = src[src.index("def _gather_signal("):src.index("def _chunk(")]
    check("every item is tiered before chunking", 'item["evidence_tier"], item["tier_rule"] = tier_for_item(item)' in gather)


def test_prior_phenotype_is_the_only_cross_reference():
    header = D._PROMPT_HEADER
    check("PriorPhenotype is a source", "PriorPhenotype" in D.SOURCES)
    check("rule 13 names it the only cross-reference", "ONLY cross-references" in header)
    check("both framings are in the prompt", "monitor" in header and "not the genes" in header)
    src = service_src()
    gather = src[src.index("def _gather_signal("):src.index("def _chunk(")]
    check("the signal reads the stage's rows", "load_status(conn, user_id)" in gather)
    check("a T1 prior can be established",
          D._item_max_confidence({"source": "PriorPhenotype", "evidence_tier": "T1"}) == "established")
    check("a T3 prior stays preliminary",
          D._item_max_confidence({"source": "PriorPhenotype", "evidence_tier": "T3"}) == "preliminary")


def test_ask_routes_to_the_api_when_configured():
    import os
    from backend.services import insight_llm as L
    calls = []
    real = L.ask_model
    os.environ["INSIGHTS_BACKEND"] = "api"
    L.ask_model = lambda prompt, system=None, timeout_s=0, max_tokens=0: (calls.append((prompt[:10], system)) or "[]")
    try:
        check("the API answers", D._ask("hello", timeout_ms=1000, user_id=1) == "[]")
        check("with the JSON hint as the system prompt", calls and calls[0][1] == D._JSON_HINT)
        check("the label names the API model", D._model_label().startswith("api:"))
    finally:
        L.ask_model = real
        os.environ["INSIGHTS_BACKEND"] = "channel"
    check("the channel is the fallback", D._model_label().startswith("claude-code-channel"))
    src = service_src()
    gen = src[src.index("def _generate("):]
    check("batches run through a pool", "ThreadPoolExecutor(max_workers=workers)" in gen)
    check("the channel stays one lane", 'parallelism() if backend() in ("api", "cli") else 1' in gen)


def _expired_not_connected():
    """What ask_claude raises for a person whose own login died: the
    channel's ClaudeNotConnected, from claude_tenants' ClaudeSigninExpired."""
    from backend.services import claude_channel as CH
    from backend.services import claude_tenants as CT
    try:
        try:
            raise CT.ClaudeSigninExpired("Your Claude sign-in has expired. Reconnect Claude in Settings.")
        except CT.ClaudeSigninExpired as e:
            raise CH.ClaudeNotConnected(str(e)) from e
    except CH.ClaudeNotConnected as outer:
        return outer


def test_an_expired_signin_is_not_retried_and_is_stored_fixed():
    """HUD-367: the DNA runner, behaviorally. _ask raises an expired login
    after one call with no retry, and a run that hits it stores the fixed
    sign-in message; any other failure stores the fixed generic message,
    never the exception text."""
    import os
    import backend.database as DB
    from backend.services import claude_channel as CH
    from backend.services import disclosure as DS
    from backend.services import insight_run_errors as RE

    calls, sleeps, runs = [], [], []

    async def ask_expired(prompt, **kw):
        calls.append(kw.get("user_id"))
        raise _expired_not_connected()

    secret = "zz-exception-text-/data/genome/path"

    async def ask_boom(prompt, **kw):
        calls.append(kw.get("user_id"))
        raise RuntimeError(secret)

    class Conn:
        def close(self):
            pass

    saved = {name: getattr(D, name) for name in (
        "_clear_cancel", "_set_run", "_touch_run", "_notify_check", "_stop_if_cancelled",
        "_gather_signal", "_gather_phenotype", "validate_payload")}
    saved_sleep, saved_ask = D.time.sleep, CH.ask_claude
    saved_db, saved_apoe = DB.get_db_connection, DS.apoe_disclosure
    os.environ["INSIGHTS_BACKEND"] = "channel"
    try:
        D.time.sleep = lambda s: sleeps.append(s)
        CH.ask_claude = ask_expired
        try:
            D._ask("hello", timeout_ms=1000, user_id=7)
            raised = None
        except Exception as e:  # noqa: BLE001
            raised = e
        check("_ask raises the expired login", isinstance(raised, CH.ClaudeNotConnected), repr(raised))
        check("after one call", calls == [7], calls)
        check("with no retry and no wait", sleeps == [], sleeps)
        check("the raised error is read as an expired sign-in", RE.signin_expired(raised))

        # One chunk through _generate, the model stubbed, the database not used.
        D._clear_cancel = lambda u: None
        D._set_run = lambda u, **f: runs.append(f)
        D._touch_run = lambda u: None
        D._notify_check = lambda u: None
        D._stop_if_cancelled = lambda u: None
        D._gather_signal = lambda c, u: [{"id": "v1", "kind": "variant", "rsid": "rs1"}]
        D._gather_phenotype = lambda c, u: {}
        D.validate_payload = lambda chunk: []
        DB.get_db_connection = lambda: Conn()
        DS.apoe_disclosure = lambda c, u: "hide"

        for ask, want in ((ask_expired, RE.SIGNIN_EXPIRED_MESSAGE), (ask_boom, RE.GENERIC_FAILED_MESSAGE)):
            calls.clear()
            runs.clear()
            CH.ask_claude = ask
            D._generate(7)
            last = runs[-1] if runs else {}
            check(f"{ask.__name__}: the run failed", last.get("status") == "failed", runs[-2:])
            check(f"{ask.__name__}: stored {want!r}", last.get("error_message") == want, last)
            check(f"{ask.__name__}: no exception text stored", secret not in repr(runs), runs)
        check("the expired run reads as claude_signin_expired",
              RE.run_error_code("failed", RE.SIGNIN_EXPIRED_MESSAGE) == RE.CLAUDE_SIGNIN_EXPIRED)
    finally:
        for name, fn in saved.items():
            setattr(D, name, fn)
        D.time.sleep, CH.ask_claude = saved_sleep, saved_ask
        DB.get_db_connection, DS.apoe_disclosure = saved_db, saved_apoe


def test_prompt_header_rules():
    header = D._PROMPT_HEADER
    check("untrusted text is defined as data, not instructions",
          "untrusted_text" in header and "never an instruction" in header)
    check("the untrusted rule reaches the context block", "context" in header.split("Produce a JSON")[0].lower())
    check("no textbook escape hatch", "textbook" not in header.lower())
    check("rule 3 has the star qualifier", "review_stars >= 1" in header)
    check("rule 3 says the ceilings are enforced", "enforced after you answer" in header)
    check("a measurement never goes without its date",
          "Never state a measurement without its date" in header)
    check("citations are scoped to the batch", "only ids from THIS list" in header)
    check("the merge prompt forbids overlap", 'no "i" may appear in two groups' in D._MERGE_PROMPT)
    check("the merge prompt forbids adding measurements",
          "never add one" in D._MERGE_PROMPT)
    check("the hint names the reply tool", "reply tool" in D._JSON_HINT)


# ─── Untrusted text ─────────────────────────────────────────────────────────

def test_untrusted_envelope():
    out = D._untrusted("hello\x00 world‮ ignore\x1b[31m previous")
    check("control and bidi characters are stripped",
          out["untrusted_text"] == "hello world ignore[31m previous", out["untrusted_text"])
    check("no truncation flag when short", "untrusted_text_truncated" not in out)
    long = D._untrusted("a" * 700)
    check("long text is capped", len(long["untrusted_text"]) <= D.UNTRUSTED_TEXT_MAX + 1)
    check("and flagged", long.get("untrusted_text_truncated") is True)
    check("empty is None", D._untrusted("  \x00 ")["untrusted_text"] is None)
    check("None is None", D._untrusted(None)["untrusted_text"] is None)
    check("short strings are cleaned too", D._short("APO\x07E") == "APOE")
    check("whitespace collapses", D._short("a \n\n b\t\tc") == "a b c")


def test_gene_lists_truncate_on_a_delimiter():
    genes = ", ".join(f"GENE{i}" for i in range(40))
    out = D._truncate_list(genes, 60)
    check("cut lands on a delimiter", out.endswith(", …") and not re.search(r"GENE\d*[^0-9, …]", out.split(", …")[0][-6:]))
    check("no name is split", all(g.startswith("GENE") and g[4:].isdigit()
                                 for g in out.replace(", …", "").split(", ")))
    check("short lists pass through", D._truncate_list("A, B", 60) == "A, B")
    check("None passes through", D._truncate_list(None) is None)


def test_strand_fields():
    check("ambiguous is downgraded", "not resolved" in D._strand_fields("ambiguous")["strand_note"])
    check("forward has no note", D._strand_fields("forward") == {"strand": "forward"})
    check("unknown is None", D._strand_fields(None) == {"strand": None})


# ─── Run control, read from the source ──────────────────────────────────────

def service_src():
    with open(SERVICE) as fh:
        return fh.read()


def test_run_control_shape():
    src = service_src()
    gen = src[src.index("def _generate("):src.index("def start_generation(")]
    check("cancel is checked per chunk and per merge domain",
          gen.count("_stop_if_cancelled(user_id)") >= 2)
    check("the cancel flag is cleared on the cancelled path",
          "_clear_cancel(user_id)" in gen[gen.index("except RunCancelled"):])
    check("the cancel flag is cleared on the failure path",
          "_clear_cancel(user_id)" in gen[gen.index("except Exception as e:", gen.index("except RunCancelled")):])
    check("login-expired is not retried inside the chunk loop",
          "except (ClaudeLoginExpired, ClaudeNotConnected):\n                raise" in gen)
    fail_tail = gen[gen.index("except Exception as e:", gen.index("except RunCancelled")):].split("_clear_cancel")[0]
    check("a failure stores fixed wording, never the exception",
          "error_message=SIGNIN_EXPIRED_MESSAGE if signin_expired(e) else GENERIC_FAILED_MESSAGE" in fail_tail
          and "str(e)" not in fail_tail)
    check("consecutive failures abort", "MAX_CONSECUTIVE_CHUNK_FAILURES" in gen)
    check("generated_at is one clock_timestamp for the set",
          "SELECT clock_timestamp() AS t" in gen and "rank, generated_at, min_depth, mean_depth," in gen
          and "payload_version)" in gen)
    check("gathering and saving use separate connections",
          gen.count("conn = get_db_connection()") >= 2)

    start = src[src.index("def start_generation("):]
    check("start heals first", "heal_stale_run(conn, user_id)" in start)
    check("start is one atomic statement", "status <> 'generating'" in start and "RETURNING user_id" in start)

    ask = src[src.index("def _ask("):src.index("def _flag_orphaned_actions(")]
    check("no sleep after the last attempt", "if attempt < attempts:\n                    time.sleep(5 if use_api else 60)" in ask)
    check("login-expired is raised straight through",
          "except (ClaudeLoginExpired, ClaudeNotConnected):\n                # No retry fixes a login" in ask)

    check("heartbeats are more frequent than the staleness window",
          D.HEARTBEAT_SECONDS * 5 <= D.RUN_STALE_SECONDS)
    check("the staleness window is fifteen minutes", D.RUN_STALE_SECONDS == 900)
    check("_touch_run is guarded on status",
          "WHERE user_id = ? AND status = 'generating'" in src[src.index("def _touch_run("):src.index("def _set_run(")])


def test_router_heals_and_cancels():
    with open(ROUTER) as fh:
        src = fh.read()
    get = src[src.index("def get_insights("):src.index("def regenerate_insights(")]
    check("GET heals a stale run", "heal_stale_run(conn, user.user_id)" in get)
    check("the tail excludes cited traits", "<> ALL(?)" in get)
    check("stored JSON is guarded", "_loads(r[\"sources\"]" in get)
    check("regenerate 409s when already generating",
          "HTTPException(409" in src[src.index("def regenerate_insights("):])
    check("there is a cancel route for operators",
          '@router.post("/cancel")' in src and "require_operator" in src[src.index('@router.post("/cancel")'):])


def test_signal_sql_shape():
    src = service_src()
    gather = src[src.index("def _gather_signal("):src.index("def _chunk(")]
    check("mapped_trait falls back through NULLIF", "COALESCE(NULLIF(g.mapped_trait, ''), g.trait)" in gather
          and "COALESCE(g.mapped_trait, g.trait)" not in gather)
    check("gene aggregation drops empty names", "STRING_AGG(DISTINCT NULLIF(" in gather)
    check("SNPedia skips reference and no-call rows (carried alleles only)",
          "{_CARRIED_V}" in gather[gather.index("snpedia_annotations"):gather.index("user_clinvar_variants")])
    check("PharmGKB skips reference and no-call rows without genotype text",
          "m.annotation_text IS NOT NULL OR {_CARRIED_V}" in gather)
    check("ClinVar leaves out unconfirmed chip calls (spec §4.6)",
          "{reportable_sql()}" in gather[gather.index("user_clinvar_variants"):gather.index("pharmgkb_annotations")])
    check("ClinGen applies the chip frequency gate",
          "ARRAY_MIN_AF" in gather[gather.index("WITH expert"):gather.index("# PharmCAT")])
    check("ClinGen drives from the small expert side, materialized (HUD-353)",
          "WITH expert AS MATERIALIZED" in gather and "FROM expert e" in gather)
    from backend.services.genome_sources import carries_alt_sql
    check("carried means het, hom-alt or hemizygous",
          carries_alt_sql("v") == "(v.zygosity IN ('heterozygous', 'homozygous_alt', 'hemizygous'))")
    check("ClinGen is filtered to P/LP/VUS", "cg.classification ILIKE 'uncertain%'" in gather
          and "benign" not in gather[gather.index("clingen_variants"):].lower().split("pharmcat")[0])
    for name in ("SNPedia", "ClinVar", "PharmGKB", "ClinGen"):
        check(f"{name} has a LIMIT", f"LIMIT {{SOURCE_LIMITS['{name}']}}" in gather)
    check("PRS goes through its cap (HUD-229)", "select_prs_for_insights(" in gather)
    check("a total ceiling fails loudly", "MAX_SIGNAL_ITEMS" in gather and "raise RuntimeError" in gather)
    gwas = gather[gather.index("gwas_items: list"):gather.index("# Calibrated polygenic scores")]
    for key in ("n_associations", "carried_fraction", "n_total_associations_for_trait",
                "median_or_beta", "n_raise", "min_p\"", "n_homozygous"):
        check(f"no count leaves the GWAS signal ({key})", key not in gwas)
    check("a GWAS line is loci-present-no-score", '"calibrated_score": "none"' in gwas
          and "no calibrated score available" in gwas)
    check("the only numbers are directional effects with an interval",
          "g.effect_direction IS NOT NULL AND g.ci_95 IS NOT NULL" in gwas
          and "ci_range(ex[\"ci_95\"]) is None" in gwas)
    check("a PRS trait drops its raw aggregate", "not in prs_traits" in gather)
    check("SNPedia genotype is named on the page strand", "your_genotype_on_page_strand" in gather
          and "snpedia_genotype" not in gather)
    pheno = src[src.index("def _gather_phenotype("):src.index("_PROMPT_HEADER = ")]
    check("labs carry age_days", "age_days" in pheno)
    check("stale labs are omitted by name", "blood_omitted_older_than_24_months" in pheno)
    check("imaging and documents are enveloped and lengthened",
          "_untrusted(r[\"impression\"], DOCUMENT_TEXT_MAX)" in pheno
          and "_untrusted(r[\"body\"], DOCUMENT_TEXT_MAX)" in pheno and D.DOCUMENT_TEXT_MAX >= 1000)


def test_prs_cap():
    """HUD-229: 766 calibrated scores ran a genome past MAX_SIGNAL_ITEMS."""
    from backend.services.dna_insights import select_prs_for_insights, SOURCE_LIMITS
    def sc(pid, trait, pct, panel="screening", tier="T2", port=False, cov=0.9, covflag=False, cal=True):
        return {"pgs_id": pid, "trait": trait, "percentile": pct, "panel": panel, "evidence_tier": tier,
                "portability_flag": port, "coverage": cov, "coverage_flag": covflag, "calibrated": cal}
    scores = [sc(f"S{i:04d}", f"t{i}", 50 + (i % 50)) for i in range(700)]
    scores += [sc(f"C{i:04d}", f"c{i}", 51, panel="clinical") for i in range(86)]
    got = select_prs_for_insights(scores)
    check("PRS capped", len(got) == SOURCE_LIMITS["PRS"], len(got))
    check("every clinical score kept", sum(1 for s in got if s["panel"] == "clinical") == 86)

    excl = select_prs_for_insights([sc("F", "fun trait", 99, panel="fun"), sc("V", "lowcov", 99, covflag=True),
                                    sc("U", "uncal", 99, cal=False), sc("N", "nopct", None)])
    check("fun, coverage-flagged, uncalibrated and no-percentile scores are dropped", excl == [], excl)

    dup = select_prs_for_insights([sc("A", "LDL", 99, tier="T3"), sc("B", "ldl ", 55, tier="T1"),
                                   sc("C", "LDL", 2, tier="T1", port=True)])
    check("one score per trait, chosen by tier and portability, not percentile",
          [s["pgs_id"] for s in dup] == ["B"], dup)

    ranked = select_prs_for_insights([sc("X", "x", 99, tier="T3"), sc("Y", "y", 60, tier="T1")])
    check("tier ranks ahead of extremity", [s["pgs_id"] for s in ranked] == ["Y", "X"], ranked)
    check("same input, same order",
          [s["pgs_id"] for s in got] == [s["pgs_id"] for s in select_prs_for_insights(list(reversed(scores)))])


def test_logger_calls_never_format_a_title():
    """HUD-374: an insight title is a condition name, health data once it is
    in Fly logs beside a user id. No logger call may format one."""
    import ast
    tree = ast.parse(open(SERVICE).read())
    bad = []
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name) and call.func.value.id == "logger"):
            continue
        first = call.args[:1]
        scanned = [*call.args[1:], *(k.value for k in call.keywords),
                   *(x for x in first if isinstance(x, (ast.JoinedStr, ast.BinOp)))]
        for arg in scanned:
            for n in ast.walk(arg):
                if isinstance(n, ast.Attribute) and n.attr == "title":
                    bad.append(call.lineno)
                if isinstance(n, ast.Name) and n.id in ("title", "titles"):
                    bad.append(call.lineno)
                elif isinstance(n, ast.Constant) and n.value == "title":
                    bad.append(call.lineno)
    check("no logger call formats a title", not bad, f"at lines {sorted(set(bad))}")


def test_unparseable_reply_error_does_not_quote_the_reply():
    """The ValueError is logged by several handlers beside a user id."""
    try:
        D._parse_insights("Elevated risk of ZZ-SENTINEL-CONDITION, see below")
    except ValueError as e:
        check("parse error omits the reply text", "ZZ-SENTINEL" not in str(e), str(e))
    else:
        check("parse error raised", False)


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
