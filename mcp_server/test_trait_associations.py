#!/usr/bin/env python3
"""get_trait_associations: totals, truncation, site grouping, any-case
trait match (HUD-324).

The tool sorted by copies, descending, and cut at 50 with no total, so a
trait with more than 50 two-copy matches read as "every variant at 2
copies"; it said nothing of the rows it cut, and the trait filter was a
case-sensitive LIKE on Postgres ("knee osteoarthritis" found 56 of 163).
Here: 60 two-copy and 40 one-copy matches, one site with three studies,
traits written in two capitalizations.

    .venv/bin/python mcp_server/test_trait_associations.py
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import test_mcp_tenancy as T  # noqa: E402

TWO, ONE = 60, 40


def _seed():
    conn = T._seed_dna()
    # SQLite's LIKE ignores ASCII case and Postgres's doesn't: make this one
    # behave like production, or a plain LIKE would pass here.
    conn.execute("PRAGMA case_sensitive_like = ON")
    vid, gid, mid = 1000, 1000, 1000
    rows_v, rows_g, rows_m = [], [], []
    for i in range(TWO + ONE):
        copies = 2 if i < TWO else 1
        vid += 1
        rows_v.append((vid, T.ALICE_ID, T.ALICE, f"rs9{i:04d}", "chr2", 1_000 + i, "A", "G",
                       "1/1" if copies == 2 else "0/1", "homozygous_alt" if copies == 2 else "heterozygous"))
        # Half the studies write the trait capitalized, half not; the
        # strongest p-values are on one-copy rows.
        trait = "Knee Osteoarthritis" if i % 2 else "knee osteoarthritis"
        p = 10.0 ** -(5 + (i - TWO)) if copies == 1 else 10.0 ** -(1 + i % 4)
        studies = 3 if i == 0 else 1
        for _ in range(studies):
            gid += 1
            mid += 1
            rows_g.append((gid, f"rs9{i:04d}", trait, trait, "GENE", p, f"rs9{i:04d}-G"))
            rows_m.append((mid, T.ALICE_ID, "gwas", vid, gid, f"rs9{i:04d}", "forward", copies, "G",
                           "(G;G)" if copies == 2 else "(A;G)"))
    conn.executemany("INSERT INTO variants (id, user_id, user_email, rsid, chrom, pos, ref, alt, genotype, "
                     "zygosity) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows_v)
    conn.executemany("INSERT INTO gwas_associations (id, rsid, trait, mapped_trait, mapped_gene, p_value, "
                     "risk_allele) VALUES (?, ?, ?, ?, ?, ?, ?)", rows_g)
    conn.executemany("INSERT INTO user_allele_matches (id, user_id, source, variant_id, source_id, rsid, strand, "
                     "copies, source_allele, user_genotype) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows_m)
    conn.commit()
    T._clear_caller()
    return conn


def _get(args, caller=T.ALICE):
    mapped = {"mode": "traits", "limit": 50}
    for k, v in args.items():
        mapped["query" if k == "trait" else k] = v
    return T._payload(T._call("lookup_variants", mapped, caller))


def test_totals_and_truncation():
    _seed()
    out = _get({"trait": "knee osteoarthritis"})
    summary, rows = out[0], out[1:]
    assert summary["type"] == "summary", summary
    assert summary["total"] == TWO + ONE + 2, summary          # site 0 has three studies
    assert summary["by_copies"] == {"0": 0, "1": ONE, "2": TWO + 2, "ambiguous": 0, "withheld": 0}, summary
    assert summary["sites"] == TWO + ONE, summary
    assert summary["returned"] == 50 == len(rows) and summary["truncated"] is True, summary
    assert summary["sites_returned"] == len({r["rsid"] for r in rows}), summary
    full = _get({"trait": "knee osteoarthritis", "limit": 500})
    assert full[0]["returned"] == TWO + ONE + 2 and full[0]["truncated"] is False, full[0]


def test_trait_match_ignores_case():
    _seed()
    for q in ("knee osteoarthritis", "Knee Osteoarthritis", "KNEE OSTEOARTHRITIS", "osteo"):
        out = _get({"trait": q, "limit": 500})
        assert out[0]["total"] == TWO + ONE + 2, (q, out[0])
        traits = {r["trait"] for r in out[1:]}
        assert traits == {"Knee Osteoarthritis", "knee osteoarthritis"}, (q, traits)


def test_search_variants_trait_match_ignores_case():
    _seed()
    lower = T._payload(T._call("lookup_variants", {"mode": "search", "query": "knee osteoarthritis", "limit": 500}, T.ALICE))
    upper = T._payload(T._call("lookup_variants", {"mode": "search", "query": "KNEE OSTEOARTHRITIS", "limit": 500}, T.ALICE))
    g_lower = {r["rsid"] for r in lower if r.get("type") == "gwas"}
    g_upper = {r["rsid"] for r in upper if r.get("type") == "gwas"}
    assert g_lower and g_lower == g_upper, (len(g_lower), len(g_upper))


def test_order_is_by_p_value_not_copies():
    _seed()
    rows = _get({"trait": "osteoarthritis", "limit": 500})[1:]
    assert rows[0]["effect_allele_dosage"] == 1, "the strongest study is a one-copy row; copies don't sort"
    firsts, seen = [], set()
    for r in rows:
        if r["rsid"] not in seen:
            seen.add(r["rsid"])
            firsts.append(float(r["p_value"]))
    assert firsts == sorted(firsts), "sites in order of their best p-value"


def test_a_sites_studies_are_together():
    _seed()
    rows = _get({"trait": "osteoarthritis", "limit": 500})[1:]
    idx = [i for i, r in enumerate(rows) if r["rsid"] == "rs90000"]
    assert len(idx) == 3 and idx == list(range(idx[0], idx[0] + 3)), idx
    assert all(rows[i]["studies_at_site"] == 3 for i in idx)
    assert all(r["studies_at_site"] == 1 for r in rows if r["rsid"] != "rs90000")


def test_sort_by_site():
    _seed()
    rows = _get({"trait": "osteoarthritis", "limit": 500, "sort": "site"})[1:]
    order = [r["rsid"] for r in rows]
    assert order[:3] == ["rs90000"] * 3 and order[3:6] == ["rs90001", "rs90002", "rs90003"], order[:6]
    bad_resp = T._call("lookup_variants", {"mode": "traits", "sort": "copies"}, T.ALICE)
    assert bad_resp["result"].get("isError") is True and "Error:" in bad_resp["result"]["content"][0]["text"], bad_resp


def test_nothing_matched_is_an_empty_list():
    _seed()
    assert _get({"trait": "no such trait"}) == []


def test_another_persons_totals_count_none_of_these():
    _seed()
    assert _get({"trait": "osteoarthritis", "carried_only": False}, T.BOB) == []


def test_readings_keep_their_fields():
    """Add fields, never drop them: a reading has every field it had."""
    _seed()
    r = _get({"trait": "osteoarthritis"})[1]
    for k in ("rsid", "trait", "mapped_trait", "mapped_gene", "p_value", "genotype", "effect_allele",
              "other_allele", "effect_allele_dosage", "dosage_basis", "strand", "effect_type",
              "effect_direction", "odds_ratio", "beta", "beta_unit", "effect", "citation", "pubmed_id",
              "evidence_tier", "tier_rule", "call"):
        assert k in r, k


# ------------------------------------------------------------------ APOE --

def _apoe_row(conn, trait="knee osteoarthritis", copies=2):
    """rs429358 with a stored match: the site whose genotype is gated."""
    conn.execute("INSERT INTO variants (id, user_id, user_email, rsid, chrom, pos, ref, alt, genotype, zygosity) "
                 "VALUES (5001, ?, ?, 'rs429358', 'chr19', 44908684, 'T', 'C', '0/0', 'homozygous_ref')",
                 (T.ALICE_ID, T.ALICE))
    conn.execute("INSERT INTO gwas_associations (id, rsid, trait, mapped_trait, mapped_gene, p_value, risk_allele) "
                 "VALUES (5001, 'rs429358', ?, ?, 'APOE', 1e-30, 'rs429358-T')", (trait, trait))
    conn.execute("INSERT INTO user_allele_matches (id, user_id, source, variant_id, source_id, rsid, strand, copies, "
                 "source_allele, user_genotype) VALUES (5001, ?, 'gwas', 5001, 5001, 'rs429358', 'forward', ?, "
                 "'T', '(T;T)')", (T.ALICE_ID, copies))
    conn.commit()
    T._clear_caller()


class _Patched:
    def __init__(self, *pairs):
        self.pairs = pairs

    def __enter__(self):
        self.saved = [(mod, name, getattr(mod, name)) for mod, name, _ in self.pairs]
        for mod, name, value in self.pairs:
            setattr(mod, name, value)

    def __exit__(self, *exc):
        for mod, name, value in self.saved:
            setattr(mod, name, value)


def test_withheld_apoe_reading_gives_no_dosage():
    """Security review: a withheld APOE site's reading kept its dosage and
    other allele, which say the genotype."""
    import backend.services.disclosure as disc
    import backend.services.site_calls as sc
    conn = _seed()
    _apoe_row(conn, trait="Longevity")
    with _Patched((sc, "apoe_withheld_for", lambda *a, **k: True), (disc, "apoe_hidden", lambda *a, **k: False)):
        out = _get({"trait": "longevity"})
    summary, rows = out[0], out[1:]
    r = next(x for x in rows if x["rsid"] == "rs429358")
    assert r["effect_allele_dosage"] is None and r["dosage_basis"] == "withheld", r
    assert r["other_allele"] is None and r["genotype"] in (None, "./."), r
    assert r["call"] == "withheld", r
    assert summary["by_copies"] == {"0": 0, "1": 0, "2": 0, "ambiguous": 0, "withheld": 1}, summary
    assert summary["total"] == 1


def test_withheld_apoe_is_counted_only_as_withheld():
    import backend.services.disclosure as disc
    import backend.services.site_calls as sc
    conn = _seed()
    _apoe_row(conn)
    with _Patched((sc, "apoe_withheld_for", lambda *a, **k: True), (disc, "apoe_hidden", lambda *a, **k: False)):
        summary = _get({"trait": "osteoarthritis"})[0]
    assert summary["by_copies"] == {"0": 0, "1": ONE, "2": TWO + 2, "ambiguous": 0, "withheld": 1}, summary
    assert summary["total"] == TWO + ONE + 3


def test_hidden_apoe_is_not_in_the_totals():
    import backend.services.disclosure as disc
    conn = _seed()
    _apoe_row(conn)
    with _Patched((disc, "apoe_hidden", lambda *a, **k: True)):
        out = _get({"trait": "osteoarthritis", "limit": 500})
    summary, rows = out[0], out[1:]
    assert summary["type"] == "summary" and summary["total"] == TWO + ONE + 2, summary
    assert summary["by_copies"]["2"] == TWO + 2 and summary["by_copies"]["withheld"] == 0, summary
    assert summary["sites"] == TWO + ONE
    assert not any(r.get("rsid") == "rs429358" for r in rows)


def test_hidden_marker_comes_before_the_summary():
    import backend.services.disclosure as disc
    conn = _seed()
    _apoe_row(conn)
    with _Patched((disc, "apoe_hidden", lambda *a, **k: True), (disc, "names_apoe", lambda q: True)):
        out = _get({"trait": "osteoarthritis"})
    assert out[0]["type"] == disc.HIDDEN and out[1]["type"] == "summary", out[:2]
    assert out[1]["total"] == TWO + ONE + 2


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
