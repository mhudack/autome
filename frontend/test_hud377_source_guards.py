"""HUD-377: source guards for small UI fixes. Oura's daily charts all use the
shared dayAxis (no hand-rolled interval that collides at 375px), the editorial
captions stay cut, the dead Help page stays deleted, and the blood result
response model tolerates a row with no value_text (the column doesn't exist)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "frontend/src"


def test_oura_charts_share_day_axis():
    s = (SRC / "pages/Oura.tsx").read_text()
    assert "Math.floor(chartData.length / 10)" not in s
    assert s.count("{dayAxis(axisStroke, chartData)}") >= 8
    assert "rows.length > 31" in s and "longAxis(axisStroke" in s and "minTickGap={24}" in s


def test_editorial_captions_stay_cut():
    assert "disagreement is the useful part" not in (SRC / "pages/BiologicalAge.tsx").read_text()
    assert "prompt to ask rather than a finding" not in (SRC / "pages/BloodTests.tsx").read_text()


def test_help_page_stays_deleted():
    assert not (SRC / "pages/Help.tsx").exists()


def test_blood_result_model_defaults_value_text():
    sys.path.insert(0, str(ROOT))
    from backend.routers.blood_tests import BloodTestResult
    f = BloodTestResult.model_fields["value_text"]
    assert not f.is_required(), "value_text must default: blood_test_results has no such column"


def _run():
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("  ok  ", name)
            except Exception as e:  # noqa: BLE001
                failed += 1
                print("FAIL", name, repr(e))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
