#!/usr/bin/env python3
"""Every error code POST /api/upload/blood-test sends is one the web client
knows (HUD-28 QA).

uploadFailureText shows the server's `detail` only for a code listed in
UPLOAD_CODE_FALLBACK; any other code gets the generic "This PDF couldn't be
read. Upload the original PDF from your lab's portal." So a code the server
adds without the client hearing of it replaces the right copy with advice
that's wrong: `upload_failed` (a database failure, "Try again in a few
minutes") told the person their PDF was unreadable.

`python frontend/test_blood_upload_codes.py`.
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def server_codes() -> set:
    src = (ROOT / "backend" / "routers" / "upload.py").read_text()
    block = re.search(r"BLOOD_TEST_ERRORS[^=]*=\s*\{(.*?)\n\}", src, re.S).group(1)
    return set(re.findall(r'^\s*"([a-z_]+)":', block, re.M))


def client_codes() -> set:
    src = (ROOT / "frontend" / "src" / "hooks" / "useBloodTests.ts").read_text()
    block = re.search(r"UPLOAD_CODE_FALLBACK[^=]*=\s*\{(.*?)\n\}", src, re.S).group(1)
    return set(re.findall(r"^\s*([a-z_]+):", block, re.M))


def _run():
    server, client = server_codes(), client_codes()
    check("server codes found", len(server) >= 10, server)
    check("every server code is known to the client", server <= client, sorted(server - client))
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
