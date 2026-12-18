#!/usr/bin/env python3
"""HUD-297: the mood questionnaires carry plain-English names in the UI.

The clinical abbreviations may appear only in the subtitles and the "About
these check-ins" section (both fed by lib/moodChecks.ts) and in identifiers.
No DOM test setup exists here, so this reads the source.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
MOBILE = ROOT.parent / "mobile/src"
ABBREV = re.compile(r"\b(PHQ-?9|GAD-?7|ASRM|SHAPS)\b")
# Identifier-shaped uses (PHQ9Form, useSubmitPHQ9, PHQ9_QUESTIONS) have no
# word boundary after the abbreviation, so \b skips them. What is left is
# prose: allow it only in comments and in the one file that owns the names.
ALLOWED_FILES = {"lib/moodChecks.ts"}


def _user_visible_hits():
    hits = []
    for path in [*SRC.rglob("*.ts*"), *MOBILE.rglob("*.ts*")]:
        rel = path.as_posix().split("/src/", 1)[1]
        if rel in ALLOWED_FILES:
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            code = line.strip()
            if code.startswith(("//", "*", "/*")) or code.startswith("export interface"):
                continue
            if ABBREV.search(re.sub(r"//.*$", "", line)):
                hits.append(f"{rel}:{n}: {code}")
    return hits


def test_no_abbreviation_in_visible_strings():
    assert _user_visible_hits() == []


def test_checks_defined_once_with_names_and_subtitles():
    src = (SRC / "lib/moodChecks.ts").read_text()
    for name in ("Low mood check", "Anxiety check", "High mood & energy check", "Enjoyment check"):
        assert f"name: '{name}'" in src, name
    for abbr in ("PHQ-9", "GAD-7", "ASRM", "SHAPS"):
        assert f"based on the {abbr}'" in src, abbr


def test_mood_page_has_about_section_and_no_todays_page():
    mood = (SRC / "pages/Mood.tsx").read_text()
    assert "About these check-ins" in mood
    assert "<AboutCheckIns />" in mood
    assert mood.index("Assessments") < mood.index("<AboutCheckIns />"), "AboutCheckIns should sit below Assessments"
    for p in [*SRC.rglob("*.ts*"), *MOBILE.rglob("*.ts*")]:
        text = p.read_text()
        assert "Today's page" not in text and "Today’s page" not in text, p


def _run():
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except AssertionError as e:
                failures += 1
                print(f"FAIL {name}: {e}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
