#!/usr/bin/env python3
"""A `.genome` bundle's gVCF reference blocks decide its absent sites (HUD-321).

The bundle importer read only `variants.parquet`, so a bundle genome had
no depth at any absent site and every "not carried" rested on a 5 kb
inference from variant density. These tests build a bundle's
`callable_regions.parquet` in the real bundle's schema (field names and
types copied from one, in backend/services/testdata/; the rows are
synthetic) and check:

  * a PASS 0/0 block at depth >= 20 and GQ >= 20 is hom_ref; a LowGQ
    block, a no-call block, a PASS block below depth 20 and a
    non-reference record are no_call; a site outside every block is not
    stored, so it reads not_determined, with no inference from the deep
    calls around it;
  * a deletion's site needs every base it spans covered;
  * the spec's own table shape (callable, minimum_depth) reads the same;
  * the COPY lines and the site_calls / phrase_absence wording.

    .venv/bin/python backend/services/test_bundle_callability.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

from backend.services import bundle_callability as B  # noqa: E402
from backend.services import site_calls as S  # noqa: E402

SCHEMA = json.loads((ROOT / "backend/services/testdata/real_bundle_schema.json").read_text())


def _arrow_type(t):
    if isinstance(t, dict):
        if "struct" in t:
            return pa.struct([(n, _arrow_type(x)) for n, x in t["struct"]])
        if "list" in t:
            return pa.list_(_arrow_type(t["list"]))
    return {"string": pa.string(), "int64": pa.int64(), "bool": pa.bool_(), "double": pa.float64()}[t]


def _schema(name: str) -> pa.Schema:
    return pa.schema([(n, _arrow_type(t)) for n, t in SCHEMA[name]])


def _block(chrom, start, end, status, gt, dp, gq, min_dp, filt):
    return {"chrom": chrom, "start_pos": start, "end_pos": end, "status": status, "gt": gt, "dp": dp,
            "gq": gq, "min_dp": min_dp, "filter": filt, "trusted_lab_wgs": True,
            "source": "gvcf_reference_confidence"}


# Contiguous blocks, 1-based inclusive, as the real file lays them out, with
# one gap (1601-1999) where no block covers the genome.
BLOCKS = [
    _block("chr1", 1, 999, "hom_ref_block", "0/0", 34, 60, 31, "PASS"),          # site 500: hom_ref
    _block("chr1", 1000, 1099, "hom_ref_block", "0/0", 33, 12, 30, "LowGQ"),     # site 1050: no_call
    _block("chr1", 1100, 1199, "no_call_block", "./.", 4, 0, 2, "LowGQ"),        # site 1150: no_call
    _block("chr1", 1200, 1299, "hom_ref_block", "0/0", 15, 45, 12, "PASS"),      # site 1250: low depth
    _block("chr1", 1300, 1300, "non_ref_symbolic_block", "0/1", 30, 50, None, "PASS"),  # site 1300
    _block("chr1", 1301, 1400, "hom_ref_block", "0/0", 40, 15, 35, "PASS"),      # site 1350: low GQ
    _block("chr1", 1401, 1600, "hom_ref_block", "0/0", 40, 60, 38, "PASS"),      # deletion at 1598 spans out
    # 1601-1999: no block
    _block("chr1", 2000, 9000, "hom_ref_block", "0/0", 40, 60, 36, "PASS"),
    _block("chrX", 10, 20, "hom_ref_block", "0", 25, 40, 22, "PASS"),            # haploid 0
]

SITES = [("chr1", 500, 1), ("chr1", 1050, 1), ("chr1", 1150, 1), ("chr1", 1800, 1),
         ("chr1", 1250, 1), ("chr1", 1300, 1), ("chr1", 1350, 1),
         ("chr1", 1598, 5),      # a 5-base reference allele: 1598-1602, 1601-1602 in the gap
         ("chr1", 2500, 3),      # a 3-base allele inside one PASS block
         ("chr1", 990, 20),      # spans a PASS block into the LowGQ one
         ("chrX", 15, 1), ("chr2", 100, 1)]


def _write_bundle(root: Path, blocks=BLOCKS, *, callability=None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(blocks, schema=_schema("callable_regions.parquet")),
                   root / "callable_regions.parquet", row_group_size=3)
    if callability is not None:
        pq.write_table(pa.Table.from_pylist(callability, schema=_schema("callability.parquet")),
                       root / "callability.parquet")
    return root


def _verdicts(root: Path, sites=SITES, batch_size=4) -> dict:
    grouped = B.group_sites(sites)
    out = {(r.chrom, r.pos): r for r in B.site_depths_from_regions(root / "callable_regions.parquet",
                                                                  grouped, batch_size=batch_size)}
    return out


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="test_bundle_callability_"))


def test_fixture_schema_is_the_real_bundles():
    names = [n for n, _ in SCHEMA["callable_regions.parquet"]]
    assert names[:3] == ["chrom", "start_pos", "end_pos"] and {"status", "gt", "min_dp", "filter", "gq"} <= set(names)
    quality = dict(SCHEMA["variants.parquet"])["quality"]["struct"]
    assert [n for n, _ in quality][:2] == ["call_confidence", "origin"]


def test_pass_lowgq_nocall_and_outside_block():
    """The issue's case: hom_ref / no_call / no_call / not stored."""
    tmp = _tmp()
    try:
        v = _verdicts(_write_bundle(tmp))
        assert v[("chr1", 500)].call_status == "hom_ref" and v[("chr1", 500)].depth == 31
        assert v[("chr1", 500)].gq == 60 and v[("chr1", 500)].source == B.SOURCE_BLOCK
        assert v[("chr1", 1050)].call_status == "no_call" and v[("chr1", 1050)].filter == "LowGQ"
        assert v[("chr1", 1150)].call_status == "no_call" and v[("chr1", 1150)].filter == "no_call"
        assert ("chr1", 1800) not in v, "outside every block: no row, so not_determined"
        assert ("chr2", 100) not in v
    finally:
        shutil.rmtree(tmp)


def test_pass_block_below_the_floors_is_a_no_call():
    tmp = _tmp()
    try:
        v = _verdicts(_write_bundle(tmp))
        assert (v[("chr1", 1250)].call_status, v[("chr1", 1250)].filter) == ("no_call", "low_depth")
        assert v[("chr1", 1250)].depth == 12, "the block's minimum depth, not its mean"
        assert (v[("chr1", 1350)].call_status, v[("chr1", 1350)].filter) == ("no_call", "low_gq")
        assert (v[("chr1", 1300)].call_status, v[("chr1", 1300)].filter) == ("no_call", "non_ref")
        assert v[("chrX", 15)].call_status == "hom_ref", "a haploid 0 block is reference"
    finally:
        shutil.rmtree(tmp)


def test_a_deletion_needs_every_base_covered():
    tmp = _tmp()
    try:
        v = _verdicts(_write_bundle(tmp))
        assert ("chr1", 1598) not in v, "two of its five bases are in no block"
        assert v[("chr1", 2500)].call_status == "hom_ref"
        assert v[("chr1", 990)].call_status == "no_call", "its tail is in the LowGQ block"
    finally:
        shutil.rmtree(tmp)


def test_batch_size_does_not_change_the_answer():
    tmp = _tmp()
    try:
        root = _write_bundle(tmp)
        one = {k: (r.call_status, r.depth, r.filter) for k, r in _verdicts(root, batch_size=1).items()}
        big = {k: (r.call_status, r.depth, r.filter) for k, r in _verdicts(root, batch_size=10_000).items()}
        assert one == big
    finally:
        shutil.rmtree(tmp)


def test_reference_block_without_min_depth_is_undetermined():
    tmp = _tmp()
    try:
        root = _write_bundle(tmp, [_block("chr1", 1, 100, "hom_ref_block", "0/0", 40, 60, None, "PASS")])
        assert _verdicts(root, [("chr1", 50, 1)]) == {}
    finally:
        shutil.rmtree(tmp)


def test_spec_shaped_regions():
    tmp = _tmp()
    try:
        tmp.mkdir(exist_ok=True)
        pq.write_table(pa.table({
            "region_id": ["r1", "r2", "r3"], "chrom": ["chr3", "chr3", "chr3"],
            "start_pos": pa.array([1, 101, 201], pa.int64()), "end_pos": pa.array([100, 200, 300], pa.int64()),
            "callable": [True, False, True], "minimum_depth": pa.array([25, 30, 9], pa.int64()),
            "assay_scope": ["wgs"] * 3, "derivation": ["gvcf"] * 3,
        }), tmp / "callable_regions.parquet")
        v = _verdicts(tmp, [("chr3", 50, 1), ("chr3", 150, 1), ("chr3", 250, 1)])
        assert v[("chr3", 50)].call_status == "hom_ref"
        assert v[("chr3", 150)].call_status == "no_call"
        assert (v[("chr3", 250)].call_status, v[("chr3", 250)].filter) == ("no_call", "low_depth")
    finally:
        shutil.rmtree(tmp)


def test_callability_rows_for_absent_sites_only():
    def row(pos, **kw):
        base = {"callability_id": f"c{pos}", "variant_id": None, "gene_symbol": "CYP2C19", "chrom": "chr10",
                "pos": pos, "reference_observed": True, "callable": True, "panel": "CPIC_PGx",
                "status": "reference", "dp": 30, "gq": 50, "depth": 30, "genotype_quality": 50.0,
                "call_confidence": "high", "origin": "observed", "zygosity": "hom_ref",
                "trusted_lab_wgs": True, "assay_scope": "trusted_lab_wgs", "evidence_scope": "site"}
        base.update(kw)
        return base
    tmp = _tmp()
    try:
        root = _write_bundle(tmp, BLOCKS, callability=[
            row(10), row(20, depth=8, dp=8), row(30, callable=False),
            row(40, variant_id="chr10:40:A:G", status="carried_alt", zygosity="het"),
            row(50, call_confidence="low")])
        sites = [("chr10", p, 1) for p in (10, 20, 30, 40, 50, 60)]
        got = {(r.chrom, r.pos): r for r in B.bundle_site_depths(root, sites)}
        assert got[("chr10", 10)].call_status == "hom_ref" and got[("chr10", 10)].source == B.SOURCE_CALLABILITY
        assert got[("chr10", 20)].filter == "low_depth"
        assert got[("chr10", 30)].filter == "not_callable"
        assert ("chr10", 40) not in got, "a carried call is the variants table's"
        assert got[("chr10", 50)].filter == "low_confidence"
        assert ("chr10", 60) not in got
    finally:
        shutil.rmtree(tmp)


def test_copy_line_shape():
    line = B.copy_line(59, B.SiteDepth("chr1", 500, 31, "hom_ref", 60, "PASS", B.SOURCE_BLOCK))
    assert line.split("\t") == ["59", "chr1", "500", "31", "bundle:gvcf_block", "hom_ref", "60", "PASS"]
    assert len(line.split("\t")) == len(B.COPY_DEPTH_COLUMNS)
    assert B.copy_line(1, B.SiteDepth("chr1", 1, 0, "no_call", None, "no_call", B.SOURCE_BLOCK)).split("\t")[6] == "\\N"


# ------------------------------------------------- site_calls with blocks --

class _Conn:
    """Variant rows and user_locus_depth rows by (chrom, pos). PERCENTILE_CONT
    (the neighborhood query) records that it was asked."""

    def __init__(self, variants, loci):
        self.variants, self.loci, self.neighborhood_asked = variants, loci, 0

    def execute(self, sql, params):
        if "PERCENTILE_CONT" in sql:
            self.neighborhood_asked += 1
            return _Cur([{"n": 12, "med": 41.0}])     # plenty of deep calls nearby
        if "call_status IS NOT NULL LIMIT 1" in sql:
            return _Cur([{"x": 1}] if any(r.get("call_status") for r in self.loci.values()) else [])
        if "genome_sources" in sql:
            return _Cur([])
        loci = list(zip(params[1::2], params[2::2]))
        if "FROM variants" in sql:
            return _Cur([dict(chrom=c, pos=p, **self.variants[(c, p)]) for c, p in loci if (c, p) in self.variants])
        return _Cur([dict(chrom=c, pos=p, **self.loci[(c, p)]) for c, p in loci if (c, p) in self.loci])


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


def _locus(r: B.SiteDepth) -> dict:
    return {"depth": r.depth, "call_status": r.call_status, "gq": r.gq, "filter": r.filter, "source": r.source}


def test_site_calls_read_blocks_and_never_infer():
    """End to end from the parquet: hom_ref / no_call / no_call /
    not_determined, and the neighborhood is never consulted."""
    tmp = _tmp()
    try:
        v = _verdicts(_write_bundle(tmp))
        conn = _Conn({}, {k: _locus(r) for k, r in v.items()})
        loci = [("chr1", 500), ("chr1", 1050), ("chr1", 1150), ("chr1", 1800)]
        calls = S.site_calls(conn, 1, loci, source={"kind": "genome_bundle"})
        assert [calls[l]["status"] for l in loci] == ["hom_ref", "no_call", "no_call", "not_determined"]
        assert conn.neighborhood_asked == 0, "no inference once blocks exist"
        assert calls[("chr1", 500)]["depth_basis"] == "gvcf_block"
        assert S.negative_allowed(calls[("chr1", 500)])
        assert not S.negative_allowed(calls[("chr1", 1050)])
        assert S.phrase_absence(calls[("chr1", 500)]) == \
            "not carried (homozygous reference, gVCF reference block at minimum depth 31)"
        assert S.phrase_absence(calls[("chr1", 1050)]) == "not determined (the gVCF filtered the block (LowGQ))"
        assert S.phrase_absence(calls[("chr1", 1800)]) == "not determined (no gVCF reference block covers the site)"
    finally:
        shutil.rmtree(tmp)


def test_without_blocks_the_inference_is_labeled():
    conn = _Conn({}, {})
    call = S.site_calls(conn, 1, [("chr1", 1800)], source={"kind": "wgs_vcf"})[("chr1", 1800)]
    assert conn.neighborhood_asked == 1
    assert call["status"] == "not_determined" and call["depth_basis"] == "neighborhood" and call["inferred"]
    assert not S.negative_allowed(call), "an inference is never a negative (HUD-345)"
    assert S.INFERRED_LABEL in call["basis"] and S.INFERRED_LABEL in S.phrase_absence(call)
    assert "sequenced" not in S.phrase_absence(call) and "not carried" not in S.phrase_absence(call)


def test_fetch_depths_hides_no_call_blocks():
    """PRS and the PharmCAT check read depth >= 20 as covered; a deep LowGQ
    block must not look covered to them."""
    conn = _Conn({}, {("chr1", 1): {"depth": 40, "call_status": "no_call", "gq": 5, "filter": "LowGQ",
                                    "source": B.SOURCE_BLOCK},
                      ("chr1", 2): {"depth": 40, "call_status": "hom_ref", "gq": 60, "filter": "PASS",
                                    "source": B.SOURCE_BLOCK},
                      ("chr1", 3): {"depth": 25, "call_status": None, "gq": None, "filter": None,
                                    "source": "depth.tsv"}})
    assert S.fetch_depths(conn, 1, [("chr1", 1), ("chr1", 2), ("chr1", 3)]) == {("chr1", 2): 40, ("chr1", 3): 25}


def _variants_part(root: Path) -> None:
    part = root / "variants.parquet" / "chrom=chr1"
    part.mkdir(parents=True)
    fields = dict(SCHEMA["variants.parquet"])
    q, g = _arrow_type(fields["quality"]), _arrow_type(fields["genotype"])

    def quality(conf, dp):
        return {"call_confidence": conf, "origin": "observed", "imputation_r2": None,
                "imputation_panel": None, "dp": dp, "gq": 50}
    pq.write_table(pa.table({
        "variant_id": ["chr1:3000:A:G", "chr1:3100:C:T", "chr1:3200:G:A"],
        "pos": pa.array([3000, 3100, 3200], pa.int64()), "ref": ["A", "C", "G"], "alt": ["G", "T", "A"],
        "rsid": [None, None, None],
        "quality": pa.array([quality("high", 35), quality("low", 7), quality("high", 30)], q),
        "genotype": pa.array([{"gt": [0, 1], "phased": False, "zygosity": "het", "allele_balance": 0.5},
                              {"gt": [0, 1], "phased": False, "zygosity": "het", "allele_balance": 0.5},
                              {"gt": [0, 1], "phased": False, "zygosity": "het", "allele_balance": 0.1}], g),
    }), part / "part-0.parquet")


def test_backfill_extract_needs_no_database():
    """`bundle-depth extract` (pipeline/bundle_backfill.py) runs where the
    bundle is: depth verdicts, the quality rows that differ from the
    default, and the source profile, from files alone."""
    from pipeline import bundle_backfill as BB
    tmp = _tmp()
    try:
        root = _write_bundle(tmp / "b.genome")
        _variants_part(root)
        (root / "manifest.json").write_text(json.dumps({"schema_version": "1.1.0", "genome_build": "GRCh38"}))
        (root / "source_profile.json").write_text(json.dumps({"pipeline_mode": "trusted_wgs_gvcf_direct"}))
        sites_file = tmp / "sites.tsv.gz"
        assert BB.write_sites(SITES, sites_file) == len(SITES)
        assert BB.read_sites(sites_file) == SITES
        out = tmp / "out"
        counts = BB.extract(root, BB.read_sites(sites_file), out, log=lambda _m: None)
        assert (counts["hom_ref"], counts["no_call"], counts["quality_rows"]) == (3, 6, 2), counts
        import gzip
        depth = [l.rstrip("\n").split("\t") for l in gzip.open(out / BB.DEPTH_FILE, "rt")]
        assert ["chr1", "500", "31", "bundle:gvcf_block", "hom_ref", "60", "PASS"] in depth
        quality = sorted(l.rstrip("\n").split("\t")[:6] for l in gzip.open(out / BB.QUALITY_FILE, "rt"))
        assert quality == [["chr1", "3100", "C", "T", "low", "observed"],
                           ["chr1", "3200", "G", "A", "high", "observed"]], quality
        assert json.loads((out / BB.PROFILE_FILE).read_text())["pipeline_mode"] == "trusted_wgs_gvcf_direct"
        import stat
        assert stat.S_IMODE(out.stat().st_mode) == 0o700
        for f in (BB.DEPTH_FILE, BB.QUALITY_FILE, BB.PROFILE_FILE, BB.PROVENANCE_FILE):
            assert stat.S_IMODE((out / f).stat().st_mode) == 0o600, f
        prov = json.loads((out / BB.PROVENANCE_FILE).read_text())
        from backend.services.genome_bundle import manifest_digest
        assert prov["manifest_sha256"] == manifest_digest({"schema_version": "1.1.0", "genome_build": "GRCh38"})
    finally:
        shutil.rmtree(tmp)


def test_backfill_writes_only_quality_that_matters():
    from pipeline.bundle_backfill import needs_quality as nq
    assert not nq("high", "observed", "heterozygous", 0.5)
    assert not nq(None, None, "heterozygous", None)
    assert nq("medium", "observed", "heterozygous", 0.5) and nq("high", "imputed", "heterozygous", 0.5)
    assert nq("high", "observed", "heterozygous", 0.2) and nq("high", "observed", "heterozygous", 0.8)
    assert nq("high", "observed", "homozygous_alt", 0.85) and not nq("high", "observed", "homozygous_alt", 0.95)


def test_coverage_is_the_union_of_blocks():
    """Security 5 / geneticist 6: a repeated block counts once. Summing
    lengths read [1,100] twice as 22 bases of a 20-base site at 90-109."""
    tmp = _tmp()
    try:
        dup = [_block("chr4", 1, 100, "hom_ref_block", "0/0", 40, 60, 35, "PASS")] * 2
        root = _write_bundle(tmp / "dup", dup)
        assert _verdicts(root, [("chr4", 90, 20)]) == {}, "bases 101-109 are in no block"
        over = [_block("chr4", 1, 100, "hom_ref_block", "0/0", 40, 60, 35, "PASS"),
                _block("chr4", 50, 120, "hom_ref_block", "0/0", 40, 60, 33, "PASS"),
                _block("chr4", 60, 70, "hom_ref_block", "0/0", 40, 60, 30, "PASS")]   # nested
        root = _write_bundle(tmp / "over", over)
        for bs in (1, 2, 100):
            v = _verdicts(root, [("chr4", 90, 20), ("chr4", 115, 10)], batch_size=bs)
            assert v[("chr4", 90)].call_status == "hom_ref", (bs, v)
            assert ("chr4", 115) not in v, (bs, "121-124 uncovered")
    finally:
        shutil.rmtree(tmp)


def test_spec_shape_reads_gq():
    tmp = _tmp()
    try:
        tmp.mkdir(exist_ok=True)
        pq.write_table(pa.table({
            "region_id": ["r1", "r2"], "chrom": ["chr3", "chr3"],
            "start_pos": pa.array([1, 101], pa.int64()), "end_pos": pa.array([100, 200], pa.int64()),
            "callable": [True, True], "minimum_depth": pa.array([25, 30], pa.int64()),
            "gq": pa.array([60, 12], pa.int64()),
            "assay_scope": ["wgs"] * 2, "derivation": ["gvcf"] * 2,
        }), tmp / "callable_regions.parquet")
        v = _verdicts(tmp, [("chr3", 50, 1), ("chr3", 150, 1)])
        assert v[("chr3", 50)].call_status == "hom_ref"
        assert (v[("chr3", 150)].call_status, v[("chr3", 150)].filter) == ("no_call", "low_gq")
    finally:
        shutil.rmtree(tmp)


def test_callability_has_a_row_cap():
    """Security 2: a callability file past the cap is not read; the import
    gets a warning and the block verdicts stand."""
    row = {"callability_id": "c", "variant_id": None, "gene_symbol": "G", "chrom": "chr10", "pos": 10,
           "reference_observed": True, "callable": True, "panel": "p", "status": "reference", "dp": 30, "gq": 50,
           "depth": 30, "genotype_quality": 50.0, "call_confidence": "high", "origin": "observed",
           "zygosity": "hom_ref", "trusted_lab_wgs": True, "assay_scope": "a", "evidence_scope": "site"}
    tmp = _tmp()
    try:
        root = _write_bundle(tmp, BLOCKS, callability=[row, {**row, "pos": 11}, {**row, "pos": 12}])
        grouped = B.group_sites([("chr10", 10, 1)])
        try:
            list(B.site_depths_from_callability(root / "callability.parquet", grouped, max_rows=2))
            raise AssertionError("over the cap must raise")
        except B.CallabilityTooLarge:
            pass
        got = [r.pos for r in B.site_depths_from_callability(root / "callability.parquet", grouped,
                                                             batch_size=1)]
        assert got == [10], "filtered to the asserted sites in Arrow, across batches"
        saved = B.MAX_CALLABILITY_ROWS
        warnings: list = []
        try:
            B.MAX_CALLABILITY_ROWS = 2
            out = list(B.bundle_site_depths(root, [("chr1", 500, 1), ("chr10", 10, 1)], warnings=warnings))
        finally:
            B.MAX_CALLABILITY_ROWS = saved
        assert [(r.chrom, r.pos) for r in out] == [("chr1", 500)], out
        assert warnings and "callability skipped" in warnings[0]
    finally:
        shutil.rmtree(tmp)


def test_source_profile_keeps_only_the_allowlist():
    from backend.services import genome_bundle as G
    raw = {"sample_id": "S1", "external_sample_id": "E1", "variant_caller": "DRAGEN",
           "variant_caller_version": "4.3", "pipeline_mode": "trusted_wgs_gvcf_direct",
           "sample_identifier_mapping": {"vcf_sample_name": "LAB-1"},
           "input": {"filename": "S1.gvcf.gz", "sha256": "ab"},
           "detected_input": {"is_gvcf": True, "genome_build": "hg38", "vcf_sample_name": "LAB-1",
                              "vcf_sample_names": ["LAB-1"]}}
    out = G.filter_source_profile(raw)
    assert out == {"variant_caller": "DRAGEN", "variant_caller_version": "4.3",
                   "pipeline_mode": "trusted_wgs_gvcf_direct",
                   "detected_input": {"is_gvcf": True, "genome_build": "hg38"}}, out
    assert "LAB-1" not in json.dumps(out) and "S1" not in json.dumps(out)
    tmp = _tmp()
    try:
        tmp.mkdir(exist_ok=True)
        (tmp / "manifest.json").write_text("{}")
        b = G.Bundle(root=tmp, manifest={}, schema_version="1.1.0", genome_build="GRCh38")
        (tmp / "source_profile.json").write_text("[" * 100_000 + "]" * 100_000)
        assert b.source_profile() is None and b.warnings, "deep nesting is a warning, not a crash"
        (tmp / "source_profile.json").write_text(json.dumps({"x": "y" * (G.MAX_SOURCE_PROFILE_BYTES + 1)}))
        b.warnings.clear()
        assert b.source_profile() is None and "over 1 MB" in b.warnings[0]
    finally:
        shutil.rmtree(tmp)


def test_backfill_dirs_are_private():
    import stat
    from pipeline import bundle_backfill as BB
    tmp = _tmp()
    try:
        tmp.mkdir(exist_ok=True)
        new = tmp / "new"
        BB._private_dir(new)
        assert stat.S_IMODE(new.stat().st_mode) == 0o700
        open_dir = tmp / "open"
        open_dir.mkdir()
        os.chmod(open_dir, 0o755)
        try:
            BB._private_dir(open_dir)
            raise AssertionError("a world-readable out-dir must be refused")
        except PermissionError:
            pass
    finally:
        shutil.rmtree(tmp)


def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn(); print(f"  ok   {name}")
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            failed += 1; print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


def test_callable_blocks_coalescing_and_range_lookups():
    """HUD-507: callable_blocks_from_regions coalesces adjacent identical blocks,
    splits overlaps with worst-severity precedence, and site_calls resolves
    arbitrary WGS sites from user_callable_blocks (PASS -> hom_ref, LowGQ ->
    no_call, no_call -> no_call, outside -> not_determined with no 5 kb
    inference, and variant row beats no_call depth/block)."""
    import sqlite3
    from backend.services import site_calls as SC

    tmp = _tmp()
    try:
        blocks = [
            # Two adjacent PASS 0/0 blocks covering chr22:43928000..43929000 -> coalesce into 1
            _block("chr22", 43928000, 43928500, "hom_ref_block", "0/0", 42, 60, 38, "PASS"),
            _block("chr22", 43928501, 43929000, "hom_ref_block", "0/0", 40, 55, 34, "PASS"),
            # Overlapping LowGQ inside a wider PASS block -> split into 3 disjoint spans
            _block("chr19", 19268000, 19269000, "hom_ref_block", "0/0", 40, 60, 35, "PASS"),
            _block("chr19", 19268700, 19268800, "hom_ref_block", "0/0", 30, 10, 28, "LowGQ"),
            # No-call block
            _block("chr19", 19270000, 19270500, "no_call_block", "./.", 0, 0, 0, "PASS"),
        ]
        root = _write_bundle(tmp / "ranges.genome", blocks)
        emitted = list(B.callable_blocks_from_regions(root / "callable_regions.parquet", batch_size=2))
        c22 = [b for b in emitted if b.chrom == "chr22"]
        assert len(c22) == 1, c22
        assert (c22[0].start_pos, c22[0].end_pos, c22[0].min_depth, c22[0].gq, c22[0].call_status) == (
            43928000, 43929000, 34, 55, "hom_ref"
        ), c22[0]
        c19 = [b for b in emitted if b.chrom == "chr19"]
        assert [(b.start_pos, b.end_pos, b.call_status, b.filter) for b in c19] == [
            (19268000, 19268699, "hom_ref", "PASS"),
            (19268700, 19268800, "no_call", "LowGQ"),
            (19268801, 19269000, "hom_ref", "PASS"),
            (19270000, 19270500, "no_call", "no_call"),
        ], c19

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE variants (user_id INTEGER, chrom TEXT, pos INTEGER, rsid TEXT, ref TEXT, alt TEXT,
                genotype TEXT, zygosity TEXT, depth INTEGER, genotype_quality INTEGER, call_confidence TEXT,
                call_origin TEXT, allele_balance REAL);
            CREATE TABLE user_locus_depth (user_id INTEGER, chrom TEXT, pos INTEGER, depth INTEGER,
                call_status TEXT, gq INTEGER, filter TEXT, source TEXT);
            CREATE TABLE user_callable_blocks (user_id INTEGER, chrom TEXT, start_pos INTEGER, end_pos INTEGER,
                min_depth INTEGER, gq INTEGER, call_status TEXT, filter TEXT, source TEXT);
            CREATE TABLE genome_sources (user_id INTEGER, kind TEXT, vendor TEXT, is_primary INTEGER);
            CREATE TABLE clinvar_annotations (id INTEGER PRIMARY KEY, rsid TEXT, chrom TEXT, pos INTEGER);
            CREATE TABLE snpedia_annotations (rsid TEXT, chromosome TEXT, position INTEGER);
            CREATE TABLE rsid_merges (old_rsid TEXT PRIMARY KEY, current_rsid TEXT, release TEXT);
        """)
        for b in emitted:
            conn.execute(
                "INSERT INTO user_callable_blocks VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)",
                (b.chrom, b.start_pos, b.end_pos, b.min_depth, b.gq, b.call_status, b.filter, b.source),
            )
        # Contradictory no_call depth row + real het variant at chr22:43928075 (rs738407): variant wins!
        conn.execute("INSERT INTO user_locus_depth VALUES (1, 'chr22', 43928075, 0, 'no_call', 0, 'no_call', 'bundle:gvcf_block')")
        conn.execute("INSERT INTO variants VALUES (1, 'chr22', 43928075, 'rs738407', 'T', 'C', '0/1', 'heterozygous', 41, 60, 'high', 'observed', 0.49)")
        # Nearby deep calls around uncovered chr22:43931000 -> must stay not_determined (no 5 kb inference!)
        for k in range(6):
            conn.execute("INSERT INTO variants VALUES (1, 'chr22', ?, NULL, 'A', 'G', '0/1', 'heterozygous', 40, 60, 'high', 'observed', 0.5)",
                         (43931010 + k * 10,))

        got = SC.site_calls(conn, 1, [
            ("chr22", 43928847),   # PNPLA3 inside PASS block
            ("chr22", 43928075),   # rs738407 het variant beating no_call depth
            ("chr19", 19268740),   # inside LowGQ block
            ("chr19", 19270200),   # inside no_call block
            ("chr22", 43931000),   # outside every block despite nearby calls
        ])
        assert got[("chr22", 43928847)]["status"] == "hom_ref" and got[("chr22", 43928847)]["depth"] == 34
        assert got[("chr22", 43928075)]["status"] == "variant" and got[("chr22", 43928075)]["genotype"] == "0/1"
        assert got[("chr19", 19268740)]["status"] == "no_call" and got[("chr19", 19268740)]["no_call_reason"] == "LowGQ"
        assert got[("chr19", 19270200)]["status"] == "no_call" and got[("chr19", 19270200)]["no_call_reason"] == "no_call"
        assert got[("chr22", 43931000)]["status"] == "not_determined"
        assert got[("chr22", 43931000)]["basis"] == SC.NO_BLOCK_BASIS

        # Uncarried rsid resolution across shared reference sources + rsid_merges(current_rsid)
        pos_tm6sf2 = SC.resolve_rsid_position(conn, "rs58542926")
        assert pos_tm6sf2 == {
            "chrom": "chr19", "pos": 19268740,
            "position_source": "curated_reference", "resolved_rsid": "rs58542926",
        }, pos_tm6sf2
        conn.execute("INSERT INTO clinvar_annotations VALUES (1, 'rs738409', '22', 43928847)")
        conn.execute("INSERT INTO rsid_merges VALUES ('rs111111', 'rs738409', 'b156')")
        pos_merged = SC.resolve_rsid_position(conn, "rs111111")
        assert pos_merged == {
            "chrom": "chr22", "pos": 43928847,
            "position_source": "clinvar", "resolved_rsid": "rs738409",
        }, pos_merged
        # SNPedia is a carried-variant cache: must NEVER be used as an existence oracle for uncarried rsIDs
        conn.execute("INSERT INTO snpedia_annotations VALUES ('rs9990001', '7', 123456)")
        assert SC.resolve_rsid_position(conn, "rs9990001") is None
        assert SC.resolve_rsid_position(conn, "rs999999999999") is None
        assert SC.resolve_rsid_position(conn, "not-an-rsid") is None

        # Batch-size invariance on out-of-order overlap + missing-depth coalescing + bad/null coords + chrom validation
        edge_blocks = [
            _block("22", 100, 200, "hom_ref_block", "0/0", 40, 60, 35, "PASS"),
            _block("22", 300, 400, "hom_ref_block", "0/0", 40, 60, 35, "PASS"),
            _block("22", 150, 180, "hom_ref_block", "0/0", 30, 10, 28, "LowGQ"),
            # Adjacent no_call blocks where second has missing depth: must coalesce identically across batch sizes
            _block("22", 500, 510, "no_call_block", "./.", 10, 0, 10, "PASS"),
            _block("22", 511, 520, "no_call_block", "./.", None, None, None, "PASS"),
            # Invalid rows: null coords, inverted coords, zero-pos, blank/hostile chrom (COPY injection attempt)
            _block("22", None, None, "hom_ref_block", "0/0", 40, 60, 35, "PASS"),
            _block("22", 900, 800, "hom_ref_block", "0/0", 40, 60, 35, "PASS"),
            _block("22", 0, 10, "hom_ref_block", "0/0", 40, 60, 35, "PASS"),
            _block("   ", 1000, 1010, "hom_ref_block", "0/0", 40, 60, 35, "PASS"),
            _block("chr1\t1\t10\n1\tchr2", 1000, 1010, "hom_ref_block", "0/0", 40, 60, 35, "PASS"),
        ]
        edge_root = _write_bundle(tmp / "edge.genome", edge_blocks)
        r1 = list(B.callable_blocks_from_regions(edge_root / "callable_regions.parquet", batch_size=1))
        r2 = list(B.callable_blocks_from_regions(edge_root / "callable_regions.parquet", batch_size=2))
        r10 = list(B.callable_blocks_from_regions(edge_root / "callable_regions.parquet", batch_size=10))
        assert r1 == r2 == r10, (r1, r2, r10)
        assert [(b.chrom, b.start_pos, b.end_pos, b.min_depth, b.call_status) for b in r10] == [
            ("chr22", 100, 149, 35, "hom_ref"),
            ("chr22", 150, 180, 28, "no_call"),
            ("chr22", 181, 200, 35, "hom_ref"),
            ("chr22", 300, 400, 35, "hom_ref"),
            ("chr22", 500, 520, 0, "no_call"),
        ], r10
        # block_copy_line rejects crafted chroms directly
        try:
            B.block_copy_line(1, B.CallableBlock("chr1\t1\n2\tchr2", 1, 10, 30, "hom_ref", 60, "PASS"))
            raise AssertionError("crafted chrom must be rejected")
        except ValueError:
            pass
        # O(N log N) sweep sanity on 2,000 overlapping intervals
        heavy = [(1 + i, 5000 + i, B.OK if i % 2 == 0 else B.F_LOWGQ, 30, 60) for i in range(2000)]
        merged_heavy = list(B._emit_merged_run("chr1", heavy))
        assert merged_heavy and all(
            merged_heavy[k].start_pos > merged_heavy[k - 1].end_pos for k in range(1, len(merged_heavy))
        ), merged_heavy[:5]

        # Single-pass scan_regions_for_depth_and_blocks matches two-pass output identically
        sites_for_single = B.group_sites([
            ("chr22", 120, 1), ("chr22", 160, 1), ("chr22", 350, 1), ("chr22", 515, 1),
        ])
        expected_depths = list(B.site_depths_from_regions(edge_root / "callable_regions.parquet", sites_for_single))
        expected_blocks = list(B.callable_blocks_from_regions(edge_root / "callable_regions.parquet"))
        for bs in (1, 2, 10):
            got_blocks: list[B.CallableBlock] = []
            got_depths = list(B.scan_regions_for_depth_and_blocks(
                edge_root / "callable_regions.parquet", sites_for_single, got_blocks.append, batch_size=bs,
            ))
            assert got_depths == expected_depths, (bs, got_depths, expected_depths)
            assert got_blocks == expected_blocks, (bs, got_blocks, expected_blocks)

        # Block error callback stops block emission without losing site-depth folding
        saved_cap = B.MAX_CALLABLE_BLOCKS
        B.MAX_CALLABLE_BLOCKS = 2
        block_errs: list[Exception] = []
        partial_blocks: list[B.CallableBlock] = []
        try:
            got_depths_err = list(B.scan_regions_for_depth_and_blocks(
                edge_root / "callable_regions.parquet", sites_for_single,
                partial_blocks.append, on_block_error=block_errs.append,
            ))
            assert len(block_errs) == 1, block_errs
            assert got_depths_err == expected_depths, (got_depths_err, expected_depths)
        finally:
            B.MAX_CALLABLE_BLOCKS = saved_cap

        # prepare_bundle_callability writes identical TSVs in one pass, merges callability.parquet,
        # and cleans up blocks_out on block-cap error while preserving depth_out
        from backend.services import genome_bundle as GB
        cal_root = _write_bundle(tmp / "edge_cal.genome", edge_blocks, callability=[
            {"chrom": "22", "pos": 120, "variant_id": None, "status": "hom_ref", "zygosity": "hom_ref",
             "depth": 45, "genotype_quality": 99.0, "call_confidence": "high",
             "callable": True, "reference_observed": True},
        ])
        depth_tsv = tmp / "sp_depth.tsv"
        blocks_tsv = tmp / "sp_blocks.tsv"
        d_cnt, b_cnt, b_ok = GB.prepare_bundle_callability(
            cal_root, 7,
            [("chr22", 120, 1), ("chr22", 160, 1), ("chr22", 350, 1), ("chr22", 515, 1)],
            depth_tsv, blocks_tsv, log=lambda _m: None,
        )
        assert b_ok is True
        # 4 rows from callable_regions (2 hom_ref, 2 no_call) + 1 hom_ref row from callability.parquet
        assert d_cnt == {"hom_ref": 3, "no_call": 2}, d_cnt
        assert b_cnt == {"hom_ref": 3, "no_call": 2}, b_cnt
        assert len(blocks_tsv.read_text().strip().splitlines()) == 5
        assert "bundle:callability" in depth_tsv.read_text()

        saved_cap = B.MAX_CALLABLE_BLOCKS
        B.MAX_CALLABLE_BLOCKS = 2
        cap_warnings: list[str] = []
        depth_tsv2 = tmp / "sp_depth_cap.tsv"
        blocks_tsv2 = tmp / "sp_blocks_cap.tsv"
        try:
            d_cnt2, b_cnt2, b_ok2 = GB.prepare_bundle_callability(
                edge_root, 7,
                [("chr22", 120, 1), ("chr22", 160, 1), ("chr22", 350, 1), ("chr22", 515, 1)],
                depth_tsv2, blocks_tsv2, log=lambda _m: None, warnings=cap_warnings,
            )
            assert b_ok2 is False
            assert b_cnt2 == {"hom_ref": 0, "no_call": 0}, b_cnt2
            assert not blocks_tsv2.exists(), "blocks_out must be unlinked on block-cap error"
            assert cap_warnings and "callable block ranges not imported" in cap_warnings[0], cap_warnings
            assert d_cnt2 == {"hom_ref": 2, "no_call": 2}, d_cnt2
            assert len(depth_tsv2.read_text().strip().splitlines()) == 4
        finally:
            B.MAX_CALLABLE_BLOCKS = saved_cap
    finally:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    sys.exit(_run())
