#!/usr/bin/env python3
"""Every email address the app shows or sends is on a domain we own.

Ensures shipped code never embeds stray or personal email domains.
request bounced, and whoever registered it for ten dollars would have
received them. So any address in shipped code must be on a domain listed
here, and adding a domain means owning it first.

`python backend/test_contact_domains.py`.
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

OWNED = {"example.com", "example.org", "example.net"}
SCAN = ["frontend/src", "backend", "mcp_server"]
SUFFIXES = {".py", ".ts", ".tsx", ".html", ".txt"}
SKIP_DIRS = {"migrations", "node_modules", "__pycache__", "dist"}
ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")

failures = []


def shipped_files():
    for top in SCAN:
        for path in (ROOT / top).rglob("*"):
            if not path.is_file() or path.suffix not in SUFFIXES:
                continue
            if SKIP_DIRS & set(path.relative_to(ROOT).parts):
                continue
            if path.name.startswith("test_") or ".test." in path.name:
                continue
            yield path


def test_addresses_are_on_owned_domains():
    seen = 0
    for path in shipped_files():
        text = path.read_text(errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            for m in ADDRESS.finditer(line):
                seen += 1
                domain = m.group(1).lower()
                if domain not in OWNED:
                    failures.append(f"{path.relative_to(ROOT)}:{lineno} {m.group(0)}")
    if seen == 0:
        failures.append("scanned no addresses at all; the scan paths are wrong")


def _run():
    test_addresses_are_on_owned_domains()
    if failures:
        print("Addresses on domains we don't own:")
        for f in failures:
            print(f"  FAIL {f}")
        sys.exit(1)
    print("  ok   every address is on an owned domain")


if __name__ == "__main__":
    _run()
