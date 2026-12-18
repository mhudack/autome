"""Dedicated bounded worker pool for DNA/genome background imports.

Runs slow VCF, whole-genome bundle, and SNP array jobs on a small set of
dedicated daemon threads (started via `db_context.spawn` in a fresh context)
instead of FastAPI's shared AnyIO worker threadpool. That guarantees heavy
genome uploads cannot starve `/health`, sync routes, or `run_in_threadpool`
auth checks, and that every job executes inside an explicit
`db_context.as_user(user_id)` scope with no cross-job principal bleed.
"""

from __future__ import annotations

from concurrent.futures import Future
import os
import queue
import threading
from typing import Callable, Optional

from ..errors import CodedHTTPException
from . import db_context

try:
    MAX_CONCURRENT_DNA_JOBS = max(1, int(os.getenv("MAX_CONCURRENT_DNA_JOBS", "2")))
except ValueError:
    MAX_CONCURRENT_DNA_JOBS = 2
try:
    MAX_QUEUED_DNA_JOBS = max(1, int(os.getenv("MAX_QUEUED_DNA_JOBS", "6")))
except ValueError:
    MAX_QUEUED_DNA_JOBS = 6

_QUEUE: queue.Queue = queue.Queue()
_LOCK = threading.Lock()
_WORKERS_STARTED = 0
_INFLIGHT = 0
_FUTURES: set[Future] = set()


def _worker_loop() -> None:
    global _INFLIGHT
    while True:
        worker, args, user_id, fut = _QUEUE.get()
        try:
            if user_id is not None:
                with db_context.as_user(int(user_id)):
                    res = worker(*args)
            else:
                res = worker(*args)
            fut.set_result(res)
        except BaseException as exc:  # noqa: BLE001
            fut.set_exception(exc)
        finally:
            with _LOCK:
                _INFLIGHT = max(0, _INFLIGHT - 1)
            _QUEUE.task_done()


def _ensure_workers() -> None:
    global _WORKERS_STARTED
    while _WORKERS_STARTED < MAX_CONCURRENT_DNA_JOBS:
        idx = _WORKERS_STARTED
        _WORKERS_STARTED += 1
        db_context.spawn(_worker_loop, name=f"dna-job-{idx}")


def enqueue(worker: Callable, *args, user_id: Optional[int] = None) -> Future:
    """Submit a DNA background worker to the dedicated bounded worker pool.

    Raises CodedHTTPException(503, 'busy') immediately if the queue is full
    (never blocks AnyIO's shared worker threadpool).
    """
    global _INFLIGHT
    cap = MAX_CONCURRENT_DNA_JOBS + MAX_QUEUED_DNA_JOBS
    fut: Future = Future()
    with _LOCK:
        if _INFLIGHT >= cap:
            raise CodedHTTPException(
                status_code=503,
                code="busy",
                detail="Genome processing is busy right now. Try again shortly.",
                headers={"Retry-After": "60"},
            )
        _INFLIGHT += 1
        _ensure_workers()
        _FUTURES.add(fut)
    def _discard(f: Future) -> None:
        with _LOCK:
            _FUTURES.discard(f)

    fut.add_done_callback(_discard)
    _QUEUE.put((worker, args, user_id, fut))
    return fut


def drain(timeout: float = 5.0) -> None:
    """Wait for any submitted DNA jobs to finish (used by tests)."""
    with _LOCK:
        futs = list(_FUTURES)
    for f in futs:
        try:
            f.result(timeout=timeout)
        except Exception:  # noqa: BLE001
            pass
