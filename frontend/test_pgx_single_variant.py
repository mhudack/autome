#!/usr/bin/env python3
"""The CPIC diplotypes panel (HUD-112), static checks over the source.

  * A called single-variant gene (VKORC1) shows the server's
    `genotype_label` where the phenotype would be, and "Not determined"
    never fires for a row that has one.
  * A positive RYR1/CACNA1S chip call (`confirmation === 'array_unconfirmed'`)
    renders the shared chip-row label (ARRAY_ROW_LABEL, the ClinVar rows'
    wording), not a second copy of it.
  * The type carries the new fields as optional and nullable.

The server side is backend/services/test_pgx_display.py.

`python frontend/test_pgx_single_variant.py`.
"""

import pathlib
import re
import sys

SRC = pathlib.Path(__file__).resolve().parent / "src"
failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name}{': ' + detail if detail else ''}")


# The panel moved to /dna in HUD-367 step 3.
CPIC = SRC / "components" / "genome" / "CpicDiplotypes.tsx"


def _row_src() -> str:
    page = CPIC.read_text()
    start = page.index("function CpicRow(")
    return page[start:]


def test_not_determined_spares_a_genotype():
    row = _row_src()
    m = re.search(r"const notDetermined = ([^\n]+\n[^\n]+)", row)
    check("notDetermined is defined", bool(m))
    if m:
        check("notDetermined requires no genotype label", "!genotypeLabel" in m.group(1), m.group(1))
    check("genotypeLabel reads the server field", "g.genotype_label" in row)
    check("the label renders in the phenotype slot",
          re.search(r"g\.phenotype \? g\.phenotype : genotypeLabel \?", row) is not None)


def test_mh_chip_label_is_the_shared_one():
    row = _row_src()
    check("keys on array_unconfirmed", "g.confirmation === 'array_unconfirmed'" in row)
    check("falls back to ARRAY_ROW_LABEL", "g.confirmation_label || ARRAY_ROW_LABEL" in row)
    check("no second copy of the wording", "not clinically confirmed" not in row)
    page = CPIC.read_text()
    check("imports the shared constant", "import { ARRAY_ROW_LABEL } from '../../hooks/useGenomeSource'" in page)


def test_vkorc1_label_names_both_strands():
    row = _row_src()
    check("VKORC1 title", "\"VKORC1 c.-1639G>A, on the gene's strand; rs9923231 C/T on the genome's + strand\"" in row)
    check("title only on VKORC1", "g.gene === 'VKORC1'" in row)


def test_row_is_one_line_on_a_phone():
    """HUD-367 step 3: gene · diplotype · phenotype in three grid columns
    below `sm`, the phenotype wrapping in the last; from `sm`, the status and
    ref-filled columns before the phenotype (THEME.md "Density")."""
    row = _row_src()
    check("three columns below sm", "grid-cols-[4.5rem_minmax(0,6.5rem)_minmax(0,1fr)]" in row)
    check("five columns from sm", "sm:grid-cols-[6rem_11rem_5rem_9rem_minmax(0,1fr)]" in row)
    m = re.search(r'<span\s+className=\{`col-start-3 row-start-1 sm:col-start-5 ([^`$]*)', row)
    check("phenotype in the third column, the fifth from sm", bool(m))
    if m:
        check("phenotype wraps below sm, truncates from sm", "break-words" in m.group(1) and "sm:truncate" in m.group(1), m.group(1))
    check("marks sit under the phenotype below sm, columns from sm",
          'col-start-3 row-start-2 flex flex-wrap gap-x-2 mt-0.5 sm:mt-0 sm:contents' in row)
    m = re.search(r'<span className="([^"]*)"\s+title=\{g\.diplotype', row)
    check("diplotype span found", bool(m))
    if m:
        cls = m.group(1).split()
        check("diplotype truncates only from sm up", "truncate" not in cls and "sm:truncate" in cls, m.group(1))
        check("diplotype breaks inside its column below sm", "break-words" in cls and "min-w-0" in cls, m.group(1))


def test_type_fields_are_optional():
    types = (SRC / "types" / "index.ts").read_text()
    for field in ("genotype_label?: string | null", "confirmation?: 'array_unconfirmed' | null",
                  "confirmation_label?: string | null"):
        check(f"PharmCatGene has {field}", field in types)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: " + ", ".join(failures))
        sys.exit(1)
    print("\033[32mall passed\033[0m")
