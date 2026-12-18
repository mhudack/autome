"""Long work running in this process that a restart would kill (HUD-305).

A DNA import or insights run is a daemon thread inside uvicorn: a deploy or
a reload ends it mid-way, and the insights are written only at the end, so a
person is left with nothing. /health reports these counts so ship.py can
wait for them to finish before it deploys or reloads.

Counts only, in memory: no query, and nothing about whose work it is.
A detached script (a backfill, a rebuild) survives a reload but not a deploy;
it counts only if it was started through scripts/prod-job.sh, which keeps a
pid file in JOBS_DIR for as long as it runs (HUD-352). A life insights run is
its own detached process (HUD-350): it keeps the same kind of pid file itself,
through register_process.
"""

from __future__ import annotations

import contextlib
import os
import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

KINDS = ("dna_import", "dna_insights")

JOBS_DIR = Path(os.environ.get("PROD_JOBS_DIR", "/data/run/jobs"))

# What a live job's command line contains: the prod-job.sh wrapper, a life
# insights run (backend.services.life_insights --generate), or the standalone
# Imports v2 worker (backend.workers.import_worker).
_JOB_MARKERS = (b"prod-job.sh", b"backend.services.life_insights", b"backend.workers.import_worker")

_lock = threading.Lock()
_counts = {k: 0 for k in KINDS}


@contextlib.contextmanager
def running(kind: str):
    if kind not in _counts:
        raise ValueError(f"unknown background work kind {kind!r}")
    with _lock:
        _counts[kind] += 1
    try:
        yield
    finally:
        with _lock:
            _counts[kind] -= 1


@contextlib.contextmanager
def register_process(name: str, jobs_dir: Path | None = None):
    """Keep a pid file for this process while it runs, so detached_jobs()
    counts it. Best effort: a run must never fail because it couldn't say so."""
    d = jobs_dir if jobs_dir is not None else JOBS_DIR
    f = d / f"{name}.pid"
    try:
        d.mkdir(parents=True, exist_ok=True)
        f.write_text(str(os.getpid()))
    except OSError:
        logger.warning("background_work: could not write %s; this run is not counted", f)
        f = None
    try:
        yield
    finally:
        if f is not None:
            # Only our own: a second run for the same person overwrote it.
            with contextlib.suppress(OSError):
                if f.read_text().strip() == str(os.getpid()):
                    f.unlink()


def snapshot() -> dict[str, int]:
    with _lock:
        return dict(_counts)


def _is_prod_job(pid: int) -> bool:
    """Whether the pid is a prod-job.sh wrapper or a life insights run. A deploy kills the wrapper
    without running its cleanup and leaves the pid file on the volume, and
    pids restart low, so a stale number is soon some unrelated process."""
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
    except FileNotFoundError:
        return not Path("/proc/self").exists()  # no /proc (not Linux): trust kill -0
    except OSError:
        return False
    return any(m in cmd for m in _JOB_MARKERS)


def detached_jobs(jobs_dir: Path | None = None) -> int:
    """How many scripts started with prod-job.sh are still alive. A pid file
    whose process is gone, or is now some other process, is ignored."""
    d = jobs_dir if jobs_dir is not None else JOBS_DIR
    n = 0
    try:
        files = list(d.glob("*.pid"))
    except OSError:
        return 0
    for f in files:
        try:
            pid = int(f.read_text().strip())
            if pid <= 0:
                continue
            os.kill(pid, 0)
            if not _is_prod_job(pid):
                continue
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        except (OSError, ValueError):
            continue
        n += 1
    return n
