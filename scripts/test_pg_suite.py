#!/usr/bin/env python3
"""scripts/pg-suite.sh, the ship gate for the Postgres tests (HUD-280).

Runs a copy of the script in a throwaway git repository with a fake docker
first, against fixture tests, so it needs no Docker and no database. Checks
that a failure, a skip, a test that ran nothing, missing Docker and empty
discovery each fail; that a leaked FULLDNA_TEST_SUITE or GIT_DIR doesn't reach
a test; and that what it discovers in this repo is what CI runs.

  python scripts/test_pg_suite.py
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "pg-suite.sh"
# Built, not written out: a file naming the suffix is one pg-suite discovers.
SUFFIX = "_TEST_" + "DATABASE_URL"

FAILS: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f"  {detail!r}"[:600]))
    if not ok:
        FAILS.append(name)


FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$1" in
  info) [ -n "$FAKE_DOCKER_DOWN" ] && exit 1; exit 0 ;;
  port) [ -n "$FAKE_DOCKER_NOPORT" ] && exit 1; printf '%b\n' "${FAKE_DOCKER_PORT_OUT:-127.0.0.1:55001}"; exit 0 ;;
  ps) [ -n "$FAKE_DOCKER_STALE" ] && printf 'oldbox\nnewbox\n'; exit 0 ;;
  inspect) [ -n "$FAKE_DOCKER_STALE" ] || exit 0
    for last; do :; done
    if [ "$last" = oldbox ]; then echo 2020-01-01T00:00:00Z; else date -u +%Y-%m-%dT%H:%M:%SZ; fi; exit 0 ;;
  rm|exec|run|container) exit 0 ;;
esac
exit 0
"""

PASS = 'import os\nassert os.environ.get("A{s}")\nprint("  ok   it ran")\n'
FAIL = 'import os\nassert os.environ.get("B{s}")\nprint("  FAIL nope")\nraise SystemExit(1)\n'
NOISY = ('import os, sys\nos.environ.get("N{s}")\n'
         'print("  WARNING sql_reader: upkeep failed: must be owner of function hh_reader_id")\n'
         'for i in range(30):\n    print("  ok   filler", i)\n'
         'print("  FAIL the real check  detail")\nsys.exit(1)\n')
LOOSE = ('import os, sys\nos.environ.get("L{s}")\nprint("  psycopg2 connect failed: early-hint")\n'
         'for i in range(30):\n    print("  ok   filler", i)\nsys.exit(2)\n')
MANYFAIL = ('import os, sys\nos.environ.get("H{s}")\nprint("  FAIL early-check")\n'
            'for i in range(30):\n    print("  ok   filler", i)\n'
            'for i in range(8):\n    print("  FAIL late-check", i)\n'
            'for i in range(30):\n    print("tail", i)\nsys.exit(1)\n')
SKIPS = 'import os\nos.environ.get("C{s}")\nprint("needs C{s}; run in CI")\n'
SILENT = 'import os\nos.environ.get("D{s}")\n'
CRASH = ('import os, sys\nos.environ.get("G{s}")\nprint("crash-detail-line")\n'
         'for i in range(3):\n    print("noise", i)\nsys.exit(3)\n')
ENV = ('import os, sys\nok = os.environ.get("E{s}", "").startswith("postgresql://") and '
       '"FULLDNA_TEST_SUITE" not in os.environ and "GIT_DIR" not in os.environ and '
       '"unused" in os.environ.get("DATABASE_URL", "")\n'
       'print("  ok   env" if ok else "  FAIL env " + repr(sorted(os.environ)))\nsys.exit(0 if ok else 1)\n')


def run_suite(fixtures: dict[str, str], down: bool = False, extra_env: dict | None = None):
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d) / "repo"
        (repo / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, repo / "scripts" / "pg-suite.sh")
        (repo / "README").write_text("x\n")
        for name, body in fixtures.items():
            p = repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body.format(s=SUFFIX))
        docker = Path(d) / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)
        log = Path(d) / "docker.log"
        clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run(["git", "init", "-q", str(repo)], check=True, env=clean)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=clean)
        env = {**clean, "PG_SUITE_DOCKER": str(docker), "FAKE_DOCKER_LOG": str(log)}
        if down:
            env["FAKE_DOCKER_DOWN"] = "1"
        env.update(extra_env or {})
        p = subprocess.run(["bash", str(repo / "scripts" / "pg-suite.sh")], capture_output=True, text=True,
                           env=env, timeout=120)
        calls = log.read_text() if log.exists() else ""
        return p.returncode, p.stdout + p.stderr, calls


def test_pass_and_fail():
    code, out, calls = run_suite({"backend/test_a.py": PASS, "backend/test_b.py": FAIL})
    check("one failing test: exit 1", code == 1, out)
    code, out2, _ = run_suite({"backend/test_g.py": CRASH})
    check("a failure with no FAIL line shows its exit code and its log's last lines (HUD-351)",
          code == 1 and "(exit 3; last lines:)" in out2 and "crash-detail-line" in out2, out2)
    code, out3, _ = run_suite({"backend/test_h.py": MANYFAIL})
    check("a failing file shows every FAIL line, not only the log's tail (HUD-387)",
          "FAIL early-check" in out3 and "FAIL late-check 7" in out3, out3)
    code, out4, _ = run_suite({"backend/test_n.py": NOISY})
    check("a logged error the test provokes isn't shown as the cause beside a FAIL line (HUD-378)",
          "FAIL the real check" in out4 and "must be owner" not in out4, out4)
    code, out5, _ = run_suite({"backend/test_l.py": LOOSE})
    check("a crash with no FAIL line still shows its early error lines (HUD-378)", "early-hint" in out5, out5)
    check("names the failing file and passes the other",
          "FAIL  backend/test_b.py" in out and "ok    backend/test_a.py" in out, out)
    check("each test got its own container, removed afterwards",
          calls.count("run -d --rm --label fulldna.pg-suite=1") == 2 and sum(1 for l in calls.splitlines() if l.startswith(("rm ", "container rm ")) and " pg-suite-" in l) >= 2,
          calls)
    check("the pinned image", "postgres:16@sha256:" in calls, calls)
    check("bound to loopback only, host port left to Docker (HUD-348)",
          "-p 127.0.0.1::5432" in calls and "-p 0.0.0.0" not in calls, calls)


def test_all_pass():
    code, out, _ = run_suite({"backend/test_a.py": PASS, "x/test_e.py": ENV})
    check("all passing: exit 0", code == 0 and "all 2 Postgres tests passed" in out, out)


def test_env_scrubbed():
    code, out, _ = run_suite({"backend/test_e.py": ENV},
                             extra_env={"FULLDNA_TEST_SUITE": "1", "GIT_DIR": "/nonexistent"})
    check("a leaked FULLDNA_TEST_SUITE or GIT_DIR doesn't reach the test; its URL does", code == 0, out)


PORT = ('import os, sys\nok = os.environ.get("P{s}", "").startswith("postgresql://postgres:pg-suite@127.0.0.1:55001/")\n'
        'print("  ok   port" if ok else "  FAIL port " + os.environ.get("P{s}", ""))\nsys.exit(0 if ok else 1)\n')


def test_docker_assigned_port():
    code, out, calls = run_suite({"backend/test_p.py": PORT})
    check("the test's URL carries the port Docker assigned", code == 0, out)
    check("asked Docker for it", "port pg-suite-" in calls and "5432/tcp" in calls, calls)
    code, out, _ = run_suite({"backend/test_p.py": PORT}, extra_env={"FAKE_DOCKER_NOPORT": "1"})
    check("no port from Docker: a failure that says so", code == 1 and "couldn't read Postgres's host port" in out, out)
    code, out, _ = run_suite({"backend/test_p.py": PORT},
                             extra_env={"FAKE_DOCKER_PORT_OUT": "127.0.0.1:55001\\n[::1]:55002"})
    check("several lines from Docker: the first one's port", code == 0, out)
    code, out, _ = run_suite({"backend/test_p.py": PORT},
                             extra_env={"FAKE_DOCKER_PORT_OUT": "Error: No public port"})
    check("junk from Docker with exit 0: a failure that says so",
          code == 1 and "couldn't read Postgres's host port" in out, out)


# A Docker removal, however it's spelled: docker / $DOCKER / "$DOCKER" /
# ${DOCKER}, then rm or container rm.
RM_CALL = re.compile(r'(?:\bdocker|\$\{?DOCKER\}?|"\$DOCKER")"?\s+(?:container\s+)?rm\b(?P<flags>[^\n]*)')
TAKES_VOLUMES = re.compile(r'(?:^|\s)(?:--volumes\b|-[a-z]*v[a-z]*\b)')


def test_leaves_nothing_on_disk():
    """HUD-380: every cluster's data directory is tmpfs, and every removal
    takes its volumes with it, so runs can't fill the disk."""
    code, out, calls = run_suite({"backend/test_p.py": PORT})
    lines = calls.splitlines()
    runs = [l for l in lines if l.startswith("run ")]
    check("a cluster was started", runs, calls)
    check("every cluster's data directory is tmpfs, capped",
          all("--mount type=tmpfs,destination=/var/lib/postgresql/data,tmpfs-size=4g" in l for l in runs), runs)
    check("no cluster gets a volume",
          not any(re.search(r"(?:^|\s)(?:-v|--volume)\s|type=volume", l) for l in runs), runs)
    rms = [l for l in lines if re.match(r"(?:container )?rm ", l)]
    check("the cluster is removed", rms, calls)
    check("every removal takes its volumes", all(TAKES_VOLUMES.search(l.split(" rm ", 1)[-1] if " rm " in l else l[3:])
                                                 for l in rms), rms)
    src = (ROOT / "scripts/pg-suite.sh").read_text()
    calls_in_src = [m for m in RM_CALL.finditer(src)]
    check("the script removes containers somewhere", len(calls_in_src) >= 2, src)
    check("every removal in the script takes its volumes (-v, -fv or --volumes)",
          all(TAKES_VOLUMES.search(m.group("flags")) for m in calls_in_src),
          [m.group(0) for m in calls_in_src])
    bare = [l for l in src.splitlines()
            if re.search(r"(?<![\w$\-:{/])docker\s+\w", l) and not l.lstrip().startswith("#")]
    check("every docker call goes through $DOCKER, so tests see it", not bare, bare)


def test_stale_sweep_takes_volumes():
    """A run killed by SIGKILL leaves its clusters up; the next run removes
    those over two hours old, with their volumes, and leaves newer ones."""
    code, out, calls = run_suite({"backend/test_p.py": PORT}, extra_env={"FAKE_DOCKER_STALE": "1"})
    lines = calls.splitlines()
    check("the old cluster is removed with its volumes", "rm -f -v oldbox" in lines, calls)
    check("a recent cluster is left alone", not any(l.endswith(" newbox") and l.startswith("rm") for l in lines), calls)


def test_skips_and_silence_fail():
    code, out, _ = run_suite({"backend/test_c.py": SKIPS})
    check("exit 0 with 'needs X' is a failure", code == 1 and "skipped" in out, out)
    code, out, _ = run_suite({"backend/test_d.py": SILENT})
    check("exit 0 with no ok line is a failure", code == 1 and "no \"ok\" line" in out, out)


def test_no_docker_or_no_tests():
    code, out, _ = run_suite({"backend/test_a.py": PASS}, down=True)
    check("no Docker: exit 1", code == 1 and "Docker is not available" in out, out)
    code, out, _ = run_suite({"backend/test_x.py": "print('  ok   not a Postgres test')\n"})
    check("nothing discovered: exit 1", code == 1 and "discovery is broken" in out, out)


def test_discovery_finds_pg_tests():
    files = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--", "test_*.py", "*/test_*.py"],
                           capture_output=True, text=True, check=True).stdout.split()
    found = {f for f in files if SUFFIX in (ROOT / f).read_text(errors="replace")
             and f != "scripts/test_pg_suite.py"}
    check("pg-suite discovers core Postgres tests (rls, bootstrap) and >= 10 files total",
          "backend/services/test_sql_reader_rls.py" in found
          and "backend/test_fresh_database_bootstrap.py" in found
          and len(found) >= 10,
          sorted(found))


def _run() -> int:
    for t in (test_pass_and_fail, test_all_pass, test_env_scrubbed, test_docker_assigned_port, test_leaves_nothing_on_disk, test_stale_sweep_takes_volumes, test_skips_and_silence_fail,
              test_no_docker_or_no_tests, test_discovery_finds_pg_tests):
        print(t.__name__)
        t()
    if FAILS:
        print(f"\n{len(FAILS)} failed: " + ", ".join(FAILS))
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import testprereq
    testprereq.skip_unless(*('GNU timeout', 'GNU date -d'))
    sys.exit(_run())
