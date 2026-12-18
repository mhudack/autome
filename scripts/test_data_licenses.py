#!/usr/bin/env python3
"""Every dataset in the tree has a license entry, and nothing restricted ships (HUD-152).

DATA_LICENSES.md and NOTICE are the inventory. This fails when:

  * either file is missing;
  * a directory under backend/data/ or fixtures/imports/ has no mention in
    DATA_LICENSES.md (a new dataset needs a verdict before it ships);
  * a tracked data file is named for a non-commercial / share-alike source
    (SNPedia, AlphaMissense): those are downloaded into a person's own
    database, never committed;
  * a tracked PGS Catalog scoring file (weights) is in the tree;
  * a genotype fixture input carries neither the SYNTHETIC marker nor a
    provenance license in its case.json.

Run on its own or through scripts/test.sh. Exits non-zero on failure.
"""
import gzip
import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Needs git and a checkout: tracked files are what gets published, so a tree
# without git cannot be audited and fails loudly rather than skipping.
CODE_SUFFIXES = {".py", ".md", ".ts", ".tsx", ".sh", ".toml", ".yml", ".yaml"}
DATA_ROOTS = ("backend/data/", "fixtures/", "pipeline/data/", "pipeline/fixtures/")
RESTRICTED_NAMES = re.compile(r"snpedia|alphamissense|alphagenome|top_weights\.json", re.I)
# A PGS Catalog scoring file starts with these header lines.
SCORING_HEADER = re.compile(rb"^#(pgs_id|weight_type|pgs_name)=|^rsID\tchr_name\tchr_position\teffect_allele", re.M)
RESTRICTED_CONTENT = re.compile(rb"snpedia|alphamissense|alphagenome", re.I)
SYNTHETIC = re.compile(r"SYNTHETIC (FIXTURE|DEMO)", re.I)
OPEN_LICENSES = ("PGS obtained from the Catalog should be cited", "Creative Commons Attribution 4.0 International (CC BY 4.0)", "CC0 1.0")
# Synthetic scoring-file lookalikes used as test inputs; each must say so.
SYNTHETIC_SCORING_DIR = "fixtures/imports/genome_array/_reference/panel_scores/"


def tracked():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return [p for p in out.splitlines() if p]


def _bytes(path):
    """File content, looking inside .gz and .zip."""
    raw = (ROOT / path).read_bytes()
    if path.endswith(".gz"):
        try:
            return gzip.decompress(raw)
        except OSError:
            return raw
    if path.endswith(".zip"):
        z = zipfile.ZipFile(io.BytesIO(raw))
        return b"\n".join(z.read(n) for n in z.namelist())
    return raw


def _table_rows(section_header):
    """Rows of the markdown table after `section_header` in DATA_LICENSES.md as (first cell, last cell)."""
    text = (ROOT / "DATA_LICENSES.md").read_text()
    body = text.split(section_header, 1)[1].split("\n## ", 1)[0]
    rows = []
    for line in body.splitlines():
        if line.startswith("|") and not line.startswith("|---"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            rows.append((cells[0], cells[-1]))
    return rows[1:]  # header row


def test_files_exist_and_notice_names_the_shipped_sources():
    for name in ("NOTICE", "DATA_LICENSES.md"):
        assert (ROOT / name).is_file(), f"{name} is missing"
    notice = (ROOT / "NOTICE").read_text()
    for needed in ("PGS Catalog", "1000 Genomes", "PharmCAT", "snps", "Ensembl"):
        assert needed in notice, f"NOTICE does not mention {needed}"
    assert (ROOT / "fixtures/imports/genome_array/LICENSE.snps").is_file()


def test_every_data_directory_has_a_table_row_with_a_verdict():
    rows = _table_rows("## In the tree")
    assert rows, "no rows in the 'In the tree' table"
    for _, verdict in rows:
        assert verdict.startswith(("ship", "downloader")), f"row has no verdict: {verdict!r}"
    first_cells = " ".join(c for c, _ in rows)
    missing = set()
    for p in tracked():
        parts = p.split("/")
        if p.startswith("backend/data/"):
            key = "/".join(parts[:3]) + ("/" if len(parts) > 3 else "")
        elif p.startswith("pipeline/data/"):
            key = "pipeline/data/"
        elif p.startswith("fixtures/imports/") and len(parts) >= 4:
            key = "/".join(parts[:3]) + "/"
        else:
            continue
        if f"`{key}" not in first_cells:
            missing.add(key)
    assert not missing, f"no table row (path in backticks, with a verdict) in DATA_LICENSES.md for: {sorted(missing)}"


def test_every_table_path_still_exists():
    stale = []
    for cell, _ in _table_rows("## In the tree"):
        for path in re.findall(r"`((?:backend|fixtures|pipeline)/[^`*]+)`", cell):
            if not (ROOT / path.rstrip("/")).exists():
                stale.append(path)
    assert not stale, f"DATA_LICENSES.md names paths that no longer exist: {stale}"


def test_no_restricted_data_is_tracked():
    bad = []
    for p in tracked():
        if Path(p).suffix in CODE_SUFFIXES or not p.startswith(DATA_ROOTS):
            continue
        content = _bytes(p)
        if RESTRICTED_NAMES.search(Path(p).name) or RESTRICTED_CONTENT.search(content):
            bad.append(f"{p}: SNPedia/AlphaMissense data")
        if SCORING_HEADER.search(content):
            head = content[:600].decode("utf-8", "replace")
            if not (p.startswith(SYNTHETIC_SCORING_DIR) and SYNTHETIC.search(head)):
                bad.append(f"{p}: PGS Catalog scoring file")
    assert not bad, f"restricted or scoring data in the tree: {bad}"


def test_no_prs_weights_shipped_in_tree():
    """PGS Catalog scoring weights are downloader-only and must never be tracked in git."""
    tracked_weights = [
        p for p in tracked()
        if p.startswith("backend/data/prs_reference/PGS") and (p.endswith(".json") or p.endswith(".json.gz"))
    ]
    assert not tracked_weights, f"PRS weight artifacts must be downloaded locally, not committed: {tracked_weights}"


def test_scores_with_weights_in_the_tree_have_open_licenses():
    """If any local prs_reference score entries are listed in index.json, each must have an open catalog license."""
    catalog = next((ROOT / "backend/data/pgs_catalog").glob("pgs_catalog_*.json.gz"))
    meta = {s["id"]: s for s in json.loads(gzip.decompress(catalog.read_bytes()))["scores"]}
    index = json.loads((ROOT / "backend/data/prs_reference/index.json").read_text())["scores"]
    bad = []
    for entry in index:
        lic = (meta.get(entry["pgs_id"]) or {}).get("license")
        if not lic or not lic.startswith(OPEN_LICENSES):
            bad.append(f"{entry['pgs_id']}: {str(lic)[:80]}")
    assert not bad, f"scores with weights whose license is not open or is unknown: {bad}"
    files = {p.name.split(".")[0] for p in (ROOT / "backend/data/prs_reference").glob("PGS*.json")}
    assert files <= {e["pgs_id"] for e in index}, f"score files not in index.json: {sorted(files - {e['pgs_id'] for e in index})}"


def test_vcf_fixtures_are_synthetic():
    for name in tracked():
        if name.lower().endswith((".vcf", ".vcf.gz", ".vcf.bgz", ".bcf")):
            assert name in {"pipeline/fixtures/clinvar_decoys.vcf", "pipeline/fixtures/user_decoys.vcf"}, name
            assert b"##source=SYNTHETIC_TEST_FIXTURE" in _bytes(name).splitlines()[:4], name


def test_genotype_fixtures_are_synthetic_or_licensed():
    bad = []
    for p in tracked():
        parts = p.split("/")
        if not p.startswith("fixtures/imports/genome_array/") or len(parts) != 5 or parts[3].startswith("_"):
            continue
        if not Path(p).name.startswith("input"):
            continue
        head = _bytes(p)[:2000].decode("utf-8", "replace")
        comment_lines = [l for l in head.splitlines()[:40] if l.startswith("#")]
        if any(SYNTHETIC.search(l) for l in comment_lines):
            continue
        try:
            prov = json.loads((ROOT / "/".join(parts[:4]) / "case.json").read_text()).get("provenance", {})
        except (OSError, ValueError):
            prov = {}
        if not (prov.get("license") and prov.get("source") and prov.get("sha256")):
            bad.append(p)
    assert not bad, f"fixtures with no synthetic marker line and no recorded license/source/sha256: {bad}"


def test_vendored_snps_inputs_have_provenance():
    for p in tracked():
        if p.startswith("fixtures/imports/genome_array/_vendor/snps/"):
            assert (ROOT / "fixtures/imports/genome_array/LICENSE.snps").is_file()
            return
    raise AssertionError("no vendored snps inputs found; update this test if they were removed")


def _run():
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except Exception as e:  # noqa: BLE001 — a test that cannot run is a failure
                failures += 1
                print(f"FAIL {name}: {e}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
