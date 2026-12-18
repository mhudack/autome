"""pgsc_calc results come from a VCF padded with 0/0 at every absent score
site (fill_homref.py). On a chip genome absent means unassayed, so the
import must refuse rather than store scores built on calls nobody made."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DATABASE_URL", "postgresql://unused/unused")  # imported, never connected

from backend.services import genome_sources, pgsc_import  # noqa: E402


def _with_primary(is_array: bool):
    genome_sources.is_array_primary = lambda conn, uid: is_array


def test_refuses_array_primary():
    _with_primary(True)
    try:
        pgsc_import.import_run(object(), 1, "/nonexistent")
    except ValueError as e:
        assert "genotyping array" in str(e)
    else:
        raise AssertionError("import_run accepted an array genome")


def test_wgs_primary_gets_past_the_guard():
    _with_primary(False)
    try:
        pgsc_import.import_run(object(), 1, "/nonexistent")
    except FileNotFoundError:
        pass  # reached find_batches: the guard let it through


def _run():
    tests = [test_refuses_array_primary, test_wgs_primary_gets_past_the_guard]
    failed = 0
    for fn in tests:
        try:
            fn(); print(f"  ok   {fn.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    _run()
