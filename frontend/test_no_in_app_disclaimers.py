#!/usr/bin/env python3
"""Guard against boilerplate in-app medical/informational disclaimers.

Legal disclaimers live in Terms of Service (and Privacy Policy), not pasted as
footers across briefs, drawers, cards, and modals.

`python3 frontend/test_no_in_app_disclaimers.py`
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
SRC = ROOT / "src"

EXEMPT_FILES = {
    "pages/TermsOfService.tsx",
    "pages/PrivacyPolicy.tsx",
}

BANNED_PATTERNS = [
    re.compile(r"for informational purposes only", re.I),
    re.compile(r"informational reference only", re.I),
    re.compile(r"informational reference from published", re.I),
    re.compile(r"not medical or clinical coaching advice", re.I),
    re.compile(r"not a medical diagnosis", re.I),
    re.compile(r"not a medical assessment", re.I),
    re.compile(r"not clinical diagnoses", re.I),
    re.compile(r"not a clinical forecast", re.I),
    re.compile(r"not a medical lifespan prediction", re.I),
    re.compile(r"it isn't medical advice", re.I),
    re.compile(r"published cpic pharmacogenomic reference only", re.I),
    re.compile(r"they are not a diagnosis", re.I),
]

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def _run() -> int:
    hits: list[str] = []
    for path in sorted(SRC.rglob("*")):
        if not path.is_file() or path.suffix not in {".ts", ".tsx"}:
            continue
        rel = path.relative_to(SRC).as_posix()
        if rel in EXEMPT_FILES:
            continue
        text = path.read_text(encoding="utf-8")
        for idx, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*"):
                continue
            for pat in BANNED_PATTERNS:
                if pat.search(line):
                    hits.append(f"{rel}:{idx}: {stripped[:120]}")
                    break

    check("no boilerplate in-app disclaimers outside Terms/Privacy", not hits, "\n    ".join(hits))

    terms = (SRC / "pages" / "TermsOfService.tsx").read_text(encoding="utf-8")
    check("TermsOfService retains Not Medical Advice section", "Not Medical Advice" in terms)

    genome_map = (SRC / "components" / "genome" / "GenomeMap.tsx").read_text(encoding="utf-8")
    check("GenomeMap does not render data.disclaimer footer", "data?.disclaimer" not in genome_map)

    bio_age = (SRC / "pages" / "BiologicalAge.tsx").read_text(encoding="utf-8")
    check("BiologicalAge does not render data.caveat disclaimer footer", "data.caveat" not in bio_age)

    correlations = (ROOT.parent / "backend" / "services" / "correlations.py").read_text(encoding="utf-8")
    check(
        "correlations.py does not attach boilerplate non-diagnostic caveats to cards",
        "_NON_DIAGNOSTIC_CAVEAT" not in correlations and "not clinical diagnoses" not in correlations,
    )

    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
