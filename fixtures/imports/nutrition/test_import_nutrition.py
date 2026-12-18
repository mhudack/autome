#!/usr/bin/env python3
"""MyFitnessPal, Cronometer and MacroFactor nutrition import through the
import kit (HUD-27, spec docs/plans/hud-27-nutrition-import.md §6).

    .venv/bin/python fixtures/imports/nutrition/test_import_nutrition.py
    IMPORTKIT_UPDATE=1 …   # write the expected.json goldens, then review them against case.json
    .venv/bin/python scripts/gen_nutrition_fixtures.py   # regenerate the cases

Every case is synthetic and unverified against a real export.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from backend.testing.importkit import ImporterSpec, run_suite  # noqa: E402
from backend.testing.importkit.fuzz import FuzzPolicy  # noqa: E402
from backend.services.imports.nutrition.read import MAX_SHEETS  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nutrition_support as N  # noqa: E402

CODES = ("unsupported_format", "no_nutrition", "no_nutrients", "too_large", "encoding", "not_english",
         "ambiguous_dates", "invalid_rows", "damaged", "forbidden_content", "unknown_member", "timeout")
ZIP_REFUSALS = ("unknown_member", "forbidden_content", "damaged", "too_large", "unsupported_format")

FUZZ = FuzzPolicy(
    csv=True, xlsx=True, xlsx_max_sheets=MAX_SHEETS,
    # N-F1: an MFP zip holds several CSVs (mfp_zip), but zip_two_members is
    # the same table twice, which would count every meal twice: refused as
    # duplicate_table (HUD-117). UTF-16 with a BOM is Excel's "Unicode text"
    # (N-P1); a cp1252 row under a known header decodes; a formula or markup
    # name is stored as text (N-T5 escapes on export).
    want={"zip_two_members": "refuse", "utf16": "tolerate", "latin1": "tolerate",
          "formula_html_cells": "tolerate"},
    codes={**{n: CODES for n in (
        "empty", "bom_only", "binary", "nul_byte", "utf16", "latin1", "long_line", "truncated_gzip", "gzip_bomb",
        "zip_empty", "zip_nine_entries", "zip_count_lies", "zip_decoy_eocd", "zip_truncated",
        "csv_quoted_field_bomb", "csv_record_over_16kb", "wide_csv", "field_over_1kb", "nan_inf_underscore",
        "bidi_zero_width_name", "markdown_image_name", "utf16_bom", "too_many_rows", "xlsx_huge_dimension",
        "mixed_newlines", "bom_then_valid", "formula_html_cells", "unicode_digits")},
           "zip_traversal": ZIP_REFUSALS, "zip_absolute": ZIP_REFUSALS, "zip_symlink": ZIP_REFUSALS,
           "zip_nested": ("forbidden_content", "unknown_member"), "zip_encrypted": ("forbidden_content", "damaged"),
           "zip_bomb": ("too_large", "damaged"), "utf16_no_bom": ("encoding", "unsupported_format"),
           "cp1252_unknown_header": ("encoding",),
           "xlsx_xxe": ("damaged", "forbidden_content"), "xlsx_billion_laughs": ("damaged", "forbidden_content"),
           "xlsx_shared_strings_bomb": ("too_large", "damaged"), "xlsx_vba": ("forbidden_content",),
           "xlsx_external_link": ("forbidden_content",), "xlsx_nested_archive": ("forbidden_content",),
           "xlsx_truncated": ("damaged",),
           # HUD-117: one sheet past the cap names the fix; a row-number gap
           # after the header is refused before it costs seconds per sheet.
           "xlsx_too_many_sheets": ("too_many_sheets",), "zip_two_members": ("duplicate_table",), "xlsx_gap_row": ("damaged",)},
)

SPEC = ImporterSpec(
    domain="nutrition",
    importer=N.IMPORTER,
    reasons=N.REASONS,
    providers=N.providers,
    accepts=("csv", "zip", "xlsx"),
    key={"food_log": ("user_id", "source", "log_date", "source_key")},
    counted=lambda r: r.table == "food_log",
    units=N.UNITS,
    oracle=N.oracle,
    scenario=N.scenario,
    responder=N.responder,
    patches=N.PATCHES,
    volatile={"food_log": {"import_id"}, "nutrition_imports": {"created_at"},
              "nutrition_import_days": {"import_id"}},
    fuzz_seed="mfp_csv_only",
    fuzz_xlsx_seed="mf_food_log",
    fuzz_policy=FUZZ,
    raw_text=True,
    suite_checks=N.SUITE_CHECKS,
)

if __name__ == "__main__":
    sys.exit(run_suite(SPEC))
