#!/usr/bin/env python3
"""PRS panel alleles as a known-allele source for chip strand calls (HUD-71 §1).

  * the vendored table was built from the current selection (its hash is
    pgs_selected's), every score read, and holds no APOE-region row and no
    row without a complementary pair;
  * the build's AWK and union, run on the fixtures' synthetic scoring
    files, give the generator's independently computed union (two scores
    union; hm_inferOtherAllele counts; hm_match_pos False is ignored);
  * the m180 loader keeps an APOE-region row out even when a table has one;
  * the provider never asks PRS about the APOE region, unions every source,
    and a failed PRS lookup contributes nothing;
  * on the strand_ambiguous_prs fixture, adding the PRS source moves exactly
    two calls from strand_flipped to palindromic, and no in-app score's
    called-site count can change (no artifact site is exactly a pair).

    .venv/bin/python backend/services/test_panel_alleles.py
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "fixtures" / "imports" / "genome_array"))

from backend.services import panel_alleles as P  # noqa: E402
from backend.services.disclosure import APOE_REGION, in_apoe_region  # noqa: E402
from backend.services.imports.genome_array.known_alleles import KnownAlleles, prs_eligible  # noqa: E402

FIX = ROOT / "fixtures" / "imports" / "genome_array"
SLICE = FIX / "_reference" / "panel_alleles.slice.tsv"
SCORES = FIX / "_reference" / "panel_scores"


def _gen():
    spec = importlib.util.spec_from_file_location("gen_array_fixtures", ROOT / "scripts" / "gen_array_fixtures.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    return gen


# ---------------------------------------------------------- vendored table --

def test_vendored_table_matches_the_selection():
    import apoe_pgs_scan as S
    sel = S.selection()
    h = P.read_header()
    assert h["selection_hash"] == S.selection_hash(sel), \
        "the selection changed: rerun scripts/build_panel_alleles.py (and reload m180's table)"
    assert h["n_scores"] == len(sel) == 844, h["n_scores"]
    assert h["scores_missing"] == [], f"scores never read: {h['scores_missing']}"
    assert h["region_excluded"].startswith(f"{APOE_REGION[0]}:{APOE_REGION[1]}-{APOE_REGION[2]}")


def test_vendored_rows_are_confirmable_and_outside_the_apoe_region():
    n = region = no_pair = 0
    chrom, lo, hi = APOE_REGION
    for c, p, alleles, k in P.iter_rows():
        n += 1
        if c == chrom and lo <= p <= hi:
            region += 1
        if not P.can_confirm(alleles):
            no_pair += 1
        assert k >= 1
    assert region == 0, f"{region} rows in the APOE region"
    assert no_pair == 0, f"{no_pair} rows without A+T or C+G"
    assert n == P.read_header()["n_sites"], "the header's site count is the table's"
    assert n <= P.MAX_ROWS, f"{n:,} rows: over the spec's 5M"


def test_no_in_app_score_gains_a_called_site_from_the_table():
    """The in-app artifacts are the only scores computed for an array, and
    none holds an A/T or C/G site. A PRS-confirmed call can still land on
    an artifact position the table knows from other scores (PGS001232's
    A>AGG indel at chr6:116792598 shares its position with an A/T SNV),
    and the scorer would align a confirmed T/T there (its complement is the
    panel's ref). So the build leaves such positions out, and wherever the
    table could confirm an artifact position the score's n_called is what
    it was with the old ./. row."""
    from backend.services.prs_scoring import _score_one
    from backend.services.imports.genome_array.parse import COMPLEMENT
    table = None
    arts = []
    for path in sorted((ROOT / "backend" / "data" / "prs_reference").glob("PGS*.json")):
        d = json.loads(path.read_text())
        for v in d.get("variants") or []:
            pair = {str(v.get("effect") or "").upper(), str(v.get("other") or "").upper()}
            assert pair not in ({"A", "T"}, {"C", "G"}), f"{d['pgs_id']} has a palindromic site {v}"
        arts.append(d)
    sites = {(v["chrom"], int(v["pos"])) for d in arts for v in d["variants"]}
    table = {(c, p): a for c, p, a, _k in P.iter_rows() if (c, p) in sites and len(a) == 2}
    checked = 0
    for d in arts:
        for v in d["variants"]:
            a = table.get((v["chrom"], int(v["pos"])))
            if not a or len(v["ref"]) != 1 or COMPLEMENT.get(v["ref"]) not in a:
                continue
            key = f"{v['chrom']}:{v['pos']}"
            before = _score_one({key: (v["ref"], ".", "./.")}, d, absent_as_homref=False)
            after = _score_one({key: (v["ref"], COMPLEMENT[v["ref"]], "1/1")}, d, absent_as_homref=False)
            assert before["n_called"] == after["n_called"], (d["pgs_id"], v, before, after)
            checked += 1
    whole = {(c, p): a for c, p, a, _k in P.iter_rows() if (c, p) == ("chr6", 116792598)}
    assert not whole.get(("chr6", 116792598)) or len(whole[("chr6", 116792598)]) > 2, \
        "PGS001232's A>AGG position is a pair plus an indel: the build leaves it out"


# ------------------------------------------------------------------ build --

def test_build_union_matches_the_generator_and_the_slice():
    import build_panel_alleles as B
    gen = _gen()
    awk = shutil.which("gawk") or shutil.which("awk")
    assert awk, "awk is needed (the build streams through it)"
    by_score = {}
    for path in sorted(SCORES.glob("*_hmPOS_GRCh38.txt")):
        out = subprocess.run([awk, B.AWK, str(path)], capture_output=True, text=True, check=True)
        by_score[path.name.split("_")[0]] = B.awk_rows(out.stdout)
    assert set(by_score) == set(gen.PANEL_SCORES)
    built = B.union_py(by_score)
    independent = gen.panel_union(gen.panel_score_rows(gen.Reference()), region_too=False)
    assert built == independent, f"build {built} vs generator {independent}"
    slice_rows = {(c, p): (a, k) for c, p, a, k in P.iter_rows(SLICE)}
    assert {k: v for k, v in slice_rows.items() if not in_apoe_region(*k)} == built
    # The cases §4 names, by role.
    sites = gen.prs_sites(gen.Reference())
    key = {role: ("chr" + s[3], s[4]) for role, s in sites.items()}
    assert built[key["a_at"]][1] == 2, "two scores name the pair at (a)"
    assert len(built[key["d1_two_scores"]][0]) == 3, "the second score's third allele joins the union"
    assert len(built[key["d2_infer"]][0]) == 3, "hm_inferOtherAllele adds its alleles"
    assert key["f_match_false"] not in built, "a row with hm_match_pos False is ignored"
    assert key["h_indel"] not in built, "an indel allele at a pair site is a third allele: left out"
    assert key["e_apoe"] not in built and key["e_apoe"] in slice_rows, \
        "the build drops the APOE region; the slice keeps it so the loader and provider are tested"


def test_numpy_aggregation_matches_union_py_when_numpy_is_here():
    import build_panel_alleles as B
    if B.np is None:
        return          # CI has no numpy; the full build needs it, the rule is held by union_py
    np = B.np
    rows = {"s1": [(1, 10, 1), (1, 10, 8), (1, 11, 2), (19, 44_900_000, 9)], "s2": [(1, 10, 4), (1, 11, 4)]}
    keys = masks = counts = None
    parts = [B.to_arrays(np.array(r, dtype=np.int64)) for r in rows.values()]
    keys, masks, counts = B.dedupe(np.concatenate([p[0] for p in parts]), np.concatenate([p[1] for p in parts]),
                                   np.concatenate([p[2] for p in parts]))
    sel = B.keep(keys, masks)
    got = {(B.CHROM_NAME[int(k) >> 32], int(k) & 0xFFFFFFFF): ("".join(a for a in B.LETTERS if int(m) & B.BIT[a]),
                                                              int(c))
           for k, m, c in zip(keys[sel], masks[sel], counts[sel])}
    assert got == B.union_py(rows), (got, B.union_py(rows))


# ----------------------------------------------------------------- loader --

class FakeConn:
    """Rows written so far, committed only on commit(); rollback() drops them."""

    def __init__(self, rows=None, builds=None):
        self.rows = list(rows or [])
        self.builds = list(builds or [])
        self._pending = None
        self.sql = []
        self.rollbacks = 0

    def execute(self, sql, params=None):
        self.sql.append(sql)
        if sql.startswith("DELETE FROM prs_panel_alleles"):
            self._pending = {"rows": [], "builds": self.builds}
        elif sql.startswith("DELETE FROM prs_panel_allele_builds"):
            self._pending["builds"] = []
        elif sql.startswith("INSERT INTO prs_panel_allele_builds"):
            self._pending["builds"] = self._pending["builds"] + [params]
        return self

    def executemany(self, sql, rows):
        assert sql.startswith("INSERT INTO prs_panel_alleles")
        self._pending["rows"] += list(rows)

    def commit(self):
        if self._pending is not None:
            self.rows, self.builds = self._pending["rows"], self._pending["builds"]
        self._pending = None

    def rollback(self):
        self.rollbacks += 1
        self._pending = None


def test_loader_keeps_the_apoe_region_out():
    conn = FakeConn()
    info = P.load(conn, SLICE, log=lambda _m: None, expected_sha256=P.file_sha256(SLICE))
    loaded = {(c, p) for c, p, _a, _k in conn.rows}
    assert not any(in_apoe_region(c, p) for c, p in loaded), "0 region rows loaded"
    assert info["dropped"] == 1 and info["n_sites"] == len(loaded)
    every = {(c, p) for c, p, _a, _k in P.iter_rows(SLICE)}
    assert loaded == {k for k in every if not in_apoe_region(*k)}
    assert conn.builds and conn.builds[0][0] == "fixture" and conn.builds[0][4] == P.file_sha256(SLICE)
    assert "DELETE FROM prs_panel_alleles" in conn.sql, "a reload replaces the table"


def test_the_pin_is_the_committed_file():
    assert P.file_sha256(P.VENDORED) == P.VENDORED_SHA256, \
        "the vendored file changed: paste the SHA-256 scripts/build_panel_alleles.py printed"
    import inspect
    assert inspect.signature(P.load).parameters["expected_sha256"].default == P.VENDORED_SHA256


def test_a_tampered_file_is_refused_and_the_table_is_unchanged():
    import tempfile
    before = [("chr1", 5, "AT", 1)]
    with tempfile.TemporaryDirectory() as d:
        bad = Path(d) / "panel_alleles.tsv"
        text = SLICE.read_text()
        bad.write_text(text.replace("\tAT\t2", "\tCG\t2", 1))
        conn = FakeConn(rows=before, builds=[("old",)])
        try:
            P.load(conn, bad, log=lambda _m: None, expected_sha256=P.file_sha256(SLICE))
            raise AssertionError("a file that is not the pinned one loaded")
        except P.PanelFileRefused:
            pass
        assert conn.rows == before and conn.builds == [("old",)]
        assert not any(q.startswith("DELETE") for q in conn.sql), "refused before anything was deleted"
        # The default pin is the vendored file's: the fixture slice is refused too.
        try:
            P.load(FakeConn(), SLICE, log=lambda _m: None)
            raise AssertionError("the default pin accepted another file")
        except P.PanelFileRefused:
            pass


def test_loader_refuses_a_malformed_row():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        bad = Path(d) / "bad.tsv"
        bad.write_text("chrom\tpos\talleles\tn_scores\nchr1\t4\tAT\t1\nchr1\t5\tTA\t1\n")  # unsorted
        conn = FakeConn(rows=[("chr2", 9, "CG", 1)])
        try:
            P.load(conn, bad, log=lambda _m: None, expected_sha256=P.file_sha256(bad), batch=1)
        except ValueError:
            assert conn.rows == [("chr2", 9, "CG", 1)] and conn.rollbacks, "rolled back, table intact"
            return
        raise AssertionError("a table that isn't the build's format loaded")


def test_ensure_loaded_skips_a_loaded_build_and_the_provider_waits_for_one():
    class Conn:
        def __init__(self, loaded):
            self.loaded, self.sql = loaded, []

        def execute(self, sql, params=()):
            self.sql.append(sql)
            row = {"ok": True} if "advisory" in sql else ({"1": 1} if self.loaded else None)

            class R:
                def fetchone(self_inner):
                    return row

                def fetchall(self_inner):
                    return [{"chrom": "chr7", "pos": 2000, "alleles": "CG"}] if "prs_panel_alleles " in sql else []
            return R()

        def commit(self):
            pass

        def rollback(self):
            pass
    c = Conn(loaded=True)
    assert P.ensure_loaded(c, log=lambda _m: None) is None
    assert not any("DELETE" in q or "advisory" in q for q in c.sql), "a recorded build is not reloaded"

    def provider(loaded):
        class Ctx(Conn):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return lambda: Ctx(loaded)
    logs = []
    got = KnownAlleles(connect=provider(False), log=logs.append).alleles([("chr7", 2000)])
    assert got == {}, "not loaded: PRS contributes nothing"
    assert any("not loaded" in m for m in logs)
    got = KnownAlleles(connect=provider(True), log=lambda _m: None).alleles([("chr7", 2000)])
    assert got == {("chr7", 2000): {"C", "G"}}


# --------------------------------------------------------------- provider --

def _region_locus():
    return ("chr19", 44_908_672)


def test_provider_never_asks_prs_about_the_apoe_region():
    k = KnownAlleles(prs_table=SLICE, log=lambda _m: None)
    region = _region_locus()
    assert region in P.read_table(SLICE), "the slice holds the region row"
    assert k.alleles([region]) == {}, "PRS is not consulted in the APOE region"
    assert prs_eligible([region, ("chr19", 44_799_999), ("chr19", 45_000_001)]) == \
        [("chr19", 44_799_999), ("chr19", 45_000_001)]

    asked = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=()):
            asked.append((sql, params))

            class R:
                def fetchall(self_inner):
                    return []

                def fetchone(self_inner):
                    return {"1": 1}     # a build of the pinned file is loaded
            return R()
    KnownAlleles(connect=Conn, log=lambda _m: None).alleles([region, ("chr7", 1000)])
    prs_queries = [p for s, p in asked if "FROM prs_panel_alleles" in s]
    assert prs_queries and all(44_908_672 not in p for p in prs_queries), prs_queries
    clinvar = [p for s, p in asked if "clinvar_annotations" in s]
    assert any(44_908_672 in p for p in clinvar), "ClinVar still applies in the region"


def test_sources_union_and_a_failed_prs_lookup_contributes_nothing():
    class Row(dict):
        pass

    def make(prs_fails):
        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=()):
                rows = []
                if "clinvar_annotations" in sql:
                    rows = [Row(chrom="chr7", pos=1000, ref="T", alt="C")]
                elif "prs_panel_alleles" in sql:
                    if prs_fails:
                        raise RuntimeError("relation does not exist")
                    rows = [Row(chrom="chr7", pos=1000, alleles="AT"), Row(chrom="chr7", pos=2000, alleles="CG")]

                class R:
                    def fetchall(self_inner):
                        return rows

                    def fetchone(self_inner):
                        return {"1": 1}
                return R()
        return Conn

    got = KnownAlleles(connect=make(False), log=lambda _m: None).alleles([("chr7", 1000), ("chr7", 2000)])
    assert got[("chr7", 1000)] == {"T", "A", "C"}, "ClinVar T>C plus PRS {T, A}: the union vetoes"
    assert got[("chr7", 2000)] == {"C", "G"}, "a PRS-only pair confirms"
    logs = []
    got = KnownAlleles(connect=make(True), log=logs.append).alleles([("chr7", 1000), ("chr7", 2000)])
    assert got == {("chr7", 1000): {"T", "C"}}, got
    assert any("PRS panel lookup failed" in m for m in logs)


# ------------------------------------------------------------ the fixture --

def _parse(with_prs: bool):
    import genome_support as G
    from backend.services.imports.contract import ImportContext
    from backend.services.imports.genome_array import parse
    prov = G.providers()
    prov["alleles"] = G.LociAlleles(prs=with_prs)
    from datetime import datetime, timezone
    ctx = ImportContext(user_id=4242, filename="prs.txt", now=datetime(2026, 1, 1, tzinfo=timezone.utc),
                        providers=prov)
    return parse(FIX / "strand_ambiguous_prs" / "input.txt", ctx)


def _counts(result):
    src = next(r for r in result.records if r.table == "genome_sources")
    return src.values["counts"]


def test_prs_source_moves_two_calls_from_flipped_to_palindromic():
    case = json.loads((FIX / "strand_ambiguous_prs" / "case.json").read_text())
    with_prs, without = _counts(_parse(True)), _counts(_parse(False))
    delta = case["without_prs"]
    assert without["palindromic"] - with_prs["palindromic"] == delta["palindromic"] == -2
    assert without["strand_flipped"] - with_prs["strand_flipped"] == delta["strand_flipped"] == 2
    assert with_prs["called"] - without["called"] == 2


def test_in_app_scores_called_sites_are_unchanged_by_the_prs_source():
    calls = {}
    for flag in (True, False):
        res = _parse(flag)
        calls[flag] = {(r.values["chrom"], r.values["pos"]) for r in res.records
                       if r.table == "variants" and r.values["genotype"] not in ("./.", ".")}
    changed = calls[True] ^ calls[False]
    by_score = defaultdict(int)
    for path in sorted((ROOT / "backend" / "data" / "prs_reference").glob("PGS*.json")):
        d = json.loads(path.read_text())
        for v in d.get("variants") or []:
            if (v["chrom"], int(v["pos"])) in changed:
                by_score[d["pgs_id"]] += 1
    assert len(changed) == 2 and not by_score, (changed, dict(by_score))


def test_migration_reasons_are_the_importers():
    from backend.migrations import m181_chip_no_call_reason as M
    from backend.services.imports.genome_array.parse import NO_CALL_REASON_VALUES
    assert set(M.REASONS) == set(NO_CALL_REASON_VALUES)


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
