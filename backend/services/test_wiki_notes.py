"""AI notes: dated entries, size caps, title rules.

`python backend/services/test_wiki_notes.py`.
"""

import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import wiki_notes as wn  # noqa: E402

D = date(2026, 10, 8)


def _raises(fn, *a):
    try:
        fn(*a)
    except ValueError:
        return
    raise AssertionError(f"{fn.__name__}{a!r} accepted")


def test_entries_are_dated_us_style_and_appended_in_order():
    s = wn.append_entry("", "First.", D)
    assert s == "**Oct 8, 2026** — First."
    s = wn.append_entry(s, "  Second.\n", date(2026, 10, 9))
    assert s == "**Oct 8, 2026** — First.\n\n**Oct 9, 2026** — Second."


def test_a_date_the_caller_wrote_is_not_doubled():
    for lead in ("Oct 8, 2026: ", "**Oct 8, 2026** — ", "2026-10-08 - ", "October 8 2026 — "):
        assert wn.append_entry("", lead + "Fact.", D) == "**Oct 8, 2026** — Fact.", lead
    assert wn.append_entry("", "8 people joined.", D) == "**Oct 8, 2026** — 8 people joined.", "a number isn't a date"


def test_empty_or_oversized_notes_are_refused():
    _raises(wn.append_entry, "", "   ", D)
    _raises(wn.append_entry, "", "x" * (wn.MAX_ENTRY + 1), D)
    _raises(wn.append_entry, "x" * wn.MAX_NOTES, "one more", D)
    _raises(wn.check_section, "x" * (wn.MAX_NOTES + 1))
    assert wn.check_section("  kept  ") == "kept"


def test_titles():
    assert wn.check_title("  Alpha ") == "Alpha"
    _raises(wn.check_title, "")
    _raises(wn.check_title, "__supp_notes__:3")
    _raises(wn.check_title, "x" * 501)


def test_sections_are_labelled_by_author():
    assert "the user" in wn.SECTION_LABELS["human"] and "Claude" in wn.SECTION_LABELS["ai"]
    assert set(wn.SECTION_LABELS) == {"human"} | wn.AUTHORS


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
