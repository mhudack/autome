#!/usr/bin/env python3
"""The chunked genome upload, end to end over HTTP, without a database.

Cloudflare refuses any single request over 100 MB, which is why a genome
goes up in pieces. This drives the session endpoints the way the page does
and checks the part that matters: the bytes the job receives are the bytes
the browser had, in order, under the name a one-shot upload would have
used — and that a piece arriving at the wrong offset, an early finish, or
another user's session id cannot corrupt or expose anything.

    .venv/bin/python backend/routers/test_dna_upload_chunked.py
"""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="chunked_upload_test_"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")
os.environ["UPLOAD_DIR"] = str(TMP)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.auth.dependencies import require_auth, User  # noqa: E402
from backend.errors import CodedHTTPException, coded_error_response  # noqa: E402
from backend.routers import upload as U  # noqa: E402

# ------------------------------------------------------------- harness --

ALICE = User(email="alice@example.com", name="Alice", picture="", user_id=7)
BOB = User(email="bob@example.com", name="Bob", picture="", user_id=8)
current = {"user": ALICE}

app = FastAPI()
app.add_exception_handler(CodedHTTPException, coded_error_response)
app.include_router(U.router)
app.dependency_overrides[require_auth] = lambda: current["user"]

dispatched: list[tuple] = []


@contextlib.contextmanager
def _no_db():
    yield None


U.get_db_context = _no_db
U._create_job = lambda conn, user_id, job_type, filename, file_path=None: f"job-for-{filename}"
U._process_genome_background = lambda job_id, path, user_id: dispatched.append(("genome", job_id, path, user_id))
U._process_vcf_background = lambda job_id, path, user_id: dispatched.append(("vcf", job_id, path, user_id))

client = TestClient(app)
PAYLOAD = bytes(range(256)) * 4000 + b"tail"   # 1,024,004 bytes, not a multiple of any piece


def _start(name="alex.genome.tar.gz", size=len(PAYLOAD)):
    r = client.post("/api/upload/dna/chunked", json={"filename": name, "size": size})
    assert r.status_code == 200, r.text
    return r.json()


def _put(sid, offset, data):
    return client.put(f"/api/upload/dna/chunked/{sid}", params={"offset": offset},
                      content=data, headers={"Content-Type": "application/octet-stream"})


# --------------------------------------------------------------- tests --

def test_start_names_the_piece_size_and_refuses_junk():
    s = _start()
    assert s["chunk_size"] == U.GENOME_CHUNK_SIZE and s["received"] == 0
    assert len(s["session_id"]) == 32
    r = client.post("/api/upload/dna/chunked", json={"filename": "report.pdf", "size": 10})
    assert r.status_code == 400 and ".genome" in r.json()["detail"]
    r = client.post("/api/upload/dna/chunked", json={"filename": "x.vcf", "size": 0})
    assert r.status_code == 400


def test_pieces_in_order_become_the_file_the_job_gets():
    dispatched.clear()
    sid = _start()["session_id"]
    step = 300_000
    for off in range(0, len(PAYLOAD), step):
        r = _put(sid, off, PAYLOAD[off:off + step])
        assert r.status_code == 200, r.text
        assert r.json()["received"] == min(off + step, len(PAYLOAD))
    r = client.post(f"/api/upload/dna/chunked/{sid}/finish")
    assert r.status_code == 200, r.text
    assert r.json()["job_id"] == "job-for-alex.genome.tar.gz"
    U._drain_dna_executor()
    assert len(dispatched) == 1
    kind, job_id, path, user_id = dispatched[0]
    assert kind == "genome" and user_id == 7
    assert Path(path).name == f"dna_{sid}.genome.tar", path
    assert Path(path).read_bytes() == PAYLOAD, "assembled bytes differ from the original"
    assert not list(Path(path).parent.glob(f"chunked_{sid}*")), "session files must be gone"


def test_a_vcf_goes_to_the_vcf_worker_with_its_suffix():
    dispatched.clear()
    data = b"##fileformat=VCFv4.2\n"
    sid = _start("sample.vcf.gz", len(data))["session_id"]
    assert _put(sid, 0, data).status_code == 200
    assert client.post(f"/api/upload/dna/chunked/{sid}/finish").status_code == 200
    U._drain_dna_executor()
    kind, _, path, _ = dispatched[0]
    assert kind == "vcf" and path.endswith(".vcf.gz")


def test_wrong_offset_is_a_409_carrying_the_servers_offset():
    sid = _start()["session_id"]
    assert _put(sid, 0, PAYLOAD[:1000]).status_code == 200
    r = _put(sid, 0, PAYLOAD[:1000])          # the same piece again (lost response)
    assert r.status_code == 409 and r.json()["detail"]["received"] == 1000
    r = _put(sid, 5000, PAYLOAD[5000:6000])   # a gap
    assert r.status_code == 409 and r.json()["detail"]["received"] == 1000
    r = _put(sid, 1000, PAYLOAD[1000:2000])   # resumed where the server said
    assert r.status_code == 200 and r.json()["received"] == 2000


def test_finish_before_every_piece_is_refused():
    dispatched.clear()
    sid = _start()["session_id"]
    _put(sid, 0, PAYLOAD[:1000])
    r = client.post(f"/api/upload/dna/chunked/{sid}/finish")
    assert r.status_code == 400 and r.json()["detail"]["received"] == 1000
    assert dispatched == []


def test_more_bytes_than_declared_is_refused():
    sid = _start(size=1000)["session_id"]
    r = _put(sid, 0, PAYLOAD[:1500])
    assert r.status_code == 400
    part = next(TMP.rglob(f"chunked_{sid}.part"))
    assert part.stat().st_size == 0, "nothing past the declared size is kept"


def test_a_piece_over_the_edge_limit_is_refused():
    sid = _start(size=U.GENOME_CHUNK_SIZE * 3)["session_id"]
    r = client.put(f"/api/upload/dna/chunked/{sid}", params={"offset": 0}, content=b"x",
                   headers={"Content-Type": "application/octet-stream",
                            "Content-Length": str(U.GENOME_CHUNK_SIZE + 1)})
    assert r.status_code == 413


def test_another_users_session_is_invisible():
    sid = _start()["session_id"]
    current["user"] = BOB
    try:
        assert _put(sid, 0, b"x").status_code == 404
        assert client.post(f"/api/upload/dna/chunked/{sid}/finish").status_code == 404
        assert client.delete(f"/api/upload/dna/chunked/{sid}").status_code == 404
    finally:
        current["user"] = ALICE
    assert _put(sid, 0, PAYLOAD[:10]).status_code == 200, "still Alice's"


def test_malformed_session_ids_are_404_not_paths():
    for bad in ("../../etc", "x" * 32, "", "ABCDEF0123456789ABCDEF0123456789"):
        r = client.put(f"/api/upload/dna/chunked/{bad}", params={"offset": 0}, content=b"x")
        assert r.status_code in (404, 405, 422), (bad, r.status_code)


def test_abort_removes_the_session():
    sid = _start()["session_id"]
    _put(sid, 0, PAYLOAD[:10])
    assert client.delete(f"/api/upload/dna/chunked/{sid}").status_code == 200
    assert not list(TMP.rglob(f"chunked_{sid}*"))
    assert _put(sid, 10, b"x").status_code == 404


def test_interrupted_piece_is_overwritten_by_the_retry():
    """A piece cut off mid-stream leaves its bytes in the part file with the
    record unchanged. The retry must write at the recorded offset, not
    after the leftovers."""
    dispatched.clear()
    sid = _start()["session_id"]
    assert _put(sid, 0, PAYLOAD[:1000]).status_code == 200
    part = next(TMP.rglob(f"chunked_{sid}.part"))
    with open(part, "ab") as f:
        f.write(b"\xff" * 437)                      # the half-arrived piece
    r = _put(sid, 1000, PAYLOAD[1000:2000])         # the full retry
    assert r.status_code == 200 and r.json()["received"] == 2000
    assert part.read_bytes() == PAYLOAD[:2000], "bytes after the interruption are misplaced"
    for off in range(2000, len(PAYLOAD), 400_000):
        assert _put(sid, off, PAYLOAD[off:off + 400_000]).status_code == 200
    assert client.post(f"/api/upload/dna/chunked/{sid}/finish").status_code == 200
    U._drain_dna_executor()     # the job is handed to a worker thread; wait for it (HUD-495)
    assert Path(dispatched[0][2]).read_bytes() == PAYLOAD


def test_finish_checks_the_file_not_the_record():
    dispatched.clear()
    data = PAYLOAD[:5000]
    sid = _start(size=len(data))["session_id"]
    assert _put(sid, 0, data).status_code == 200
    part = next(TMP.rglob(f"chunked_{sid}.part"))
    with open(part, "ab") as f:
        f.write(b"junk")                            # more on disk than declared
    r = client.post(f"/api/upload/dna/chunked/{sid}/finish")
    U._drain_dna_executor()
    assert r.status_code == 400 and dispatched == []
    with open(part, "r+b") as f:
        f.truncate(3000)                            # less on disk than recorded
    r = client.post(f"/api/upload/dna/chunked/{sid}/finish")
    assert r.status_code == 400 and r.json()["detail"]["received"] == 3000
    assert _put(sid, 3000, data[3000:]).status_code == 200, "resumes from the real size"
    assert client.post(f"/api/upload/dna/chunked/{sid}/finish").status_code == 200
    U._drain_dna_executor()     # the job is handed to a worker thread; wait for it (HUD-495)
    assert Path(dispatched[0][2]).read_bytes() == data


def test_a_piece_while_another_is_in_flight_is_a_409():
    sid = _start()["session_id"]
    assert _put(sid, 0, PAYLOAD[:1000]).status_code == 200
    with U._INFLIGHT_LOCK:
        U._INFLIGHT_PUTS.add(sid)
    try:
        r = _put(sid, 1000, PAYLOAD[1000:2000])
        assert r.status_code == 409 and r.json()["detail"]["received"] == 1000
    finally:
        with U._INFLIGHT_LOCK:
            U._INFLIGHT_PUTS.discard(sid)
    assert _put(sid, 1000, PAYLOAD[1000:2000]).status_code == 200


def test_corrupt_session_record_is_a_404():
    sid = _start()["session_id"]
    meta = next(TMP.rglob(f"chunked_{sid}.json"))
    meta.write_text("{not json")
    assert _put(sid, 0, b"x").status_code == 404
    assert client.post(f"/api/upload/dna/chunked/{sid}/finish").status_code == 404


def test_stale_sessions_are_swept_when_a_session_opens():
    old = _start()["session_id"]
    _put(old, 0, PAYLOAD[:10])
    two_days_ago = time.time() - 2 * 24 * 3600
    for p in TMP.rglob(f"chunked_{old}.*"):
        os.utime(p, (two_days_ago, two_days_ago))
    fresh = _start()["session_id"]
    assert not list(TMP.rglob(f"chunked_{old}*")), "a session idle for two days is gone"
    assert list(TMP.rglob(f"chunked_{fresh}*")), "the new one is not"
    assert _put(old, 10, b"x").status_code == 404


def test_single_shot_upload_has_the_same_ceiling():
    saved = U.MAX_GENOME_UPLOAD_SIZE
    U.MAX_GENOME_UPLOAD_SIZE = 100
    try:
        r = client.post("/api/upload/dna", files={"file": ("big.vcf", b"x" * 200)})
        assert r.status_code == 413, r.text
        assert not list(TMP.rglob("dna_*.vcf")), "nothing over the ceiling is kept"
    finally:
        U.MAX_GENOME_UPLOAD_SIZE = saved


def test_single_shot_endpoint_still_works_for_small_files():
    dispatched.clear()
    r = client.post("/api/upload/dna", files={"file": ("tiny.genome.zip", b"PK\\x03\\x04junk")})
    assert r.status_code == 200, r.text
    U._drain_dna_executor()
    assert dispatched and dispatched[0][0] == "genome" and dispatched[0][2].endswith(".genome.zip")
    r = client.post("/api/upload/dna", files={"file": ("notes.txt", b"hi")})
    assert r.status_code == 400


def test_chunked_start_rate_limit_enforced_per_user():
    from backend.middleware import rate_limit as RL
    RL._counter._hits.clear()
    current["user"] = ALICE
    limit = RL.USER_LIMITS[("POST", "/api/upload/dna/chunked")].requests
    for _ in range(limit):
        r = client.post("/api/upload/dna/chunked", json={"filename": "g.vcf.gz", "size": 100})
        assert r.status_code == 200, r.text
    r = client.post("/api/upload/dna/chunked", json={"filename": "g.vcf.gz", "size": 100})
    assert r.status_code == 429, r.text
    assert r.json().get("code") == "rate_limited" and isinstance(r.json().get("detail"), str), r.text
    assert int(r.headers.get("retry-after", "0")) > 0
    # Per-user isolation: Bob is unaffected by Alice hitting 429.
    current["user"] = BOB
    try:
        r_bob = client.post("/api/upload/dna/chunked", json={"filename": "g.vcf.gz", "size": 100})
        assert r_bob.status_code == 200, r_bob.text
    finally:
        current["user"] = ALICE


def test_single_shot_dna_rate_limit_enforced_per_user():
    from backend.middleware import rate_limit as RL
    RL._counter._hits.clear()
    current["user"] = ALICE
    limit = RL.USER_LIMITS[("POST", "/api/upload/dna")].requests
    for i in range(limit):
        r = client.post("/api/upload/dna", files={"file": (f"t{i}.genome.zip", b"PK\\x03\\x04junk")})
        assert r.status_code == 200, r.text
    r = client.post("/api/upload/dna", files={"file": ("extra.genome.zip", b"PK\\x03\\x04junk")})
    assert r.status_code == 429, r.text
    assert r.json().get("code") == "rate_limited" and isinstance(r.json().get("detail"), str), r.text
    assert int(r.headers.get("retry-after", "0")) > 0
    # Bob is unaffected.
    current["user"] = BOB
    try:
        r_bob = client.post("/api/upload/dna", files={"file": ("bob.genome.zip", b"PK\\x03\\x04junk")})
        assert r_bob.status_code == 200, r_bob.text
    finally:
        current["user"] = ALICE
        U._drain_dna_executor()


def test_dna_executor_caps_queue_and_recovers_on_exception():
    import threading
    from backend.services import dna_queue as DQ
    gate = threading.Event()
    started = threading.Event()
    saved_conc, saved_q = DQ.MAX_CONCURRENT_DNA_JOBS, DQ.MAX_QUEUED_DNA_JOBS
    try:
        DQ.MAX_CONCURRENT_DNA_JOBS = 1
        DQ.MAX_QUEUED_DNA_JOBS = 1

        def blocker():
            started.set()
            gate.wait(timeout=5)

        def boom():
            gate.wait(timeout=5)
            raise RuntimeError("boom")

        f1 = DQ.enqueue(blocker)
        assert started.wait(timeout=2)
        f2 = DQ.enqueue(boom)
        # Queue cap (1 + 1 = 2) is now full -> 503 busy immediately without blocking.
        try:
            DQ.enqueue(lambda: None)
            raise AssertionError("expected 503 busy")
        except CodedHTTPException as e:
            assert e.status_code == 503 and e.code == "busy"
            assert int((e.headers or {}).get("Retry-After", "0")) > 0
        gate.set()
        f1.result(timeout=5)
        try:
            f2.result(timeout=5)
        except RuntimeError:
            pass
        # After an exception in f2, slots must be released (no leak/deadlock).
        f3 = DQ.enqueue(lambda: "ok")
        assert f3.result(timeout=5) == "ok"
    finally:
        gate.set()
        DQ.MAX_CONCURRENT_DNA_JOBS, DQ.MAX_QUEUED_DNA_JOBS = saved_conc, saved_q


def test_retry_job_rejects_pending_and_rate_limits():
    from backend.middleware import rate_limit as RL
    RL._counter._hits.clear()
    current["user"] = ALICE
    fake_file = TMP / "retry_test.vcf"
    fake_file.write_text("##fileformat=VCFv4.2\n")
    state = {"status": "pending", "active": False}

    class FakeConn:
        def execute(self, sql, params=()):
            q = " ".join(sql.split())

            class R:
                def fetchone(_):
                    if q.startswith("SELECT status, file_path, job_type FROM upload_jobs"):
                        return {"status": state["status"], "file_path": str(fake_file), "job_type": "vcf"}
                    if "status IN ('pending', 'processing')" in q:
                        return {"id": "other"} if state["active"] else None
                    if q.startswith("UPDATE upload_jobs SET status = 'pending'"):
                        if state["status"] == "failed":
                            state["status"] = "pending"
                            return {"id": "j1"}
                        return None
                    return None
            return R()

        def commit(self):
            pass

    saved_db = U.get_db_context
    U.get_db_context = contextlib.contextmanager(lambda: (yield FakeConn()))
    try:
        # Pending job cannot be retried (prevents retry-flooding AnyIO/executor).
        r = client.post("/api/upload/jobs/j1/retry")
        assert r.status_code == 400, r.text
        # Failed job retries cleanly while another active job blocks with 409.
        state["status"] = "failed"
        state["active"] = True
        r = client.post("/api/upload/jobs/j1/retry")
        assert r.status_code == 409 and r.json().get("code") == "already_in_progress", r.text
        state["active"] = False
        dispatched.clear()
        r = client.post("/api/upload/jobs/j1/retry")
        assert r.status_code == 200, r.text
        U._drain_dna_executor()
        assert len(dispatched) == 1 and dispatched[0][1] == "j1"
        # Exhaust remaining retry budget -> 429 rate_limited.
        RL._counter._hits.clear()
        limit = RL.USER_LIMITS[("POST", "/api/upload/jobs/retry")].requests
        for _ in range(limit):
            state["status"] = "failed"
            assert client.post("/api/upload/jobs/j1/retry").status_code == 200
        state["status"] = "failed"
        r = client.post("/api/upload/jobs/j1/retry")
        assert r.status_code == 429 and r.json().get("code") == "rate_limited", r.text
    finally:
        U.get_db_context = saved_db
        U._drain_dna_executor()


# -------------------------------------------------------------- runner --

def _run() -> int:
    import shutil
    from backend.middleware import rate_limit as RL
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    failed = 0
    try:
        for name, fn in tests:
            RL._counter._hits.clear()
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
