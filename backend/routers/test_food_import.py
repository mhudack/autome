#!/usr/bin/env python3
"""The nutrition import API (HUD-27 §4–§5, S1–S7): jobs are per person, the
upload is deleted at every terminal state, the vendor kill switch holds before
anything is read, one live job per person, interrupted jobs end, and the
Apple Health export never carries imported rows.

Runs the real router on a FakeDB (backend/testing/importkit/fakedb.py)
through FastAPI's TestClient; background tasks run before each response
returns.

    .venv/bin/python backend/routers/test_food_import.py
"""

import io
import sys
import tempfile
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.testing.importkit import bootstrap  # noqa: E402,F401 — hermetic first
from backend.testing.importkit.fakedb import FakeAppConn, FakeConn, FakeDB  # noqa: E402

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import backend.database as DB  # noqa: E402
import backend.routers.food as FOOD  # noqa: E402
import backend.routers.food_import as R  # noqa: E402
import backend.routers.upload as UP  # noqa: E402
from backend.auth.dependencies import require_auth  # noqa: E402
from backend.services import funnel  # noqa: E402
from backend.services.imports import nutrition as N  # noqa: E402
import importlib  # noqa: E402
L = importlib.import_module("backend.services.imports.nutrition.load")

ME, YOU = 4242, 777
MFP = ("Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n"
       "2026-01-03,Breakfast,400,10,20,50\n2026-01-03,Lunch,600,20,30,60\n"
       "2026-01-04,Dinner,700,30,40,60\n")
MFP2 = MFP.replace("700", "710")


class U:
    def __init__(self, uid):
        self.user_id = uid
        self.email = f"u{uid}@example.test"


def _responder(sql, params, db):
    # conflicts_for's per-day, per-source sum: the one GROUP BY the router runs.
    if "GROUP BY log_date, source" in sql:
        uid, vendor, lo, hi = params
        acc = {}
        for r in db.rows("food_log", committed=False):
            if str(r["user_id"]) != str(uid) or (r.get("source") or "fulldna") == vendor:
                continue
            if not (lo <= str(r["log_date"]) <= hi):
                continue
            k = (r["log_date"], r.get("source") or "fulldna")
            acc[k] = acc.get(k, 0.0) + float(r.get("calories") or 0) * float(r.get("servings") or 1)
        return [(d, s, v) for (d, s), v in sorted(acc.items())], ["log_date", "source", "kcal"]
    return None


class Env:
    def __init__(self, disabled=frozenset(), verified=frozenset()):
        self.db = FakeDB(responder=_responder)
        self.db.seed("food_log", [{"id": 1, "user_id": ME, "source": "fulldna", "log_date": "2026-01-04",
                                   "meal": "lunch", "food_name": "Soup", "servings": 1, "calories": 250,
                                   "created_at": datetime(2026, 1, 4, 12)}])
        for t in ("nutrition_imports", "nutrition_import_days", "food_log_deletions", "food_photos"):
            self.db.seed(t, [])
        self.tmp = Path(tempfile.mkdtemp(prefix="food-import-"))
        self.disabled = disabled
        self.verified = verified
        self.user = U(ME)

        @contextmanager
        def ctx():
            yield FakeAppConn(self.db)

        self._saved = [(R, "get_db_context", R.get_db_context), (FOOD, "get_db_context", FOOD.get_db_context),
                       (UP, "UPLOAD_DIR", UP.UPLOAD_DIR), (N, "DISABLED_VENDORS", N.DISABLED_VENDORS),
                       (N, "VERIFIED_VENDORS", N.VERIFIED_VENDORS),
                       (DB, "get_raw_connection", DB.get_raw_connection),
                       (DB, "return_raw_connection", DB.return_raw_connection),
                       (L, "production_wall_time", L.production_wall_time),
                       (funnel, "track", funnel.track)]
        R.get_db_context = ctx
        FOOD.get_db_context = ctx
        UP.UPLOAD_DIR = self.tmp
        N.DISABLED_VENDORS = disabled
        N.VERIFIED_VENDORS = verified
        DB.get_raw_connection = lambda: FakeConn(self.db)
        DB.return_raw_connection = lambda _c: None
        L.production_wall_time = lambda _uid: L._default_wall_time
        funnel.track = lambda *a, **k: None
        app = FastAPI()
        app.include_router(R.router)
        app.dependency_overrides[require_auth] = lambda: self.user
        self.client = TestClient(app)
        R._PREVIEWS.clear()

    def close(self):
        for mod, attr, v in reversed(self._saved):
            setattr(mod, attr, v)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def held(self):
        return sorted(p.name for p in self.tmp.glob("*/nutrition_*.upload"))

    def upload(self, text, name="x.csv"):
        return self.client.post("/api/food/import", files={"file": (name, io.BytesIO(text.encode()), "text/csv")})

    def as_user(self, uid):
        self.user = U(uid)


def test_happy_path_deletes_the_upload_when_done():
    with Env() as e:
        r = e.upload(MFP).json()
        job = r["job_id"]
        st = e.client.get(f"/api/food/import/{job}").json()
        assert st["status"] == "preview", st
        assert st["vendor"] == "myfitnesspal" and st["vendor_label"] == "MyFitnessPal"
        p = st["preview"]
        assert p["conflicts"] == [{"date": "2026-01-04", "existing_kcal": 250, "file_kcal": 700,
                                   "existing_sources": ["fulldna"]}], p["conflicts"]
        assert p["conflicts_message"] == "1 days already have food from another source."
        assert p["granularity_label"] == ["meal totals"]
        assert len(e.held()) == 1, "held while previewing"
        c = e.client.post(f"/api/food/import/{job}/confirm", json={"choices": {}})
        assert c.status_code == 200, c.text
        done = e.client.get(f"/api/food/import/{job}").json()
        assert done["status"] == "done", done
        assert done["result"]["skipped"] == {"conflict_skipped": 1}, done["result"]
        assert e.held() == [], "deleted when done"
        assert e.client.get("/api/food/imports").json()["imports"][0]["skipped"] == {"conflict_skipped": 1}


# HUD-78: an unlabeled file with no macros (the unit is the default), whose
# days read 4,000 "kcal": really kJ. Between the question's threshold and
# the refusal, so the preview asks.
KJ_DEFAULT = ("Date,Meal,Calories,Fat (g),Protein (g),Carbohydrates (g)\n"
              + "".join(f"2026-02-0{d},{m},{k},,,\n" for d in range(1, 4)
                        for m, k in (("Breakfast", 1000), ("Lunch", 1500), ("Dinner", 1500))))


def _confirmed(e, text, body):
    job = e.upload(text).json()["job_id"]
    preview = e.client.get(f"/api/food/import/{job}").json()["preview"]
    c = e.client.post(f"/api/food/import/{job}/confirm", json=body)
    assert c.status_code == 200, c.text
    done = e.client.get(f"/api/food/import/{job}").json()
    assert done["status"] == "done", done
    return preview, sorted(float(r["calories"]) for r in e.db.rows("food_log") if r.get("source") != "fulldna")


# A typical kJ day (9,000 kJ, about 2,150 kcal), unlabeled and without macros.
KJ_TYPICAL = KJ_DEFAULT.replace("1000", "3000").replace("1500", "3000")


def test_typical_kj_file_is_asked_not_refused():
    with Env() as e:
        job = e.upload(KJ_TYPICAL).json()["job_id"]
        st = e.client.get(f"/api/food/import/{job}").json()
        assert st["status"] == "preview", st
        p = st["preview"]
        assert p["energy_unit_source"] == "default" and p["median_day_kcal"] == 9000.0, p
        c = e.client.post(f"/api/food/import/{job}/confirm", json={"choices": {}, "energy_unit": "kJ"})
        assert c.status_code == 200, c.text
        assert e.client.get(f"/api/food/import/{job}").json()["status"] == "done"
        kcal = sorted(float(r["calories"]) for r in e.db.rows("food_log") if r.get("source") != "fulldna")
    assert kcal == [round(3000 / 4.184, 4)] * 9, kcal


def test_typical_kj_file_confirmed_as_kcal_is_refused():
    with Env() as e:
        job = e.upload(KJ_TYPICAL).json()["job_id"]
        assert e.client.get(f"/api/food/import/{job}").json()["status"] == "preview"
        c = e.client.post(f"/api/food/import/{job}/confirm", json={"choices": {}, "energy_unit": "kcal"})
        assert c.status_code == 200, c.text
        st = e.client.get(f"/api/food/import/{job}").json()
        assert st["status"] == "failed" and st["error"]["code"] == "energy_unit", st
        assert not [r for r in e.db.rows("food_log") if r.get("source") != "fulldna"], "nothing stored"


def test_kj_answer_is_applied_when_the_unit_was_a_guess():
    with Env() as e:
        preview, kcal = _confirmed(e, KJ_DEFAULT, {"choices": {}, "energy_unit": "kJ"})
    assert preview["energy_unit_source"] == "default", preview
    assert preview["median_day_kcal"] == 4000.0, preview
    assert kcal == sorted([round(k / 4.184, 4) for k in (1000, 1500, 1500)] * 3), kcal


def test_kcal_answer_and_no_answer_store_as_read():
    for body in ({"choices": {}, "energy_unit": "kcal"}, {"choices": {}}):
        with Env() as e:
            _, kcal = _confirmed(e, KJ_DEFAULT, body)
        assert kcal == sorted([1000.0, 1500.0, 1500.0] * 3), (body, kcal)


def test_a_labeled_unit_ignores_the_answer():
    labeled = KJ_DEFAULT.replace("Calories", "Energy (kcal)")
    with Env() as e:
        preview, kcal = _confirmed(e, labeled, {"choices": {}, "energy_unit": "kj"})
    assert preview["energy_unit_source"] == "labeled", preview
    assert kcal == sorted([1000.0, 1500.0, 1500.0] * 3), kcal
    with Env() as e:
        _, kcal = _confirmed(e, MFP, {"choices": {"2026-01-04": "alongside"}, "energy_unit": "kj"})
    assert kcal == [400.0, 600.0, 700.0], "a ratio-detected unit is never overridden"


def test_other_people_get_404():
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        e.as_user(YOU)
        assert e.client.get(f"/api/food/import/{job}").status_code == 404
        assert e.client.post(f"/api/food/import/{job}/confirm", json={}).status_code == 404
        assert e.client.delete(f"/api/food/import/{job}").status_code == 404
        e.as_user(ME)
        e.client.post(f"/api/food/import/{job}/confirm", json={})
        iid = e.client.get("/api/food/imports").json()["imports"][0]["id"]
        e.as_user(YOU)
        assert e.client.delete(f"/api/food/imports/{iid}").status_code == 404
        assert e.client.get("/api/food/import/not-a-uuid").status_code == 404


def test_failed_and_cancelled_delete_the_upload():
    with Env() as e:
        job = e.upload("name,email\nx,y\n").json()["job_id"]
        st = e.client.get(f"/api/food/import/{job}").json()
        assert st["status"] == "failed" and st["error"]["code"] == "unsupported_format", st
        assert st["error"]["message"] == N.COPY["unsupported_format"]
        assert e.held() == []
        job = e.upload(MFP).json()["job_id"]
        assert e.client.delete(f"/api/food/import/{job}").json()["status"] == "cancelled"
        assert e.held() == []


def test_duplicate_and_busy():
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        busy = e.upload(MFP2)
        assert busy.status_code == 409 and busy.json()["detail"] == N.COPY["busy"], busy.text
        assert len(e.held()) == 1, "the refused upload isn't kept"
        e.client.post(f"/api/food/import/{job}/confirm", json={})
        dup = e.upload(MFP).json()
        assert dup["duplicate"] is True and dup["message"] == "Already imported."
        assert e.held() == []


def test_gate_before_anything_is_read():
    with Env(disabled=frozenset(N.FORMATS)) as e:
        r = e.upload(MFP)
        assert r.status_code == 404, r.text
        assert e.held() == [] and not e.db.rows("nutrition_imports")
        vs = e.client.get("/api/food/import/vendors").json()["vendors"]
        assert not any(v["available"] for v in vs)
    with Env(disabled=frozenset({"myfitnesspal"})) as e:
        job = e.upload(MFP).json()["job_id"]
        st = e.client.get(f"/api/food/import/{job}").json()
        assert st["status"] == "failed" and st["error"]["code"] == "vendor_unavailable", st
        assert st["error"]["message"] == "MyFitnessPal imports are turned off for now."
        assert e.held() == []


def test_confirm_rechecks_the_gate():
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        e.client.get(f"/api/food/import/{job}")
        N.DISABLED_VENDORS = frozenset(N.FORMATS)
        assert e.client.post(f"/api/food/import/{job}/confirm", json={}).status_code == 404


def test_sweeps_end_stale_jobs():
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        e.client.get(f"/api/food/import/{job}")
        old = datetime.now() - timedelta(minutes=31)
        for r in e.db.working["nutrition_imports"].rows:
            r["updated_at"] = old
        e.db.commit()
        R.sweep_abandoned()
        st = e.client.get(f"/api/food/import/{job}").json()
        assert st["status"] == "cancelled", st
        assert e.held() == []
    with Env() as e:
        # A restart while reading: the background task died with the process.
        job = e.upload(MFP).json()["job_id"]
        for r in e.db.working["nutrition_imports"].rows:
            r["status"] = "reading"
        e.db.commit()
        (e.tmp / "x").mkdir(exist_ok=True)
        (e.tmp / "x" / f"nutrition_{job}.upload").write_bytes(b"held")
        R.sweep_abandoned(startup=True)
        st = e.client.get(f"/api/food/import/{job}").json()
        assert st["status"] == "failed" and st["error"]["code"] == "interrupted", st
        assert e.held() == []


def test_preview_reparse_refusal_is_not_a_500():
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        e.client.get(f"/api/food/import/{job}")
        R._PREVIEWS.clear()
        held = next(e.tmp.glob("*/nutrition_*.upload"))
        held.write_bytes(b"name,email\nx,y\n")
        r = e.client.get(f"/api/food/import/{job}")
        assert r.status_code == 200 and r.json()["status"] == "failed", r.text
        assert e.held() == []


def test_export_excludes_imported_and_no_tombstones():
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        e.client.get(f"/api/food/import/{job}")
        e.client.post(f"/api/food/import/{job}/confirm", json={"choices": {"2026-01-04": "alongside"}})
        rows = [r for r in e.db.rows("food_log") if r.get("source") == "myfitnesspal"]
        assert len(rows) == 3
        out = FOOD.nutrition_for_export(since=None, deleted_since=None, limit=500, user=e.user)
        assert [x["export_id"] for x in out["entries"]] == ["food-1"], out["entries"]
        FOOD.delete_food_log(rows[0]["id"], user=e.user)
        assert not e.db.rows("food_log_deletions"), "an imported row is never tombstoned"
        FOOD.delete_food_log(1, user=e.user)
        assert len(e.db.rows("food_log_deletions")) == 1


def test_delete_import_only_when_done():
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        e.client.get(f"/api/food/import/{job}")
        iid = e.db.rows("nutrition_imports")[0]["id"]
        assert e.client.delete(f"/api/food/imports/{iid}").status_code == 404, "a preview isn't deletable"
        e.client.post(f"/api/food/import/{job}/confirm", json={})
        r = e.client.delete(f"/api/food/imports/{iid}").json()
        assert r["status"] == "deleted" and r["rows_deleted"] == 2
        assert [x["food_name"] for x in e.db.rows("food_log")] == ["Soup"]


def test_full_parse_queue_refuses_at_once_and_the_api_still_answers():
    """HUD-82: with the queue full, an upload is refused before its body is
    stored, and other routes keep answering."""
    with Env() as e:
        saved = R._PARSE_GATE.active
        R._PARSE_GATE.active = R.PARSE_QUEUE_LIMIT
        try:
            t0 = time.monotonic()
            r = e.upload(MFP)
            assert time.monotonic() - t0 < 2, "refusal waited for a slot"
            assert r.status_code == 503 and r.json()["detail"] == N.COPY["server_busy"], r.text
            assert r.headers.get("retry-after") == "120"
            assert e.held() == [] and not e.db.rows("nutrition_imports")
            assert e.client.get("/api/food/import/vendors").status_code == 200
        finally:
            R._PARSE_GATE.active = saved


def test_queue_fills_between_upload_and_read_fails_the_job():
    """The gate inside _parse still holds when the queue fills after the
    upload was accepted: the job fails with the busy copy, upload deleted."""
    with Env() as e:
        saved = R._PARSE_GATE.active
        real = R._read_job

        def full_then_read(*a, **kw):
            R._PARSE_GATE.active = R.PARSE_QUEUE_LIMIT
            try:
                real(*a, **kw)
            finally:
                R._PARSE_GATE.active = saved
        R._read_job = full_then_read
        try:
            job = e.upload(MFP).json()["job_id"]
        finally:
            R._read_job = real
        st = e.client.get(f"/api/food/import/{job}").json()
        assert st["status"] == "failed" and st["error"]["code"] == "server_busy", st
        assert st["error"]["message"] == N.COPY["server_busy"]
        assert e.held() == []


def test_gate_bounds_concurrency_with_real_threads():
    """Twelve parses at once: two run at a time, ten are admitted, two are
    refused immediately rather than queued, and the count returns to zero."""
    import threading
    from backend.services.imports.contract import ImportError as ContractError
    running = peak = 0
    lock = threading.Lock()
    release = threading.Event()
    real = N.parse

    def slow_parse(path, ctx):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        release.wait(5)
        with lock:
            running -= 1
        return None
    N.parse = slow_parse
    outcomes = []
    try:
        threads = [threading.Thread(target=lambda: outcomes.append(_try_parse(ContractError)))
                   for _ in range(12)]
        for t in threads:
            t.start()
        deadline = time.monotonic() + 5
        while len(outcomes) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sorted(outcomes) == ["server_busy", "server_busy"], outcomes
        assert R._PARSE_GATE.active == R.PARSE_QUEUE_LIMIT
        release.set()
        for t in threads:
            t.join(10)
    finally:
        N.parse = real
        release.set()
    assert peak == 2, f"{peak} parses ran at once"
    assert sorted(outcomes).count("ok") == 10 and R._PARSE_GATE.active == 0


def _try_parse(ContractError):
    try:
        R._parse(Path("/nonexistent"), 1)
        return "ok"
    except ContractError as e:
        return e.code


def _row(e, job):
    return [r for r in e.db.rows("nutrition_imports") if r["job_id"] == job][0]


def test_cold_preview_storm_parses_once():
    """After a reload the preview cache is empty; ten polls at once parse the
    file once, and the rest report reading."""
    import threading
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        assert e.client.get(f"/api/food/import/{job}").json()["status"] == "preview"
        R._PREVIEWS.clear()
        real, calls, lock = N.parse, [0], threading.Lock()

        def slow(*a, **kw):
            with lock:
                calls[0] += 1
            time.sleep(0.3)
            return real(*a, **kw)
        N.parse = slow
        statuses = []
        try:
            ts = [threading.Thread(target=lambda: statuses.append(
                e.client.get(f"/api/food/import/{job}").json()["status"])) for _ in range(10)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(10)
        finally:
            N.parse = real
        assert calls[0] == 1, f"{calls[0]} parses"
        assert statuses.count("preview") >= 1 and set(statuses) <= {"preview", "reading"}, statuses
        assert not R._REBUILDING


def test_full_queue_on_rebuild_and_confirm_keeps_the_work():
    """A full queue never fails a ready preview or a confirmed import."""
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        e.client.get(f"/api/food/import/{job}")
        R._PREVIEWS.clear()
        saved = R._PARSE_GATE.active
        R._PARSE_GATE.active = R.PARSE_QUEUE_LIMIT
        try:
            assert e.client.get(f"/api/food/import/{job}").json()["status"] == "reading"
            assert _row(e, job)["status"] == "preview" and len(e.held()) == 1
        finally:
            R._PARSE_GATE.active = saved
        assert e.client.get(f"/api/food/import/{job}").json()["status"] == "preview"
        R._PARSE_GATE.active = R.PARSE_QUEUE_LIMIT
        try:
            e.client.post(f"/api/food/import/{job}/confirm", json={})
        finally:
            R._PARSE_GATE.active = saved
        assert _row(e, job)["status"] == "done"


def test_held_import_lock_answers_busy_without_waiting():
    """While a person's import holds the lock, an upload or a delete says
    busy at once; nothing takes the blocking lock."""
    with Env() as e:
        job = e.upload(MFP).json()["job_id"]
        e.client.post(f"/api/food/import/{job}/confirm", json={})
        iid = _row(e, job)["id"]

        class Held(FakeAppConn):
            def execute(self, sql, params=()):
                if "pg_try_advisory_xact_lock" in sql:
                    class Row:
                        def fetchone(self_inner):
                            return {"ok": False}
                    return Row()
                assert "pg_advisory_xact_lock" not in sql, "took the blocking lock"
                return super().execute(sql, params)

        @contextmanager
        def held_ctx():
            yield Held(e.db)
        R.get_db_context = held_ctx
        d = e.client.delete(f"/api/food/imports/{iid}")
        assert d.status_code == 409 and d.json()["detail"] == N.COPY["busy"], d.text
        assert _row(e, job)["status"] == "done"
        u = e.upload(MFP2)
        assert u.status_code == 409 and u.json()["detail"] == N.COPY["busy"], u.text
        assert e.held() == []


def _run():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"  FAIL {name}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
