#!/usr/bin/env python3
"""The .genome importer, without a database.

Guards the part that decides what lands in `variants`: opening a bundle in
each of its three packagings, refusing the ones that would corrupt the
genome (wrong build, wrong major version, a truncated file whose hash no
longer matches, an archive member that climbs out of its folder), and the
exact COPY line for each genotype shape so a bundle-imported genome is
indistinguishable from a VCF-imported one downstream.

Builds its own tiny bundle with pyarrow, so it needs the venv:

    .venv/bin/python backend/services/test_genome_bundle.py
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import genome_bundle as G  # noqa: E402
import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402


# ---------------------------------------------------------------- fixture --

ROWS = [
    # variant_id, chrom, pos, ref, alt, rsid, gt, dp, gq
    ("chr1:100:A:G", "chr1", 100, "A", "G", "rs1", [0, 1], 30, 99),
    ("chr1:200:C:T", "chr1", 200, "C", "T", None, [1, 1], 12, None),
    ("chr1:300:G:GA", "chr1", 300, "G", "GA", "rs3", [0, 0], 40, 50),
    ("chr2:50:T:C", "chr2", 50, "T", "C", "rs4", [None, 1], None, None),
    ("chrY:70:A:C", "chrY", 70, "A", "C", "rs5", [1], 8, 20),
]


def _write_variants(root: Path) -> None:
    by_chrom: dict[str, list] = {}
    for r in ROWS:
        by_chrom.setdefault(r[1], []).append(r)
    for chrom, rows in by_chrom.items():
        table = pa.table({
            "variant_id": [r[0] for r in rows],
            "pos": pa.array([r[2] for r in rows], pa.int64()),
            "ref": [r[3] for r in rows],
            "alt": [r[4] for r in rows],
            "rsid": [r[5] for r in rows],
            "quality": pa.array(
                [{"call_confidence": "high", "origin": "observed", "dp": r[7], "gq": r[8]} for r in rows],
                pa.struct([("call_confidence", pa.string()), ("origin", pa.string()),
                           ("dp", pa.int64()), ("gq", pa.int64())])),
            "genotype": pa.array(
                [{"gt": r[6], "phased": False, "zygosity": "x"} for r in rows],
                pa.struct([("gt", pa.list_(pa.int64())), ("phased", pa.bool_()), ("zygosity", pa.string())])),
        })
        part = root / "variants.parquet" / f"chrom={chrom}"
        part.mkdir(parents=True)
        pq.write_table(table, part / "part-0000.parquet")


def make_bundle(root: Path, *, build="GRCh38", version="1.1.0") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _write_variants(root)
    pq.write_table(pa.table({
        "gene_symbol": ["CYP2D6"], "diplotype": ["*1/*4"], "phenotype": ["intermediate metaboliser"],
        "cpic_level": ["A"], "affected_drugs": [["codeine"]], "caller": ["pharmcat"], "caller_version": ["2.10"],
    }), root / "pharmacogenomics.parquet")
    pq.write_table(pa.table({
        "trait": ["BMI", "T2D"], "score_value": [0.2, -0.1], "percentile": [56.0, 12.5],
        "reference_population": ["EUR", "EUR"], "training_source": ["PGS000027", "PGS000036"],
        "training_date": ["2024-08-15", "2024-01-01"], "model_type": ["linear", "linear"],
    }), root / "prs.parquet")
    (root / "findings.json").write_text(json.dumps({"schema_version": version, "actionable_findings": []}))
    (root / "schema.json").write_text(json.dumps({"version": version}))
    files = {}
    for name in ("variants.parquet", "pharmacogenomics.parquet", "prs.parquet", "findings.json", "schema.json"):
        files[name] = {"sha256": G.sha256_of(root / name), "rows": len(ROWS) if name == "variants.parquet" else None}
    (root / "manifest.json").write_text(json.dumps({
        "schema_version": version, "pipeline_version": "test-0", "genome_build": build,
        "generated_at": "2026-09-01T00:00:00+00:00", "normalization": "bcftools norm --atomize",
        "annotation_sources": {"clinvar": "2026-08"}, "consensus_definitions": {}, "files": files,
    }))
    return root


EXPECTED_LINES = [
    # ..., user_id, call_confidence, call_origin, allele_balance (HUD-321)
    "chr1\t100\trs1\tA\tG\t0/1\theterozygous\t30\t99\tu1\thigh\tobserved\t\\N",
    "chr1\t200\t\\N\tC\tT\t1/1\thomozygous_alt\t12\t\\N\tu1\thigh\tobserved\t\\N",
    "chr1\t300\trs3\tG\tGA\t0/0\thomozygous_ref\t40\t50\tu1\thigh\tobserved\t\\N",
    "chr2\t50\trs4\tT\tC\t./1\tmissing\t\\N\t\\N\tu1\thigh\tobserved\t\\N",
    "chrY\t70\trs5\tA\tC\t1\themizygous\t8\t20\tu1\thigh\tobserved\t\\N",
]


def _lines(root: Path) -> list[str]:
    bundle = G.load_bundle(root)
    out = []
    for batch in G.iter_copy_lines(bundle, "u1"):
        out.extend(batch)
    return sorted(out, key=lambda l: (l.split("\t")[0], int(l.split("\t")[1])))


# ------------------------------------------------------------------ tests --

TMP = Path(tempfile.mkdtemp(prefix="genome_bundle_test_"))
BUNDLE = make_bundle(TMP / "sample.genome")


def test_genotype_fields():
    assert G.genotype_fields([0, 1]) == ("0/1", "heterozygous")
    assert G.genotype_fields([0, 1], phased=True) == ("0|1", "heterozygous")
    assert G.genotype_fields([1, 0], phased=True) == ("1|0", "heterozygous")
    assert G.genotype_fields([1, 1]) == ("1/1", "homozygous_alt")
    assert G.genotype_fields([1, 1], phased=True) == ("1|1", "homozygous_alt")
    assert G.genotype_fields([0, 0]) == ("0/0", "homozygous_ref")
    assert G.genotype_fields([0, 0], phased=True) == ("0|0", "homozygous_ref")
    assert G.genotype_fields([1]) == ("1", "hemizygous"), "haploid alt (spec §1)"
    assert G.genotype_fields([1], phased=True) == ("1", "hemizygous"), "haploid ignores phased"
    assert G.genotype_fields([0]) == ("0", "homozygous_ref"), "haploid ref"
    assert G.genotype_fields([None, 1]) == ("./1", "missing")
    assert G.genotype_fields([None, 1], phased=True) == ("./1", "missing"), "missing stays unphased"
    assert G.genotype_fields([-1, -1]) == ("./.", "missing")
    assert G.genotype_fields([-1, -1], phased=True) == ("./.", "missing")
    assert G.genotype_fields([]) == ("./.", "missing")
    assert G.genotype_fields([1, 2]) == ("1/2", "heterozygous"), "two alts is still het"
    assert G.genotype_fields([1, 2], phased=True) == ("1|2", "heterozygous")


def test_copy_lines_match_the_vcf_loader_shape():
    assert _lines(BUNDLE) == EXPECTED_LINES, _lines(BUNDLE)


def test_open_directory():
    opened = G.open_bundle(BUNDLE)
    assert opened.root == BUNDLE and opened.scratch is None


def test_open_tar_gz_with_wrapping_folder():
    archive = TMP / "sample.genome.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(BUNDLE, arcname="sample.genome")
    opened = G.open_bundle(archive, scratch_parent=TMP)
    try:
        assert opened.root.name == "sample.genome"
        assert (opened.root / "manifest.json").is_file()
        assert _lines(opened.root) == EXPECTED_LINES
    finally:
        opened.cleanup()
    assert not opened.scratch.exists(), "cleanup removes the extraction"


def test_open_tar_named_dot_genome_is_sniffed_not_trusted():
    archive = TMP / "flat.genome"
    with tarfile.open(archive, "w") as tar:
        for p in BUNDLE.rglob("*"):
            tar.add(p, arcname=str(p.relative_to(BUNDLE)), recursive=False)
    opened = G.open_bundle(archive, scratch_parent=TMP)
    try:
        assert opened.root == opened.scratch, "manifest at the top means the scratch dir is the root"
        assert G.load_bundle(opened.root).schema_version == "1.1.0"
    finally:
        opened.cleanup()


def test_open_zip():
    archive = TMP / "sample.genome.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for p in BUNDLE.rglob("*"):
            if p.is_file():
                zf.write(p, f"sample.genome/{p.relative_to(BUNDLE)}")
    opened = G.open_bundle(archive, scratch_parent=TMP)
    try:
        assert _lines(opened.root) == EXPECTED_LINES
    finally:
        opened.cleanup()


def test_tar_member_escaping_the_folder_is_refused():
    archive = TMP / "evil.tar"
    with tarfile.open(archive, "w") as tar:
        info = tarfile.TarInfo("../escape.txt")
        data = b"x"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    try:
        G.open_bundle(archive, scratch_parent=TMP)
    except G.BundleError:
        pass
    else:
        raise AssertionError("a tar member with .. must be refused")
    assert not (TMP / "escape.txt").exists()


def test_zip_member_escaping_the_folder_is_refused():
    archive = TMP / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../escape.txt", "x")
    try:
        G.open_bundle(archive, scratch_parent=TMP)
    except G.BundleError:
        pass
    else:
        raise AssertionError("a zip member with .. must be refused")


def test_not_an_archive_is_refused():
    junk = TMP / "junk.genome"
    junk.write_bytes(b"not a bundle")
    try:
        G.open_bundle(junk, scratch_parent=TMP)
    except G.BundleError as e:
        assert "tar" in str(e)
    else:
        raise AssertionError("junk must be refused")


def test_wrong_build_is_refused_before_anything_is_touched():
    root = make_bundle(TMP / "hg19.genome", build="GRCh37")
    try:
        G.load_bundle(root)
    except G.BundleError as e:
        assert "GRCh37" in str(e) and "GRCh38" in str(e)
    else:
        raise AssertionError("GRCh37 must be refused")


def test_wrong_major_version_is_refused():
    root = make_bundle(TMP / "v2.genome", version="2.0.0")
    try:
        G.load_bundle(root)
    except G.BundleError as e:
        assert "2.0.0" in str(e)
    else:
        raise AssertionError("2.x must be refused")


def test_hash_mismatch_is_refused_and_can_be_skipped():
    root = make_bundle(TMP / "trunc.genome")
    part = next((root / "variants.parquet").rglob("*.parquet"))
    part.write_bytes(part.read_bytes()[:-10])
    try:
        G.load_bundle(root)
    except G.BundleError as e:
        assert "variants.parquet" in str(e) and "hash" in str(e)
    else:
        raise AssertionError("a truncated partition must be refused")
    assert G.load_bundle(root, verify_hashes=False).schema_version == "1.1.0"


def test_directory_hashed_differently_but_intact_is_a_warning():
    """Genome Computer's staging bundles hash directories by a rule the spec
    doesn't state. Intact contents with a different directory hash import,
    with a warning; a damaged file inside still refuses (test above)."""
    import json as _json
    root = make_bundle(TMP / "otherhash.genome")
    m = _json.loads((root / "manifest.json").read_text())
    m["files"]["variants.parquet"]["sha256"] = "0" * 64
    (root / "manifest.json").write_text(_json.dumps(m))
    b = G.load_bundle(root)
    assert any("variants.parquet" in w and "directory hash" in w for w in b.warnings), b.warnings


def test_a_plain_file_hash_mismatch_is_still_fatal():
    import json as _json
    root = make_bundle(TMP / "filehash.genome")
    m = _json.loads((root / "manifest.json").read_text())
    m["files"]["findings.json"]["sha256"] = "0" * 64
    (root / "manifest.json").write_text(_json.dumps(m))
    try:
        G.load_bundle(root)
    except G.BundleError as e:
        assert "findings.json" in str(e)
    else:
        raise AssertionError("a plain file whose hash differs must be refused")


def test_missing_manifest_file_is_refused():
    root = make_bundle(TMP / "short.genome")
    (root / "prs.parquet").unlink()
    try:
        G.load_bundle(root)
    except G.BundleError as e:
        assert "prs.parquet" in str(e)
    else:
        raise AssertionError("a listed-but-absent file must be refused")


def test_optional_tables_and_findings_are_read():
    bundle = G.load_bundle(BUNDLE)
    assert bundle.optional_table("pharmacogenomics") is not None
    assert bundle.optional_table("gene_index") is None
    assert bundle.findings()["actionable_findings"] == []
    prs = G._table_rows(bundle.optional_table("prs"))
    assert [r["trait"] for r in prs] == ["BMI", "T2D"]
    assert json.loads(json.dumps(G._jsonable(prs)))[0]["training_date"] == "2024-08-15"


def test_call_quality_columns_are_validated():
    """quality.call_confidence / origin and genotype.allele_balance land in
    variants (HUD-321), and a value outside the spec's set is NULL."""
    root = TMP / "quality.genome"
    part = root / "variants.parquet" / "chrom=chr3"
    part.mkdir(parents=True)
    q = pa.struct([("call_confidence", pa.string()), ("origin", pa.string()), ("dp", pa.int64()), ("gq", pa.int64())])
    g = pa.struct([("gt", pa.list_(pa.int64())), ("phased", pa.bool_()), ("zygosity", pa.string()),
                   ("allele_balance", pa.float64())])
    pq.write_table(pa.table({
        "variant_id": ["chr3:1:A:G", "chr3:2:A:G", "chr3:3:A:G"], "pos": pa.array([1, 2, 3], pa.int64()),
        "ref": ["A"] * 3, "alt": ["G"] * 3, "rsid": [None] * 3,
        "quality": pa.array([{"call_confidence": "LOW", "origin": "imputed", "dp": 7, "gq": 18},
                             {"call_confidence": "certain", "origin": "guessed", "dp": 30, "gq": 60},
                             {"call_confidence": None, "origin": None, "dp": 30, "gq": 60}], q),
        "genotype": pa.array([{"gt": [0, 1], "phased": False, "zygosity": "het", "allele_balance": 0.123456},
                              {"gt": [0, 1], "phased": False, "zygosity": "het", "allele_balance": 1.7},
                              {"gt": [1, 1], "phased": False, "zygosity": "hom_alt", "allele_balance": float("nan")}], g),
    }), part / "part-0.parquet")
    (root / "manifest.json").write_text(json.dumps({"schema_version": "1.1.0", "genome_build": "GRCh38", "files": {}}))
    (root / "source_profile.json").write_text(json.dumps({"detected_input": {"is_gvcf": True}}))
    lines = sorted(l for batch in G.iter_copy_lines(G.load_bundle(root), "7") for l in batch)
    tail = [l.split("\t")[-3:] for l in lines]
    assert tail == [["low", "imputed", "0.1235"], ["\\N", "\\N", "\\N"], ["\\N", "\\N", "\\N"]], tail
    assert all(len(l.split("\t")) == len(G.COPY_COLUMNS) for l in lines)
    assert G.load_bundle(root).source_profile() == {"detected_input": {"is_gvcf": True}}
    assert G.load_bundle(BUNDLE).source_profile() is None


def test_bundle_filenames():
    assert G.is_bundle_filename("alex.genome")
    assert G.is_bundle_filename("alex.genome.tar.gz")
    assert G.is_bundle_filename("SAMPLE.GENOME.ZIP")
    assert G.is_bundle_filename("bundle.tgz")
    assert not G.is_bundle_filename("alex.vcf.gz")
    assert not G.is_bundle_filename("report.pdf")


def test_missing_column_is_refused_before_the_delete():
    """The parquet schema is checked while the user's genome is still in the
    table. It used to be found out by the first batch, after the DELETE."""
    root = make_bundle(TMP / "nopos.genome")
    for part in (root / "variants.parquet").rglob("*.parquet"):
        pq.write_table(pq.read_table(part).drop_columns(["pos"]), part)

    import backend.database as DB
    statements: list[str] = []

    class Cursor:
        def execute(self, sql, params=None):
            statements.append(" ".join(sql.split()))

        def fetchone(self):
            return (True,)

        def copy_from(self, *a, **k):
            statements.append("COPY")

    class Conn:
        def cursor(self):
            return Cursor()

        def commit(self):
            pass

        def rollback(self):
            pass

    DB.get_raw_connection = lambda: Conn()
    DB.return_raw_connection = lambda conn: None
    try:
        G.import_bundle(root, 7, verify_hashes=False, log=lambda m: None)
    except G.BundleError as e:
        assert "pos" in str(e), e
    else:
        raise AssertionError("a bundle with no pos column must be refused")
    assert not any("DELETE" in s for s in statements), statements
    assert "COPY" not in statements

    try:
        G.open_variants_dataset(G.load_bundle(root, verify_hashes=False))
    except G.BundleError:
        pass
    else:
        raise AssertionError("open_variants_dataset must refuse it too")
    assert set(G.open_variants_dataset(G.load_bundle(BUNDLE)).schema.names) >= set(G.REQUIRED_VARIANT_COLUMNS)


def test_variant_indexes_are_idempotent():
    for _, sql in G.VARIANT_INDEXES:
        assert sql.startswith("CREATE INDEX IF NOT EXISTS "), sql


def test_directory_hash_matches_reference_algorithm():
    # Same bytes as reference/reader.py in genome-spec: relpath, NUL, contents,
    # in sorted order. Recomputed by hand here so a refactor can't drift.
    import hashlib
    d = BUNDLE / "variants.parquet"
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(d).as_posix().encode() + b"\0" + p.read_bytes())
    assert G.sha256_of(d) == h.hexdigest()


def _marker_bundle(name: str, which: int | None, n: int = 6, label=True, chrom=lambda c: c,
                   extra37: int = 0) -> G.Bundle:
    """A bundle whose first `n` build markers sit at their GRCh37 (which=0)
    or GRCh38 (which=1) position; which=None carries no marker rows."""
    from backend.services.prs_scoring import _BUILD_MARKERS
    root = make_bundle(TMP / name)
    if which is not None:
        rows = _BUILD_MARKERS[:n]
        # the last `extra37` markers sit at their GRCh37 position instead
        pos = [m[2 + (0 if i >= n - extra37 else which)] for i, m in enumerate(rows)]
        shutil.rmtree(root / "variants.parquet")
        (root / "variants.parquet").mkdir()
        pq.write_table(pa.table({
            "variant_id": [f"{m[1]}:{p}:A:G" for m, p in zip(rows, pos)],
            "chrom": [chrom(m[1]) for m in rows], "pos": pos,
            "ref": ["A"] * len(rows), "alt": ["G"] * len(rows),
            "rsid": pa.array([m[0] if label else None for m in rows], pa.string()),
            "genotype": [{"gt": [0, 1]}] * len(rows),
        }), root / "variants.parquet" / "part-0.parquet")
    return G.load_bundle(root, verify_hashes=False)


def _refusal(bundle) -> str | None:
    try:
        G.verify_build(G.open_variants_dataset(bundle))
    except G.BundleError as e:
        return e.code
    return None


def test_grch38_markers_confirm_the_manifest():
    assert _refusal(_marker_bundle("ok38.genome", 1)) is None


def test_positions_alone_confirm_without_rsids():
    assert _refusal(_marker_bundle("ok38pos.genome", 1, label=False)) is None


def test_grch37_rows_under_a_grch38_manifest_are_wrong_build():
    assert _refusal(_marker_bundle("lie37.genome", 0)) == "wrong_build"
    assert _refusal(_marker_bundle("lie37pos.genome", 0, label=False)) == "wrong_build"


def test_too_few_markers_is_unknown_build():
    assert _refusal(_marker_bundle("few.genome", 1, n=2)) == "unknown_build"
    assert _refusal(_marker_bundle("none.genome", None)) == "unknown_build"


def test_vote_shape_quorum_dissent_and_chrom_names():
    v = G.verify_build(G.open_variants_dataset(_marker_bundle("q3.genome", 1, n=3)))
    assert v["build"] == "GRCh38" and v["votes"] == {"GRCh38": 3, "GRCh37": 0}, v
    # dissent is allowed up to 20% of the votes: 1 in 6 stands, 2 in 6 does not
    v = G.verify_build(G.open_variants_dataset(_marker_bundle("d6.genome", 1, n=6, extra37=1)))
    assert v["votes"] == {"GRCh38": 5, "GRCh37": 1}, v
    assert _refusal(_marker_bundle("d6b.genome", 1, n=6, extra37=2)) == "unknown_build"
    for name, f in (("bare", lambda c: c[3:]), ("upper", lambda c: "CHR" + c[3:])):
        assert _refusal(_marker_bundle(f"{name}.genome", 1, chrom=f)) is None, name
        assert _refusal(_marker_bundle(f"{name}37.genome", 0, chrom=f)) == "wrong_build", name


def test_a_mistyped_pos_column_is_unknown_build():
    b = _marker_bundle("strpos.genome", 1)
    for part in (b.root / "variants.parquet").rglob("*.parquet"):
        t = pq.read_table(part)
        pq.write_table(t.set_column(t.schema.get_field_index("pos"), "pos",
                                    pa.array([str(p) for p in t["pos"].to_pylist()])), part)
    assert _refusal(b) == "unknown_build"


def test_an_all_null_rsid_column_is_read_as_strings():
    """A partition with no rsIDs is written with Arrow's null type (chrM, a
    short chrY). The build check and the COPY lines must read it whichever
    file the dataset takes its schema from (HUD-321, found by its real-schema
    import test after HUD-131)."""
    from backend.services.prs_scoring import _BUILD_MARKERS
    rows = _BUILD_MARKERS[:6]

    def markers(rsids_typed: bool):
        return pa.table({
            "variant_id": [f"{m[1]}:{m[3]}:A:G" for m in rows], "chrom": [m[1] for m in rows],
            "pos": pa.array([m[3] for m in rows], pa.int64()), "ref": ["A"] * 6, "alt": ["G"] * 6,
            "rsid": (pa.array([m[0] for m in rows], pa.string()) if rsids_typed else [None] * 6),
            "genotype": [{"gt": [0, 1]}] * 6})

    nulls = pa.table({"variant_id": ["chrM:100:A:G"], "chrom": ["chrM"], "pos": pa.array([100], pa.int64()),
                      "ref": ["A"], "alt": ["G"], "rsid": [None], "genotype": [{"gt": [1]}]})
    assert pa.types.is_null(nulls.schema.field("rsid").type), "the fixture is the real-world shape"
    for name, first, second in (("nullfirst", nulls, markers(True)), ("strfirst", markers(True), nulls),
                                ("allnull", markers(False), nulls)):
        root = make_bundle(TMP / f"{name}.genome")
        shutil.rmtree(root / "variants.parquet")
        (root / "variants.parquet").mkdir()
        pq.write_table(first, root / "variants.parquet" / "part-0.parquet")
        pq.write_table(second, root / "variants.parquet" / "part-1.parquet")
        bundle = G.load_bundle(root, verify_hashes=False)
        dataset = G.open_variants_dataset(bundle)
        assert pa.types.is_string(dataset.schema.field("rsid").type), name
        assert G.verify_build(dataset)["build"] == "GRCh38", name
        lines = [l for b in G.iter_copy_lines(bundle, "u1", dataset=dataset) for l in b]
        assert len(lines) == 7, (name, len(lines))
        assert any(l.split("\t")[2] == "\\N" for l in lines), name


def test_an_honest_other_build_manifest_is_wrong_build():
    for label, code in (("GRCh37", "wrong_build"), ("hg19", "wrong_build"), ("", "unknown_build"),
                        ("T2T", "unknown_build")):
        try:
            G.load_bundle(make_bundle(TMP / f"m-{label or 'unset'}.genome", build=label))
        except G.BundleError as e:
            assert e.code == code, (label, e.code)
        else:
            raise AssertionError(label)


def _import_with_fake_db(root: Path):
    import backend.database as DB
    statements: list[str] = []

    class Cursor:
        def execute(self, sql, params=None):
            statements.append(" ".join(sql.split()))

        def fetchone(self):
            return (True,)

        def copy_from(self, *a, **k):
            statements.append("COPY")

    class Conn:
        def cursor(self):
            return Cursor()

        def commit(self):
            pass

        def rollback(self):
            pass

    DB.get_raw_connection = lambda: Conn()
    DB.return_raw_connection = lambda conn: None
    try:
        G.import_bundle(root, 7, verify_hashes=False, log=lambda m: None)
    except G.BundleError as e:
        return e, statements
    except Exception as e:  # noqa: BLE001 — past the gate, the fake DB is allowed to give out
        return e, statements
    return None, statements


def test_a_mislabeled_bundle_is_refused_before_the_delete():
    """A GRCh37 genome under a GRCh38 manifest must be found out while the
    person's existing genome is still in the table."""
    for name, which, n, code in (("mis37", 0, 6, "wrong_build"), ("mis-few", 1, 2, "unknown_build")):
        _marker_bundle(f"{name}.genome", which, n=n)
        err, statements = _import_with_fake_db(TMP / f"{name}.genome")
        assert isinstance(err, G.BundleError) and err.code == code, (name, err)
        assert not any("DELETE" in s for s in statements), statements
        assert "COPY" not in statements
    _marker_bundle("ok-import.genome", 1)
    err, _ = _import_with_fake_db(TMP / "ok-import.genome")
    assert not (isinstance(err, G.BundleError) and err.code in ("wrong_build", "unknown_build")), err


def test_other_refusals_keep_the_default_code():
    assert G.BundleError("x").code == "malformed_input"


def test_import_recomputes_haplogroups_with_pgx():
    """HUD-336: haplogroups used to come only from the manual CLI, so a
    second user's Ancestry tab had no deep-ancestry lines. The post-import
    steps run them beside PharmCAT, and a failure in either is non-fatal."""
    import pipeline.genome_tools as GT
    calls = []
    orig = (GT.run_pgx_for_user, GT.run_haplogroups_for_user)
    GT.run_pgx_for_user = lambda uid, log=None, **k: calls.append(("pgx", uid)) or (_ for _ in ()).throw(RuntimeError("boom"))
    GT.run_haplogroups_for_user = lambda uid, log=None, **k: calls.append(("hg", uid)) or {}
    try:
        G.after_variants_loaded("7", None, log=lambda *_: None, insights=False)
    finally:
        GT.run_pgx_for_user, GT.run_haplogroups_for_user = orig
    assert ("pgx", 7) in calls and ("hg", 7) in calls, calls


def test_import_clears_old_haplogroups_and_survives_a_haplogroup_failure():
    """HUD-336: a replaced genome's lineages are deleted before the recompute
    (a file with no chrM/chrY calls must not keep the old ones), and the
    recompute raising neither aborts the import nor skips the clear."""
    import contextlib
    import pipeline.genome_tools as GT
    from backend import database as D
    sql = []

    class Conn:
        def execute(self, q, params=None):
            sql.append((q, params))
        def commit(self):
            pass

    @contextlib.contextmanager
    def fake_ctx():
        yield Conn()

    def boom(uid, log=None, **k):
        sql.append(("hg-run", uid))
        raise RuntimeError("no haplogroups called")

    orig = (GT.run_pgx_for_user, GT.run_haplogroups_for_user, D.get_db_context)
    GT.run_pgx_for_user = lambda uid, log=None, **k: {}
    GT.run_haplogroups_for_user = boom
    D.get_db_context = fake_ctx
    logs = []
    try:
        G.after_variants_loaded("7", None, log=logs.append, insights=False)
    finally:
        GT.run_pgx_for_user, GT.run_haplogroups_for_user, D.get_db_context = orig
    deletes = [x for x in sql if "DELETE FROM user_haplogroups" in str(x[0])]
    assert deletes and deletes[0][1] == ["7"], sql
    assert sql.index(deletes[0]) < sql.index(("hg-run", 7)), "clear must precede the recompute"
    assert any("Haplogroup recompute error" in str(m) for m in logs), logs


def test_iter_copy_lines_preserves_phased_flag():
    root = TMP / "phased.genome"
    part = root / "variants.parquet" / "chrom=chr10"
    part.mkdir(parents=True, exist_ok=True)
    gt_type = pa.struct([("gt", pa.list_(pa.int64())), ("phased", pa.bool_()), ("zygosity", pa.string())])
    tbl = pa.table({
        "variant_id": pa.array(["chr10:100:A:G", "chr10:200:C:T", "chr10:300:G:A", "chr10:400:T:C"], pa.string()),
        "pos": pa.array([100, 200, 300, 400], pa.int64()),
        "ref": pa.array(["A", "C", "G", "T"], pa.string()),
        "alt": pa.array(["G", "T", "A", "C"], pa.string()),
        "rsid": pa.array(["rs1", "rs2", "rs3", "rs4"], pa.string()),
        "genotype": pa.array([
            {"gt": [0, 1], "phased": True, "zygosity": "het"},
            {"gt": [1, 0], "phased": True, "zygosity": "het"},
            {"gt": [0, 1], "phased": False, "zygosity": "het"},
            {"gt": [1, 1], "phased": None, "zygosity": "hom_alt"},
        ], gt_type),
    })
    pq.write_table(tbl, part / "part-0.parquet")
    (root / "manifest.json").write_text(json.dumps({
        "schema_version": "1.1.0", "genome_build": "GRCh38", "files": {},
    }))
    b = G.load_bundle(root, verify_hashes=False)
    gts = [ln.split("\t")[5] for batch in G.iter_copy_lines(b, "7") for ln in batch]
    assert gts == ["0|1", "1|0", "0/1", "1/1"], gts


def test_import_bundle_falls_back_to_parquet_footer_count_when_manifest_rows_null():
    """HUD-512 & HUD-109: when manifest.files['variants.parquet'].rows is null
    or invalid, fall back to Parquet footer row count strictly for upload_jobs
    progress (never written to genome_sources.counts.declared), coarsen large
    counts, and reject negative/overflow/bool values."""
    assert G._valid_row_count(None) is None
    assert G._valid_row_count(True) is None
    assert G._valid_row_count("5000") is None
    assert G._valid_row_count(0) is None
    assert G._valid_row_count(-5) is None
    assert G._valid_row_count(G._MAX_PROGRESS_INT + 1) is None
    assert G._valid_row_count(3) == 3
    assert G._progress_total_for_job(5_112_587) == 5_110_000
    assert G._progress_total_for_job(3) == 3

    def _make_bundle(name: str, rows_meta, n_rows: int) -> Path:
        root = TMP / f"{name}.genome"
        part = root / "variants.parquet" / "chrom=chr10"
        part.mkdir(parents=True, exist_ok=True)
        gt_type = pa.struct([("gt", pa.list_(pa.int64())), ("zygosity", pa.string())])
        tbl = pa.table({
            "variant_id": pa.array([f"chr10:{100 + i}:A:G" for i in range(n_rows)], pa.string()),
            "pos": pa.array([100 + i for i in range(n_rows)], pa.int64()),
            "ref": pa.array(["A"] * n_rows, pa.string()),
            "alt": pa.array(["G"] * n_rows, pa.string()),
            "rsid": pa.array([f"rs{i + 1}" for i in range(n_rows)], pa.string()),
            "genotype": pa.array([{"gt": [0, 1], "zygosity": "het"}] * n_rows, gt_type),
        })
        pq.write_table(tbl, part / "part-0.parquet")
        (root / "manifest.json").write_text(json.dumps({
            "schema_version": "1.1.0",
            "genome_build": "GRCh38",
            "files": {"variants.parquet": {"rows": rows_meta}},
        }))
        return root

    def _run_import(root: Path, *, visible_rows: int = 2, count_boom: bool = False):
        seen_updates = []
        seen_sources = []

        class FakeCur:
            def execute(self, sql, params=()):
                if "UPDATE upload_jobs" in sql:
                    seen_updates.append(list(params))
            def fetchone(self):
                return (42,)

        class FakeRaw:
            def cursor(self):
                return FakeCur()
            def commit(self):
                pass

        from backend import database as D
        from backend.services.genome_store import LoadOutcome
        orig = (G.verify_build, G.load_genome, G.open_variants_dataset, D.get_raw_connection, D.return_raw_connection)

        def fake_load(raw, uid, source, *a, **k):
            seen_sources.append(source)
            return LoadOutcome(source_id=1, primary=True, rows=visible_rows,
                               visible_rows=visible_rows, replaced_kind=None, concordance=None)

        if count_boom:
            real_open = G.open_variants_dataset
            class BoomDS:
                def __init__(self, inner):
                    self._inner = inner
                def count_rows(self):
                    raise RuntimeError("corrupt footer")
                def __getattr__(self, item):
                    return getattr(self._inner, item)
            G.open_variants_dataset = lambda b: BoomDS(real_open(b))

        G.verify_build = lambda ds_arg: {"build": "GRCh38", "votes": {"GRCh38": 10}}
        G.load_genome = fake_load
        D.get_raw_connection = lambda: FakeRaw()
        D.return_raw_connection = lambda c: None
        try:
            res = G.import_bundle(root, "7", filename=root.name, archive_sha256="abc",
                                  job_id="job-1", verify_hashes=False, log=lambda *a: None)
        finally:
            G.verify_build, G.load_genome, G.open_variants_dataset, D.get_raw_connection, D.return_raw_connection = orig
        return res, seen_updates, seen_sources

    # 1. Null manifest rows -> uses footer count (3), distinct from visible_rows (2),
    #    and never writes declared into genome_sources.counts (HUD-109).
    res, updates, sources = _run_import(_make_bundle("null-declared", None, 3), visible_rows=2)
    assert res.variants == 2, res
    assert updates[0] == ["Replacing existing variants...", 0, 3, "job-1"], updates
    assert updates[1] == ["Loaded 2 variants.", 2, 2, "job-1"], updates
    assert "declared" not in sources[0].counts, sources[0].counts

    # 2. Invalid/negative manifest rows -> falls back to footer count (3).
    for label, bad in (("str", "bad"), ("neg", -5), ("bool", True), ("overflow", G._MAX_PROGRESS_INT + 1)):
        _, updates, _ = _run_import(_make_bundle(f"bad-{label}", bad, 3), visible_rows=2)
        assert updates[0] == ["Replacing existing variants...", 0, 3, "job-1"], (label, updates)

    # 3. Valid explicit manifest rows -> preserved (and coarsened if >= 10,000).
    _, updates, sources = _run_import(_make_bundle("explicit", 5_112_587, 3), visible_rows=2)
    assert updates[0] == ["Replacing existing variants...", 0, 5_110_000, "job-1"], updates
    assert "declared" not in sources[0].counts, sources[0].counts

    # 4. 0-row variants.parquet or count_rows() failure -> progress_total stays 0 without crashing.
    _, updates_zero, _ = _run_import(_make_bundle("empty-pq", None, 0), visible_rows=0)
    assert updates_zero[0] == ["Replacing existing variants...", 0, 0, "job-1"], updates_zero
    _, updates_boom, _ = _run_import(_make_bundle("boom-pq", None, 3), visible_rows=2, count_boom=True)
    assert updates_boom[0] == ["Replacing existing variants...", 0, 0, "job-1"], updates_boom


# ----------------------------------------------------------------- runner --

def _run() -> int:
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    try:
        for name, fn in tests:
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
