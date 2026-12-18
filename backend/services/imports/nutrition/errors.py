"""The fixed refusal copy (spec §4). Never file content, never `str(e)`.

Each code maps to one contract class, which is what the import kit checks
(`expect.error` in a case.json names the class; `code` is the exact copy).
"""

from __future__ import annotations

from ..contract import ImportError as _ImportError, MalformedInput, TooLarge, UnsupportedFormat

COPY = {
    "unsupported_format": "This file isn't a MyFitnessPal, Cronometer or MacroFactor export.",
    "no_nutrition": "This MyFitnessPal export has no nutrition file. Exercise and measurement files "
                    "aren't imported.",
    "no_nutrients": "This Cronometer food log has no nutrient columns. Export Daily Nutrition and "
                    "upload that file.",
    "too_large": "A nutrition export must be at most 32 MB.",
    "encoding": "This file's text can't be read. Export it again from the app and upload it unedited.",
    "not_english": "This export's column names aren't in English. Switch the app to English, export "
                   "again and upload that file.",
    "ambiguous_dates": "The dates in this file could be month-first or day-first. Export a range that "
                       "includes a day after the 12th.",
    "invalid_rows": "{n} of {m} rows couldn't be read. Nothing was imported.",
    "damaged": "This file is damaged.",
    "forbidden_content": "This file contains macros, links, encryption or nested archives and can't be "
                         "imported.",
    "unknown_member": "This zip contains files that aren't part of a MyFitnessPal export.",
    "too_many_sheets": "This workbook has more than {max_sheets} sheets. Export just the Food Log from "
                       "MacroFactor and upload that file.",
    "duplicate_table": "This file has the same table twice. Export it once and upload that file.",
    "duplicate_food_log": "This file has two Food Logs. Export the Food Log once and upload that file.",
    "duplicate_quick_export": "This file has two Quick Exports. Export the Quick Export once and upload that "
                              "file.",
    "duplicate_mfp_summary": "This zip has two nutrition summaries. Upload each MyFitnessPal export on its own.",
    "duplicate_mfp_diary": "This zip has two food diaries. Upload each MyFitnessPal export on its own.",
    "timeout": "This file took too long to read. Export a shorter date range.",
    "too_large_expanded": "This file is too large to import.",
    "energy_unit": "This file's energy figures look like kilojoules but don't say so. Set the app to "
                   "kcal, export again and upload that file.",
    "vendor_unavailable": "{vendor} imports are turned off for now.",
    "busy": "Another import is still running for this account. Try again when it finishes.",
    "server_busy": "Imports are busy right now. Try again in a few minutes.",
}

# Labels and lines the import screens and food views show (§4). Kept here
# so the copy lives in one module; none of it comments on the figures.
LABELS = {
    "granularity": {"entry": "entries", "meal": "meal totals", "day": "day totals"},
    "row_suffix": {"entry": "", "meal": " · meal total", "day": " · day total"},
    "not_recorded": "Not recorded",
    "reimport_replaces": "Re-importing from {vendor} replaces this day.",
    "conflicts": "{n} days already have food from another source.",
    "already_imported": "Already imported.",
}

CLASS = {
    "unsupported_format": UnsupportedFormat,
    "no_nutrition": UnsupportedFormat,
    "no_nutrients": UnsupportedFormat,
    "not_english": UnsupportedFormat,
    "too_large": TooLarge,
    "too_large_expanded": TooLarge,
    "timeout": TooLarge,
    "energy_unit": MalformedInput,
    "vendor_unavailable": UnsupportedFormat,
    "busy": MalformedInput,
    "server_busy": MalformedInput,
    "encoding": MalformedInput,
    "ambiguous_dates": MalformedInput,
    "invalid_rows": MalformedInput,
    "damaged": MalformedInput,
    "forbidden_content": MalformedInput,
    "unknown_member": MalformedInput,
    "too_many_sheets": UnsupportedFormat,
    "duplicate_table": MalformedInput,
    "duplicate_food_log": MalformedInput,
    "duplicate_quick_export": MalformedInput,
    "duplicate_mfp_summary": MalformedInput,
    "duplicate_mfp_diary": MalformedInput,
}

# Copy keys that are a second sentence for an existing code.
CODE_OF = {"too_large_expanded": "too_large", "duplicate_food_log": "duplicate_table",
           "duplicate_quick_export": "duplicate_table", "duplicate_mfp_summary": "duplicate_table",
           "duplicate_mfp_diary": "duplicate_table"}

# The duplicate_table sentence for the layout that appears twice (HUD-117).
DUPLICATE_COPY_OF = {"macrofactor_food_log": "duplicate_food_log", "macrofactor_quick": "duplicate_quick_export",
                     "mfp_nutrition_summary": "duplicate_mfp_summary", "mfp_food_diary": "duplicate_mfp_diary"}


def duplicate(layout) -> _ImportError:
    """The duplicate_table refusal, worded for the layout that appears twice."""
    return fail(DUPLICATE_COPY_OF.get(layout, "duplicate_table"))

CODES = tuple(k for k in COPY if k not in CODE_OF)

# Shared-container refusal reasons (`container_reason`) → our codes.
_FROM_CONTAINER = {
    "damaged": "damaged", "empty": "unsupported_format", "too_many_entries": "unknown_member",
    "unsafe_path": "forbidden_content", "symlink": "forbidden_content", "encrypted": "forbidden_content",
    "nested": "forbidden_content", "member_count": "unknown_member", "member_depth": "unknown_member",
    "unknown_member": "unknown_member", "raw_too_large": "too_large", "too_large": "too_large_expanded",
    "ratio": "too_large_expanded",
    "timeout": "timeout", "encoding": "encoding",
}


def fail(code: str, **counts) -> _ImportError:
    """The refusal for `code`, with its counts filled in."""
    msg = COPY[code].format(**counts) if counts else COPY[code]
    # One code, two sentences: the 32 MB line is for the upload's own size;
    # a file that expands past the caps once read gets the plain one (S5).
    return CLASS[code](msg, code=CODE_OF.get(code, code))


def from_container(e: Exception) -> _ImportError:
    """A shared-container refusal, re-raised with our copy."""
    reason = getattr(e, "container_reason", None)
    return fail(_FROM_CONTAINER.get(reason, "damaged"))
