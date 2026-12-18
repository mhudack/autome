"""The comparator a one-sided reference range was printed with (HUD-134).
`python pipeline/test_blood_range_comparator.py`. No database."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pipeline.blood_test_parser import range_comparator  # noqa: E402


def test_strict_and_inclusive_ceilings():
    assert range_comparator("< 5.0") == "<"
    assert range_comparator("<5") == "<"
    assert range_comparator("<= 5.0") == "<="
    assert range_comparator("< OR = 18.4") == "<="
    assert range_comparator("≤ 18.4") == "<="


def test_strict_and_inclusive_floors():
    assert range_comparator("> 1.20") == ">"
    assert range_comparator(">= 60") == ">="
    assert range_comparator("> OR = 40") == ">="
    assert range_comparator("≥ 40") == ">="


def test_nothing_to_say():
    for t in (None, "", "130 - 170", "65−99", "Up to 5", "Not Estab.", "."):
        assert range_comparator(t) is None, t


def test_upload_helper_only_for_one_sided():
    os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
    from backend.routers.upload import _printed_range_comparator as f
    assert f({"range_text": "<= 3"}, None, 3.0) == "<="
    assert f({"range_text": "< 3"}, None, 3.0) == "<"
    assert f({"range_text": ">= 60"}, 60.0, None) == ">="
    assert f({"range_text": "1 - 3"}, 1.0, 3.0) is None
    assert f({"range_text": "<= 3"}, None, None) is None
    assert f({"range_text": ">= 3"}, None, 3.0) is None  # text and bounds disagree
    assert f({}, None, 3.0) is None


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t(); print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
