"""The schema in database.py is run by splitting on ';'. A semicolon inside
a `--` comment splits the comment, the tail runs as SQL, fails, and aborts
the transaction for every statement after it, in every new process."""
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DATABASE_URL", "postgresql://unused/unused")  # imported, never connected


def test_no_semicolon_in_schema_comments():
    from backend.database import _get_schema
    bad = [line.strip() for line in _get_schema().splitlines()
           if "--" in line and ";" in line.split("--", 1)[1]]
    assert not bad, f"semicolon inside a schema comment: {bad[:3]}"


def test_every_statement_starts_with_sql():
    from backend.database import _get_schema
    starts = re.compile(r"^(CREATE|ALTER|INSERT|DROP|DO|UPDATE|DELETE|COMMENT|GRANT|REVOKE|SELECT|WITH)\b", re.I)
    for stmt in _get_schema().split(";"):
        body = "\n".join(l for l in stmt.splitlines() if not l.strip().startswith("--")).strip()
        if body:
            assert starts.match(body), f"fragment that isn't a statement: {body[:60]!r}"


def _run():
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print(f"  ok   {name}")
            except Exception as e:
                failed += 1; print(f"  FAIL {name}: {e}")
    print(f"{2 - failed}/2 passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    _run()
