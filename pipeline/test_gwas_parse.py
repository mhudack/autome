#!/usr/bin/env python3
"""The GWAS Catalog parser: one row per SNP, with that SNP's own risk
allele, the interaction flag, and the effect type and direction read
from the CI text.

Guards the September 2026 audit findings H4 and H5: the importer split
SNPS on `;` but stored the whole unsplit STRONGEST SNP-RISK ALLELE string
on every row (about 3,700 rows credited with the wrong allele), lost the
second SNP of every `rs1 x rs2` interaction, and treated 87% of `or_beta`
values — betas — as odds ratios.

    .venv/bin/python pipeline/test_gwas_parse.py
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import gwas_client as G  # noqa: E402


def _row(**over) -> dict:
    base = {
        'SNPS': 'rs123', 'STRONGEST SNP-RISK ALLELE': 'rs123-A', 'DISEASE/TRAIT': 'Height',
        'MAPPED_TRAIT': '', 'P-VALUE': '1E-8', 'OR or BETA': '0.02', '95% CI (TEXT)': '[0.01-0.03] unit increase',
        'RISK ALLELE FREQUENCY': '0.3', 'REPORTED GENE(S)': 'ABC', 'MAPPED_GENE': '', 'STUDY': 'S',
        'PUBMEDID': '11111', 'INITIAL SAMPLE SIZE': '1000', 'PLATFORM [SNPS PASSING QC]': 'x', 'DATE': '2020-01-01',
    }
    base.update(over)
    return base


def test_cells_split_in_lockstep():
    assert G.split_snp_cell("rs1; rs2") == (["rs1", "rs2"], False)
    assert G.split_snp_cell("rs1 x rs2") == (["rs1", "rs2"], True)
    assert G.split_snp_cell("rs1-A x rs2-G") == (["rs1-A", "rs2-G"], True)
    assert G.split_snp_cell("rs1-A; rs2-?") == (["rs1-A", "rs2-?"], False)
    assert G.split_snp_cell("") == ([], False) and G.split_snp_cell(None) == ([], False)
    assert G.split_snp_cell("rs1") == (["rs1"], False)


def test_per_snp_risk_allele_is_validated_against_the_rsid():
    assert G.risk_allele_for("rs123", "rs123-A") == ("rs123-A", None)
    assert G.risk_allele_for("rs123", "RS123-a") == ("rs123-A", None), "case is normalized"
    assert G.risk_allele_for("rs123", "rs999-A") == (None, "rsid mismatch"), "someone else's allele is not stored"
    assert G.risk_allele_for("rs123", "rs123-?") == (None, None), "the study reported no allele: NULL, no complaint"
    assert G.risk_allele_for("rs123", None) == (None, "missing")
    assert G.risk_allele_for("rs123", "A") == (None, "unparseable")


def test_multi_snp_rows_credit_each_snp_with_its_own_allele():
    stats: Counter = Counter()
    rows = list(G.parse_gwas_row(_row(SNPS="rs1; rs2", **{'STRONGEST SNP-RISK ALLELE': 'rs1-A; rs2-G'}), stats))
    assert [(r['rsid'], r['risk_allele']) for r in rows] == [("rs1", "rs1-A"), ("rs2", "rs2-G")]
    assert all(r['interaction'] is False for r in rows)
    assert not stats
    # Out of step: two SNPs, one allele token. Neither is trusted.
    stats = Counter()
    rows = list(G.parse_gwas_row(_row(SNPS="rs1; rs2", **{'STRONGEST SNP-RISK ALLELE': 'rs1-A'}), stats))
    assert [r['risk_allele'] for r in rows] == [None, None]
    assert stats["allele column out of step"] == 1 and stats["risk allele missing"] == 2
    # In step but naming the wrong rsID on the second position.
    stats = Counter()
    rows = list(G.parse_gwas_row(_row(SNPS="rs1; rs2", **{'STRONGEST SNP-RISK ALLELE': 'rs1-A; rs7-G'}), stats))
    assert [r['risk_allele'] for r in rows] == ["rs1-A", None]
    assert stats["risk allele rsid mismatch"] == 1


def test_interaction_rows_produce_a_row_per_snp_flagged():
    rows = list(G.parse_gwas_row(_row(SNPS="rs1 x rs2", **{'STRONGEST SNP-RISK ALLELE': 'rs1-A x rs2-G'})))
    assert [(r['rsid'], r['risk_allele'], r['interaction']) for r in rows] == [("rs1", "rs1-A", True), ("rs2", "rs2-G", True)]
    assert all(r['study_key'] for r in rows) and rows[0]['study_key'] != rows[1]['study_key']


def test_non_rs_snps_are_skipped_and_counted():
    stats: Counter = Counter()
    rows = list(G.parse_gwas_row(_row(SNPS="chr1:12345; rs5", **{'STRONGEST SNP-RISK ALLELE': 'chr1:12345-A; rs5-T'}), stats))
    assert [r['rsid'] for r in rows] == ["rs5"] and rows[0]['risk_allele'] == "rs5-T"
    assert stats["non-rs snp"] == 1
    assert list(G.parse_gwas_row(_row(SNPS=""))) == []


def test_effect_type_and_direction_from_ci_text():
    assert G.parse_effect("[0.01-0.03] unit increase", 0.02) == ("beta", "increase")
    assert G.parse_effect("[0.2-0.4] SD decrease", 0.3) == ("beta", "decrease")
    assert G.parse_effect("[NR] mg/dL increase", 1.2) == ("beta", "increase")
    assert G.parse_effect("[1.05-1.12]", 1.08) == ("or", "increase"), "a bare range is an odds ratio"
    assert G.parse_effect("[0.80-0.95]", 0.87) == ("or", "decrease"), "below 1 lowers risk"
    assert G.parse_effect("[1.1-1.3] (men)", 1.2) == ("or", "increase"), "a parenthetical note is not a unit"
    assert G.parse_effect("[NR]", None) == ("or", None)
    assert G.parse_effect("[0.02-0.05] z-score", 0.03) == ("beta", None), "a unit with no direction word"
    assert G.parse_effect("", 1.2) == (None, None) and G.parse_effect(None, None) == (None, None)
    assert G.parse_effect("NR", 1.2) == (None, None), "no bracket, no unit: unknown"


def test_beta_unit_is_read_and_normalized():
    assert G.parse_effect_full("[0.032-0.044] unit increase", 0.038) == ("beta", "increase", "unit")
    assert G.parse_effect_full("NR z score increase", 6.8) == ("beta", "increase", "z-score")
    assert G.parse_effect_full("(zscore) increase", 6.7) == ("beta", "increase", "z-score")
    assert G.parse_effect_full("[NR] Z-score decrease", 0.1) == ("beta", "decrease", "z-score")
    assert G.parse_effect_full("[0.2-0.4] SD units decrease", 0.3) == ("beta", "decrease", "SD")
    assert G.parse_effect_full("[NR] mg/dL increase", 1.2) == ("beta", "increase", "mg/dL")
    assert G.parse_effect_full("[0.1-0.3] mm3 increase", 25.0) == ("beta", "increase", "mm3")
    assert G.parse_effect_full("[1.05-1.12]", 1.08) == ("or", "increase", None), "an odds ratio has no unit"
    assert G.parse_effect_full("[0.02-0.05] z-score", 0.03) == ("beta", None, "z-score")
    assert G.parse_effect_full("[0.02-0.05] increase", 0.03) == ("beta", "increase", None), "no unit written"


def test_typed_effect_splits_and_signs():
    assert G.typed_effect(1.08, "or", "increase") == (1.08, None)
    assert G.typed_effect(0.87, "or", "decrease") == (0.87, None)
    assert G.typed_effect(0.038, "beta", "increase") == (None, 0.038)
    assert G.typed_effect(0.038, "beta", "decrease") == (None, -0.038)
    assert G.typed_effect(0.038, "beta", None) == (None, None), "no direction, no sign"
    assert G.typed_effect(6.8, None, None) == (None, None), "untyped stays on or_beta only"
    assert G.typed_effect(None, "or", "increase") == (None, None)


def test_row_carries_typed_effect_and_first_author():
    rows = list(G.parse_gwas_row(_row(**{'OR or BETA': '6.8', '95% CI (TEXT)': 'NR z score increase',
                                         'FIRST AUTHOR': 'Savage JE'})))
    assert rows[0]['beta'] == 6.8 and rows[0]['odds_ratio'] is None
    assert rows[0]['beta_unit'] == 'z-score'
    assert rows[0]['first_author'] == 'Savage JE'
    rows = list(G.parse_gwas_row(_row(**{'OR or BETA': '0.87', '95% CI (TEXT)': '[0.80-0.95]'})))
    assert rows[0]['odds_ratio'] == 0.87 and rows[0]['beta'] is None and rows[0]['beta_unit'] is None
    assert rows[0]['first_author'] is None


def test_row_carries_effect_and_empty_strings_become_null():
    (r,) = G.parse_gwas_row(_row(MAPPED_TRAIT="", MAPPED_GENE=""))
    assert r['effect_type'] == "beta" and r['effect_direction'] == "increase"
    assert r['mapped_trait'] is None and r['mapped_gene'] is None, "COALESCE(mapped_trait, trait) never fired on ''"
    (r,) = G.parse_gwas_row(_row(MAPPED_TRAIT="body height", MAPPED_GENE="ABC - DEF", **{'95% CI (TEXT)': '[1.1-1.2]', 'OR or BETA': '1.15'}))
    assert r['mapped_trait'] == "body height" and r['mapped_gene'] == "ABC - DEF"
    assert r['effect_type'] == "or" and r['effect_direction'] == "increase"
    assert r['ci_95'] == "[1.1-1.2]" and r['or_beta'] == 1.15 and r['p_value'] == 1e-8


def test_study_key_is_stable_and_specific():
    a = G.study_key("11111", "rs123", "Height", "rs123-A")
    assert a == G.study_key("11111", "RS123", "Height", "rs123-a"), "case-insensitive on the parts that vary in case"
    assert a != G.study_key("11111", "rs123", "Height", "rs123-G"), "the allele is part of the key"
    assert a != G.study_key("22222", "rs123", "Height", "rs123-A")
    assert a != G.study_key("11111", "rs123", "Weight", "rs123-A")
    assert len(a) == 16
    assert G.INSERT_COLUMNS[-8:] == ('study_key', 'interaction', 'effect_type', 'effect_direction',
                                     'beta_unit', 'odds_ratio', 'beta', 'first_author')
    for c in G.INSERT_COLUMNS:
        assert c in G.STAGING_DDL, f"{c} is inserted but not in the staging table"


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
