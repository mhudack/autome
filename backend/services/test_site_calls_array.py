#!/usr/bin/env python3
"""Site calls and APOE when the primary genome is a genotyping array
(spec §1, §4.4, §4.6, §10).

  * no row is `not_assayed` — never reference, and no negative is allowed;
  * a `./.` row is `no_call` ("on the chip, no genotype reported");
  * a `0/0` row is `hom_ref`, "genotype on record";
  * the depth rule and the neighborhood fallback are never consulted;
  * APOE needs both sites; an AncestryDNA ε4-negative is not reported.

    .venv/bin/python backend/services/test_site_calls_array.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from backend.services import apoe as A  # noqa: E402
from backend.services import site_calls as S  # noqa: E402

V5 = {"kind": "array", "vendor": "23andme", "chip": "v5", "is_primary": True}
ANC = {"kind": "array", "vendor": "ancestry", "chip": "ancestry_v2", "is_primary": True}


class Conn:
    """Answers the variants lookup; fails loudly if depth is ever asked for."""

    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params=None):
        if "user_locus_depth" in sql or "PERCENTILE_CONT" in sql:
            raise AssertionError("depth must not be consulted for an array genome")
        out = [r for r in self.rows]

        class R:
            def fetchall(self_inner):
                return out

            def fetchone(self_inner):
                return out[0] if out else None
        return R()


def row(chrom, pos, gt, zyg, ref="T", alt="C"):
    return {"chrom": chrom, "pos": pos, "rsid": None, "ref": ref, "alt": alt, "genotype": gt,
            "zygosity": zyg, "depth": None, "strand_ambiguous": False}


def test_absent_is_not_assayed_never_reference():
    c = S.classify_array(None, V5)
    assert c["status"] == "not_assayed" and not S.negative_allowed(c)
    assert c["basis"] == "Not assayed: this position is not on the 23andMe v5 chip."
    assert S.phrase_absence(c) == "not tested by your chip"
    assert "not carried" not in S.phrase_absence(c)


def test_rows_on_the_chip():
    nc = S.classify_array(row("chr1", 1, "./.", "missing"), V5)
    assert nc["status"] == "no_call" and nc["basis"] == "No call: on the chip, no genotype reported."
    assert not S.negative_allowed(nc)
    ref = S.classify_array(row("chr1", 1, "0/0", "homozygous_ref", alt="."), V5)
    assert ref["status"] == "hom_ref" and S.negative_allowed(ref) and "genotype on record" in ref["basis"]
    hemi = S.classify_array(row("chrX", 1, "1", "hemizygous"), V5)
    assert hemi["status"] == "variant"


def test_site_calls_skips_depth_for_arrays():
    conn = Conn([row("chr19", 44908684, "0/1", "heterozygous")])
    calls = S.site_calls(conn, 7, [("chr19", 44908684), ("chr19", 44908822)], source=V5)
    assert calls[("chr19", 44908684)]["status"] == "variant"
    assert calls[("chr19", 44908822)]["status"] == "not_assayed"


def _apoe(rows, source):
    real = A.site_calls

    def fake_site_calls(conn, user_id, loci, source=None):
        return real(Conn(rows), user_id, loci, source=source)
    import backend.services.genome_sources as GS
    real_ps = GS.primary_source
    GS.primary_source = lambda conn, uid: source
    A.site_calls = fake_site_calls
    try:
        return A.call_apoe(None, 7)
    finally:
        A.site_calls = real
        GS.primary_source = real_ps


def test_apoe_on_a_chip():
    e33 = [row("chr19", 44908684, "0/0", "homozygous_ref", ref="T", alt="."),
           row("chr19", 44908822, "0/0", "homozygous_ref", ref="C", alt=".")]
    r = _apoe(e33, V5)
    assert r["diplotype"] == "ε3/ε3" and A.apoe_state(r) == "called"
    r = _apoe(e33[:1], V5)
    assert r["status"] == "not_determined" and A.apoe_state(r) == "not_assayed"
    assert "rs7412 not assayed" in r["note"]


def test_ancestry_negative_is_not_reported_but_e4_is():
    e33 = [row("chr19", 44908684, "0/0", "homozygous_ref", ref="T", alt="."),
           row("chr19", 44908822, "0/0", "homozygous_ref", ref="C", alt=".")]
    r = _apoe(e33, ANC)
    assert r["diplotype"] is None and r["status"] == "not_determined" and r["note"] == A.ANCESTRY_NEGATIVE_NOTE
    e34 = [row("chr19", 44908684, "0/1", "heterozygous", ref="T", alt="C"), e33[1]]
    r = _apoe(e34, ANC)
    assert r["diplotype"] == "ε3/ε4" and r["status"] == "called"


def test_ancestry_negative_withholds_site_genotypes_everywhere():
    e33 = [row("chr19", 44908684, "0/0", "homozygous_ref", ref="T", alt="."),
           row("chr19", 44908822, "0/0", "homozygous_ref", ref="C", alt=".")]
    r = _apoe(e33, ANC)
    assert r["genotypes_withheld"] is True and A.apoe_state(r) == "not_determined"
    for site in r["sites"].values():
        assert site["genotype"] is None and site["vcf_genotype"] is None and site["depth"] is None
        assert site["status"] == "not_determined"
    text = A.summary_text(r)
    assert "T/T" not in text and "C/C" not in text and "rs429358 (" not in text, text
    # A stored row (null genotypes, the note) reads back withheld, and an
    # API/MCP response built from an older row with genotypes is nulled.
    stored = {"diplotype": None, "status": "not_determined", "note": A.ANCESTRY_NEGATIVE_NOTE + ".",
              "sites": {"rs429358": {"genotype": "T/T", "depth": None, "basis": "x", "status": "hom_ref"}}}
    out = A.withhold_if_needed(dict(stored), r)
    assert out["genotypes_withheld"] and out["sites"]["rs429358"]["genotype"] is None
    assert set(out["sites"]["rs429358"]) >= {"genotype", "depth", "basis", "status"}
    e34 = [row("chr19", 44908684, "0/1", "heterozygous", ref="T", alt="C"), e33[1]]
    r = _apoe(e34, ANC)
    assert r["genotypes_withheld"] is False and r["sites"]["rs429358"]["genotype"] == "T/C"


def test_array_summary_has_no_depth_unknown_and_notes_end_alike():
    e33 = [row("chr19", 44908684, "0/0", "homozygous_ref", ref="T", alt="."),
           row("chr19", 44908822, "0/0", "homozygous_ref", ref="C", alt=".")]
    called = _apoe(e33, V5)
    assert "depth unknown" not in A.summary_text(called)
    missing = _apoe(e33[:1], V5)
    assert "depth unknown" not in A.summary_text(missing)
    assert called["note"] == "rs429358 and rs7412 assayed (array genotypes)"
    assert missing["note"] == "rs7412 not assayed; APOE not determined"
    assert not called["note"].endswith(".") and not missing["note"].endswith(".")


def test_each_no_call_reason_reads_its_own_basis_and_allows_no_negative():
    """HUD-71 §3.2: a `./.` row says why, and no reason — the new
    position-only one included — yields hom_ref, a negative, a PRS dose or a
    PharmCAT genotype."""
    from backend.services.imports.genome_array.parse import NO_CALL_REASON_VALUES
    from backend.services.prs_scoring import _alt_count
    from pipeline import pgx_export as X
    want = {
        "no_call": "No call: on the chip, no genotype reported.",
        "nonref_het": "No call: the chip reported two alleles, neither the reference base.",
        "strand_mismatch": "No call: the chip's alleles fit this site only on the opposite strand.",
        "non_acgt": "No call: the call or the reference base isn't A, C, G or T.",
        "heterozygous_haploid": "No call: a heterozygous call on a single-copy chromosome.",
        "discordant_probes": "No call: two probes at this position disagree.",
        "liftover_other_chrom": "No call: the chip reports this probe on another chromosome; "
                                "GRCh38 places it here.",
    }
    assert set(want) | {"apoe_withheld"} == set(NO_CALL_REASON_VALUES)
    for reason in NO_CALL_REASON_VALUES:
        r = dict(row("chr9", 136045712, "./.", "missing", ref="C", alt="."), no_call_reason=reason)
        c = S.classify_array(r, V5)
        assert not S.negative_allowed(c) and c["status"] not in S.NEGATIVE_OK, (reason, c)
        if reason == "apoe_withheld":
            assert c["status"] == "withheld" and c["no_call_reason"] == "apoe_withheld"
        else:
            assert c["status"] == "no_call" and c["no_call_reason"] == reason and c["basis"] == want[reason], c
        assert _alt_count(r["genotype"]) == (None, "nocall"), "a PRS no-call, never a dose"
        pos = {("chr9", 136045712): {"gene": "X", "ref": "C", "alts": {"T"}, "rsids": set()}}
        out, state = X.array_rows_at_positions([dict(r, id=1)], pos, "female")
        assert out[0]["genotype"] == "./." and state[("chr9", 136045712)] in ("no_call", "not_assayed")
    # A row from before m181 (no reason) reads the generic line; a call and
    # an absent site carry the field as None.
    c = S.classify_array(row("chr1", 1, "./.", "missing"), V5)
    assert c["basis"] == want["no_call"] and c["no_call_reason"] is None
    assert S.classify_array(row("chr1", 1, "0/1", "heterozygous"), V5)["no_call_reason"] is None
    assert S.classify_array(None, V5)["no_call_reason"] is None


def test_the_other_chromosome_fixture_row_reads_as_a_no_call():
    """liftover_unmapped's i9000001 (GRCh37 1:223738053) is stored at
    chr9:136045712 as `./.`: its lookup is no_call with the reason, never a
    negative; the probes that drop (i9000007, rs8007326) leave no row."""
    import json
    fix = Path(__file__).resolve().parents[2] / "fixtures" / "imports" / "genome_array" / "liftover_unmapped"
    g = json.loads((fix / "expected.json").read_text())
    recs = {tuple(r["key"]): r["values"] for r in g["records"] if r["table"] == "variants"}
    v = recs[("chr9", 136045712)]
    assert v["genotype"] == "./." and v["no_call_reason"] == "liftover_other_chrom" and v["ref"] == "C"
    c = S.classify_array(v, V5)
    assert c["status"] == "no_call" and c["no_call_reason"] == "liftover_other_chrom"
    assert not S.negative_allowed(c)
    assert all(x["no_call_reason"] is None for x in recs.values() if x["genotype"] not in ("./.", "."))
    src = next(r for r in g["records"] if r["table"] == "genome_sources")["values"]
    # HUD-109: called and no_call leave out the sites hidden with APOE,
    # which are counted, as sites, under hidden_sites.
    assert src["coverage"]["sites_assayed"] == (src["counts"]["called"] + src["counts"]["no_call"]
                                                + src["counts"]["hidden_sites"]), \
        "the position-only row is not an assayed site"
    assert src["counts"]["position_only"] == 1
    # Nor a concordance site, nor a haplogroup input.
    from backend.services.genome_store import allele_pair
    from pipeline.pgx_export import called_rows
    assert allele_pair(v["ref"], v["alt"], v["genotype"]) is None
    assert called_rows([v]) == []


def test_clinvar_coverage_skips_position_only_rows():
    from backend.services import genome_sources as GS
    seen = []

    class C:
        def execute(self, sql, params=()):
            seen.append(sql)

            class R:
                def fetchone(self_inner):
                    return {"n": 0}
            return R()
    GS.clinvar_coverage(C(), 1)
    assert any("no_call_reason" in q and "liftover_other_chrom" in q for q in seen), seen


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
