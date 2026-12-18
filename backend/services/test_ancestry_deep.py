#!/usr/bin/env python3
"""Unit tests for Deep Ancestry (26-pop regional affinity, archaic introgression
loci, evolutionary adaptations, site_calls depth/quality gating, APOE exclusion,
and /api/genome/ancestry shape).

    .venv/bin/python backend/services/test_ancestry_deep.py
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))

from backend.services import ancestry_deep as D  # noqa: E402
from backend.services import site_calls as SC  # noqa: E402
from backend.services.apoe_rsids import FALLBACK_RSIDS as APOE_FALLBACK_RSIDS  # noqa: E402
from backend.services.disclosure import APOE_RSIDS, FAIL_CLOSED_WINDOW  # noqa: E402

EXPECTED_26_POPS = {
    "GBR", "CEU", "FIN", "IBS", "TSI",
    "ASW", "ACB", "ESN", "GWD", "LWK", "MSL", "YRI",
    "CDX", "CHB", "CHS", "JPT", "KHV",
    "BEB", "GIH", "ITU", "PJL", "STU",
    "CLM", "MXL", "PEL", "PUR",
}


def _make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE variants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            rsid TEXT,
            ref TEXT NOT NULL,
            alt TEXT NOT NULL,
            genotype TEXT NOT NULL,
            zygosity TEXT,
            depth INTEGER,
            genotype_quality INTEGER,
            call_confidence TEXT,
            call_origin TEXT,
            allele_balance REAL,
            strand_ambiguous INTEGER DEFAULT 0,
            no_call_reason TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE user_locus_depth (
            user_id TEXT NOT NULL,
            chrom TEXT NOT NULL,
            pos INTEGER NOT NULL,
            depth INTEGER,
            call_status TEXT,
            gq INTEGER,
            filter TEXT,
            source TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE user_callable_blocks (
            user_id TEXT NOT NULL,
            chrom TEXT NOT NULL,
            start_pos INTEGER NOT NULL,
            end_pos INTEGER NOT NULL,
            min_depth INTEGER,
            call_status TEXT,
            gq INTEGER,
            filter TEXT,
            source TEXT
        )
    """)
    return conn


def _insert_variant(
    conn,
    user_id: str,
    chrom: str,
    pos: int,
    rsid: str,
    ref: str,
    alt: str,
    genotype: str,
    zygosity: str = "heterozygous",
    *,
    depth: int | None = 35,
    gq: int | None = 99,
    call_confidence: str | None = None,
    call_origin: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO variants (user_id, chrom, pos, rsid, ref, alt, genotype, zygosity, "
        "depth, genotype_quality, call_confidence, call_origin) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [user_id, chrom, pos, rsid, ref, alt, genotype, zygosity, depth, gq, call_confidence, call_origin],
    )


def _insert_callable_block(
    conn,
    user_id: str,
    chrom: str,
    start_pos: int,
    end_pos: int,
    *,
    min_depth: int = 30,
    call_status: str = "hom_ref",
    gq: int = 40,
) -> None:
    conn.execute(
        "INSERT INTO user_callable_blocks (user_id, chrom, start_pos, end_pos, min_depth, call_status, gq, filter, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'PASS', 'gvcf')",
        [user_id, chrom, start_pos, end_pos, min_depth, call_status, gq],
    )


def _insert_locus_depth(
    conn,
    user_id: str,
    chrom: str,
    pos: int,
    depth: int,
    *,
    call_status: str | None = None,
    gq: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO user_locus_depth (user_id, chrom, pos, depth, call_status, gq, filter, source) "
        "VALUES (?, ?, ?, ?, ?, ?, NULL, 'reads')",
        [user_id, chrom, pos, depth, call_status, gq],
    )


def _cover_all_panel_loci_with_blocks(conn, user_id: str) -> None:
    """Seed PASS hom_ref callable blocks covering every archaic + evolutionary locus."""
    for panel in (D.load_archaic_panel(), D.load_evolutionary_panel()):
        for m in (panel or {}).get("markers") or []:
            p = int(m["pos"])
            _insert_callable_block(conn, user_id, m["chrom"], p - 50, p + 50)


# ── 1. Data integrity & empirical 26-pop centroid fidelity ───────────────────

def test_26pop_centroids_complete_and_faithful_to_ancestry_panel():
    sub = D.load_subpop_centroids()
    assert sub is not None, "subpop_centroids.json missing"
    pops = sub["populations"]
    assert set(pops.keys()) == EXPECTED_26_POPS, f"pop mismatch: {set(pops) ^ EXPECTED_26_POPS}"
    assert sub["k"] == 10
    assert sub["n_markers"] == 887
    assert sum(p["n"] for p in pops.values()) == 3202
    assert sub["superpop_verification_max_abs_diff"] < 0.005

    with open(REPO / "backend/data/prs_reference/ancestry_panel.json") as f:
        panel = json.load(f)

    # Weighted average of regional centroids within each superpopulation must
    # reproduce ancestry_panel.json's stored superpopulation centroids.
    for sp, expected_c in panel["centroids"].items():
        members = [p for p in pops.values() if p["superpopulation"] == sp]
        total_n = sum(p["n"] for p in members)
        for j in range(10):
            weighted = sum(p["n"] * p["centroid"][j] for p in members) / total_n
            diff = abs(weighted - expected_c[j])
            assert diff < 0.005, f"{sp} PC{j+1} mismatch: weighted={weighted} vs stored={expected_c[j]}"


def test_marker_panels_grch38_integrity_and_zero_apoe_overlap():
    archaic = D.load_archaic_panel()
    evo = D.load_evolutionary_panel()
    assert archaic is not None and len(archaic["markers"]) >= 15
    assert evo is not None and len(evo["markers"]) >= 10

    hidden_pos: set[tuple[str, int]] = set()
    hidden_rsids = {r.lower() for r in (*APOE_RSIDS, *APOE_FALLBACK_RSIDS)}
    hidden_path = REPO / "backend/data/apoe/hidden_positions.tsv"
    with open(hidden_path) as f:
        for line in f:
            if line.startswith("#") or line.startswith("chrom"):
                continue
            cols = line.strip().split("\t")
            if len(cols) >= 6:
                hidden_pos.add((cols[0], int(cols[1])))
                if cols[5] and cols[5] != ".":
                    hidden_rsids.add(cols[5].lower())

    valid_chroms = {f"chr{i}" for i in range(1, 23)}
    acgt = set("ACGT")

    seen_archaic: set[str] = set()
    lineages: set[str] = set()
    for m in archaic["markers"]:
        assert m["rsid"].startswith("rs") and m["rsid"] not in seen_archaic
        seen_archaic.add(m["rsid"])
        assert m["chrom"] in valid_chroms, m
        assert isinstance(m["pos"], int) and m["pos"] > 0, m
        assert m["ref"] in acgt and m["alt"] in acgt and m["ref"] != m["alt"], m
        assert m["archaic_allele"] in (m["ref"], m["alt"]), m
        assert m["lineage"] in ("Neanderthal", "Denisovan"), m
        lineages.add(m["lineage"])
        assert m.get("gene") and m.get("trait_story") and m.get("citation"), m
        if m["rsid"] == "rs117888248":
            assert m["pmid"] is None and "bioRxiv" in m["citation"], m
        else:
            assert isinstance(m["pmid"], str) and m["pmid"].isdigit(), m
        # APOE exclusion
        assert m["rsid"].lower() not in hidden_rsids, f"APOE rsid leaked: {m['rsid']}"
        assert (m["chrom"], m["pos"]) not in hidden_pos, f"APOE pos leaked: {m}"
        assert not (m["chrom"] == "chr19" and FAIL_CLOSED_WINDOW[0] <= m["pos"] <= FAIL_CLOSED_WINDOW[1])
    assert lineages == {"Neanderthal", "Denisovan"}

    seen_evo: set[str] = set()
    for m in evo["markers"]:
        assert m["rsid"].startswith("rs") and m["rsid"] not in seen_evo
        seen_evo.add(m["rsid"])
        assert m["chrom"] in valid_chroms, m
        assert isinstance(m["pos"], int) and m["pos"] > 0, m
        assert m["ref"] in acgt and m["alt"] in acgt and m["ref"] != m["alt"], m
        assert m["derived_allele"] in (m["ref"], m["alt"]), m
        assert set(m["genotype_interpretations"].keys()) == {"0", "1", "2"}, m
        assert m.get("gene") and m.get("era") and m.get("story") and m.get("citation"), m
        assert isinstance(m["pmid"], str) and m["pmid"].isdigit(), m
        # APOE exclusion
        assert m["rsid"].lower() not in hidden_rsids, f"APOE rsid leaked: {m['rsid']}"
        assert (m["chrom"], m["pos"]) not in hidden_pos, f"APOE pos leaked: {m}"
        assert not (m["chrom"] == "chr19" and FAIL_CLOSED_WINDOW[0] <= m["pos"] <= FAIL_CLOSED_WINDOW[1])


def test_defensive_apoe_guard_and_chrom_case_normalization():
    assert D._chrom_norm("CHR19") == "chr19"
    assert D._chrom_norm("Chr2") == "chr2"
    assert D._chrom_norm("12") == "chr12"
    assert D._chrom_norm("x") == "chrX"
    for bad in (
        {"rsid": "rs429358", "chrom": "chr19", "pos": 44908684},
        {"rsid": "rs7412", "chrom": "CHR19", "pos": 44908822},
        {"rsid": "rs999999999", "chrom": "CHR19", "pos": 44900000},
        {"rsid": "rs4420638", "chrom": "chr1", "pos": 12345},
    ):
        raised = False
        try:
            D._validate_markers_no_apoe([bad], "test")
        except ValueError:
            raised = True
        assert raised, f"APOE guard failed to reject {bad}"


# ── 2. 26-population distance ranking & regional zoom ───────────────────────

def test_regional_affinity_exact_centroid_ranks_first_and_builds_zoom():
    sub = D.load_subpop_centroids()
    assert sub is not None
    for code, expected_sp in (("GBR", "EUR"), ("JPT", "EAS"), ("YRI", "AFR"), ("PEL", "AMR"), ("GIH", "SAS")):
        vec = sub["populations"][code]["centroid"]
        res = D.compute_regional_affinity(vec, matched_superpopulation=expected_sp)
        assert res is not None and res["available"] is True
        assert res["n_populations"] == 26
        assert res["pcs_used"] == 10
        nearest = res["nearest_populations"]
        assert len(nearest) == 6
        assert nearest[0]["code"] == code
        assert nearest[0]["distance"] == 0.0
        dists = [p["distance"] for p in nearest]
        assert dists == sorted(dists), dists
        zoom = res["regional_zoom"]
        assert zoom is not None
        assert zoom["superpopulation"] == expected_sp
        expected_members = {c for c, p in sub["populations"].items() if p["superpopulation"] == expected_sp}
        assert {p["code"] for p in zoom["populations"]} == expected_members
        assert len(zoom["axes"]) == 2 and zoom["axes"][0] != zoom["axes"][1]
        assert zoom["axis_labels"] == [f"PC{zoom['axes'][0]}", f"PC{zoom['axes'][1]}"]
        note_l = res["framing_note"].lower()
        assert "not percentages" in note_l and "overlap" in note_l


# ── 3. site_calls depth & quality gating (WGS without depth, WGS with blocks, array) ──

def test_wgs_without_depth_never_asserts_homref_on_ref_is_target_loci():
    """On WGS without depth/callable-block evidence, absent rows at OAS1, TLR1,
    SLC24A5, ADH1B, and FADS1 MUST return not_determined — NEVER 2 copies!"""
    conn = _make_db()
    uid = "user-wgs-nodepth"

    # Empty genome / no depth rows and no callable blocks; patch SQLite-incompatible
    # PERCENTILE_CONT neighborhood helper so site_calls runs end-to-end.
    with patch.object(SC, "neighborhoods", return_value={}):
        arch = D.score_archaic_markers(conn, uid, absent_as_homref=True)
        evo = D.score_evolutionary_adaptations(conn, uid, absent_as_homref=True)

    assert arch is not None
    assert arch["total_tested_loci"] == 0
    assert arch["carried_loci"] == 0
    assert arch["archaic_allele_copies"] == 0
    arch_by_rs = {m["rsid"]: m for m in arch["markers"]}
    for ref_archaic in ("rs1156361", "rs10008492"):
        assert arch_by_rs[ref_archaic]["status"] == "not_determined", arch_by_rs[ref_archaic]
        assert arch_by_rs[ref_archaic]["copies"] is None
        assert "no depth" in arch_by_rs[ref_archaic]["copy_label"].lower()

    assert evo is not None
    assert evo["total_tested_loci"] == 0
    assert evo["derived_loci_carried"] == 0
    evo_by_rs = {m["rsid"]: m for m in evo["markers"]}
    for ref_derived in ("rs1426654", "rs1229984", "rs174546", "rs713598"):
        assert evo_by_rs[ref_derived]["status"] == "not_determined", evo_by_rs[ref_derived]
        assert evo_by_rs[ref_derived]["copies"] is None


def test_wgs_depth_backed_homref_and_quality_gating():
    conn = _make_db()
    uid = "user-wgs-backed"
    other_uid = "user-other"

    # Depth-backed callable blocks cover all panel loci
    _cover_all_panel_loci_with_blocks(conn, uid)

    # OAS1 rs1156361 (ref=T, alt=C, archaic=T): absent + PASS callable block -> 2 archaic copies!
    # TLR1 rs10008492 (ref=C, alt=T, archaic=C): called 1/1 at DP=35, GQ=99 -> 0 archaic copies!
    _insert_variant(conn, uid, "chr4", 38764099, "rs10008492", "C", "T", "1/1", "homozygous_alt", depth=35, gq=99)
    # BNC2 rs12350739 (ref=G, alt=A, archaic=A): called 0/1 at DP=30, GQ=99 -> 1 archaic copy!
    _insert_variant(conn, uid, "chr9", 16885019, "rs12350739", "G", "A", "0/1", "heterozygous", depth=30, gq=99)
    # TBX15/WARS2 rs2298080 (Denisovan, ref=G, alt=A, archaic=A): called 1|1 -> 2 archaic copies!
    _insert_variant(conn, uid, "chr1", 119027472, "rs2298080", "G", "A", "1|1", "homozygous_alt", depth=40, gq=99)
    # LZTFL1 rs10490770: low-depth DP=12 (<20) MUST be gated out as no_call!
    _insert_variant(conn, uid, "chr3", 45823240, "rs10490770", "T", "C", "0/1", "heterozygous", depth=12, gq=99)
    # STAT2 rs2066807: low-GQ GQ=15 (<20, EXCLUDED) MUST be gated out as no_call!
    _insert_variant(conn, uid, "chr12", 56346898, "rs2066807", "C", "G", "0/1", "heterozygous", depth=35, gq=15)
    # ASB1 rs75804782: low_confidence EXCLUDED MUST be gated out as no_call!
    _insert_variant(conn, uid, "chr2", 238407402, "rs75804782", "T", "C", "0/1", "heterozygous",
                    depth=35, gq=99, call_confidence="low")
    # Another user carries EPAS1 rs150877473 (must NOT leak to uid!)
    _insert_variant(conn, other_uid, "chr2", 46360880, "rs150877473", "C", "G", "1/1", "homozygous_alt")

    res = D.score_archaic_markers(conn, uid, absent_as_homref=True)
    assert res is not None and res["available"] is True
    by_rs = {m["rsid"]: m for m in res["markers"]}

    assert by_rs["rs1156361"]["copies"] == 2 and by_rs["rs1156361"]["carried"] is True
    assert by_rs["rs10008492"]["copies"] == 0 and by_rs["rs10008492"]["carried"] is False
    assert by_rs["rs12350739"]["copies"] == 1 and by_rs["rs12350739"]["carried"] is True
    assert by_rs["rs2298080"]["copies"] == 2 and by_rs["rs2298080"]["carried"] is True
    # Quality-gated calls MUST be no_call, never carried
    for gated in ("rs10490770", "rs2066807", "rs75804782"):
        assert by_rs[gated]["status"] == "no_call", by_rs[gated]
        assert by_rs[gated]["copies"] is None and by_rs[gated]["carried"] is False
    # Tenant isolation
    assert by_rs["rs150877473"]["copies"] == 0 and by_rs["rs150877473"]["carried"] is False

    # Totals: 15 tested (18 - 3 quality-gated), 3 carried (rs1156361=2, rs12350739=1, rs2298080=2) = 5 copies
    assert res["total_panel_loci"] == 18
    assert res["total_tested_loci"] == 15
    assert res["carried_loci"] == 3
    assert res["archaic_allele_copies"] == 5

    # Never expose raw VCF genotypes (0/1, 1/1, 0/0) in copy_label
    raw_gt_re = re.compile(r"\b[01][/|][01]\b")
    for m in res["markers"]:
        assert not raw_gt_re.search(m["copy_label"]), m["copy_label"]


def test_wgs_locus_depth_table_backs_homref_when_ge_20():
    conn = _make_db()
    uid = "user-wgs-reads"
    # OAS1 rs1156361 covered at depth 28 -> hom_ref -> 2 copies
    _insert_locus_depth(conn, uid, "chr12", 112938178, 28)
    # TLR1 rs10008492 covered at depth 14 (<20) -> no_call -> NOT hom_ref
    _insert_locus_depth(conn, uid, "chr4", 38764099, 14)

    with patch.object(SC, "neighborhoods", return_value={}):
        res = D.score_archaic_markers(conn, uid, absent_as_homref=True)
    assert res is not None
    by_rs = {m["rsid"]: m for m in res["markers"]}
    assert by_rs["rs1156361"]["status"] == "carried" and by_rs["rs1156361"]["copies"] == 2
    assert by_rs["rs10008492"]["status"] == "no_call" and by_rs["rs10008492"]["copies"] is None
    assert by_rs["rs12350739"]["status"] == "not_determined" and by_rs["rs12350739"]["copies"] is None


def test_array_scoring_marks_absent_sites_not_assayed_and_scores_homref():
    conn = _make_db()
    uid = "user-array-1"
    _insert_variant(conn, uid, "chr12", 112938178, "rs1156361", "T", "C", "0/0", "homozygous_ref", depth=None, gq=None)
    _insert_variant(conn, uid, "chr9", 16885019, "rs12350739", "G", "A", "0/0", "homozygous_ref", depth=None, gq=None)
    _insert_variant(conn, uid, "chr2", 135851076, "rs4988235", "G", "A", "0/1", "heterozygous", depth=None, gq=None)

    arch = D.score_archaic_markers(conn, uid, absent_as_homref=False)
    assert arch is not None
    assert arch["total_tested_loci"] == 2
    assert arch["carried_loci"] == 1
    assert arch["archaic_allele_copies"] == 2
    by_rs = {m["rsid"]: m for m in arch["markers"]}
    assert by_rs["rs1156361"]["copies"] == 2
    assert by_rs["rs12350739"]["copies"] == 0
    assert by_rs["rs10490770"]["status"] == "not_assayed" and by_rs["rs10490770"]["copies"] is None

    evo = D.score_evolutionary_adaptations(conn, uid, absent_as_homref=False)
    assert evo is not None
    assert evo["total_tested_loci"] == 1
    assert evo["derived_loci_carried"] == 1
    evo_by_rs = {m["rsid"]: m for m in evo["markers"]}
    assert evo_by_rs["rs4988235"]["copies"] == 1
    assert "lactase" in (evo_by_rs["rs4988235"]["interpretation"] or "").lower()
    assert evo_by_rs["rs1426654"]["status"] == "not_assayed"


def test_evolutionary_tas2r38_c_derived_orientation_and_strand_flip():
    # Test all three TAS2R38 rs713598 genotypes (ref=C derived non-taster, alt=G ancestral taster)
    for label, gt, zyg, expected_copies, expected_status, expected_substr in (
        ("ancestral G/G taster", "1/1", "homozygous_alt", 0, "ancestral", "taster"),
        ("het C/G taster", "0/1", "heterozygous", 1, "derived", "moderate"),
        ("derived C/C non-taster", None, None, 2, "derived", "non-taster"),
    ):
        conn = _make_db()
        uid = f"user-tas-{expected_copies}"
        _cover_all_panel_loci_with_blocks(conn, uid)
        if gt is not None:
            _insert_variant(conn, uid, "chr7", 141973545, "rs713598", "C", "G", gt, zyg or "heterozygous")
        evo = D.score_evolutionary_adaptations(conn, uid, absent_as_homref=True)
        assert evo is not None
        m = {x["rsid"]: x for x in evo["markers"]}["rs713598"]
        assert m["derived_allele"] == "C"
        assert m["copies"] == expected_copies, f"{label}: got {m}"
        assert m["status"] == expected_status, f"{label}: got {m}"
        assert expected_substr in (m["interpretation"] or "").lower(), f"{label}: {m['interpretation']}"

    # Also verify SLC24A5 ref=derived, ADH1B 1/1 ancestral, and strand-flipped LCT C/T 0/1
    conn = _make_db()
    uid = "user-wgs-evo"
    _cover_all_panel_loci_with_blocks(conn, uid)
    _insert_variant(conn, uid, "chr4", 99318162, "rs1229984", "T", "C", "1/1", "homozygous_alt")
    _insert_variant(conn, uid, "chr2", 135851076, "rs4988235", "C", "T", "0/1", "heterozygous")
    _insert_variant(conn, uid, "chr15", 28120472, "rs12913832", "A", "G", "1/1", "homozygous_alt")

    evo = D.score_evolutionary_adaptations(conn, uid, absent_as_homref=True)
    assert evo is not None
    by_rs = {m["rsid"]: m for m in evo["markers"]}
    assert by_rs["rs1426654"]["copies"] == 2 and by_rs["rs1426654"]["status"] == "derived"
    assert by_rs["rs1229984"]["copies"] == 0 and by_rs["rs1229984"]["status"] == "ancestral"
    assert by_rs["rs4988235"]["copies"] == 1 and by_rs["rs4988235"]["status"] == "derived"
    assert by_rs["rs12913832"]["copies"] == 2 and "blue" in (by_rs["rs12913832"]["interpretation"] or "").lower()


# ── 4. /api/genome/ancestry endpoint shape & backwards compatibility ────────

def test_ancestry_endpoint_payload_shape():
    from backend.routers import genome as genome_router

    conn = _make_db()
    uid = "user-api-1"
    _cover_all_panel_loci_with_blocks(conn, uid)
    _insert_variant(conn, uid, "chr9", 16885019, "rs12350739", "G", "A", "0/1", "heterozygous")
    _insert_variant(conn, uid, "chr15", 28120472, "rs12913832", "A", "G", "1/1", "homozygous_alt")

    sub = D.load_subpop_centroids()
    assert sub is not None
    gbr_pcs = sub["populations"]["GBR"]["centroid"]

    @contextmanager
    def _fake_db():
        yield conn

    fake_infer = {
        "superpopulation": "EUR",
        "margin": 0.62,
        "confidence": 0.62,
        "confident": True,
        "pcs": gbr_pcs[:4],
        "pcs_full": gbr_pcs,
        "markers_resolved": 887,
        "markers_imputed": 0,
        "markers_total": 887,
        "markers_not_assayed": 0,
        "absent_as_homref": True,
    }

    with (
        patch.object(genome_router, "get_db_context", _fake_db),
        patch.object(genome_router, "_genome", return_value={"kind": "wgs"}),
        patch("backend.services.prs_scoring.infer_ancestry", return_value=fake_infer),
    ):
        payload = genome_router.get_ancestry(user=SimpleNamespace(user_id=uid))

    for key in (
        "available", "pcs", "pcs_full", "pcs_used", "assignment_pcs",
        "superpopulation", "confidence", "confident", "centroids",
        "distances", "n_markers", "reference", "genome",
        "markers_resolved", "absent_as_homref",
    ):
        assert key in payload, f"missing legacy key: {key}"
    assert payload["available"] is True
    assert payload["superpopulation"] == "EUR"
    assert len(payload["pcs"]) == 2
    assert len(payload["pcs_full"]) == 10

    reg = payload["regional_affinity"]
    assert reg["available"] is True
    assert reg["nearest_populations"][0]["code"] == "GBR"
    assert reg["regional_zoom"]["superpopulation"] == "EUR"

    arch = payload["archaic_markers"]
    assert arch["available"] is True
    assert arch["total_tested_loci"] == 18
    assert arch["carried_loci"] >= 3  # rs12350739 (1) + depth-backed rs1156361 (2) + rs10008492 (2)

    evo = payload["evolutionary_adaptations"]
    assert evo["available"] is True
    assert evo["total_tested_loci"] == 11
    assert any(m["rsid"] == "rs12913832" and m["copies"] == 2 for m in evo["markers"])


def _run() -> int:
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except Exception as e:  # noqa: BLE001
                failures += 1
                import traceback
                print(f"FAIL {name}: {e}")
                traceback.print_exc()
    return 1 if failures else 0


if __name__ == "__main__":
    os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
    sys.exit(_run())
