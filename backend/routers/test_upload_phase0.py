#!/usr/bin/env python3
"""HUD-78 Phase 0: the backend the Add data hub needs.

  a. A lab report already imported (the same file, or the same lab and
     collection date) answers 200 with duplicate: true, the earlier
     report_id and code 'already_imported', and stores nothing.
  b. Every genome refusal carries a code; a failed job stores error_code and
     a fixed status_line, never exception text; the jobs API returns both.
  c. Strong refusals are coded.
  d. import_outcome is enum-guarded and sent from all four import paths.

`python backend/routers/test_upload_phase0.py`. No database and no Claude:
the blood-test harness from test_blood_test_upload, fake connections, and
FastAPI's TestClient for the HTTP shapes.
"""

import asyncio
import contextlib
import hashlib
import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")
TMP = Path(tempfile.mkdtemp(prefix="hud78-phase0-"))
os.environ["UPLOAD_DIR"] = str(TMP)

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.auth.dependencies import User, require_auth  # noqa: E402
from backend.errors import CodedHTTPException, coded_error_response  # noqa: E402
from backend.routers import test_blood_test_upload as base  # noqa: E402
from backend.routers import upload as up  # noqa: E402
from backend.services import analytics, funnel, lab_dedup  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


@contextlib.contextmanager
def captured_events():
    """The real funnel.track (so the allowlist is enforced); delivery and
    the `first` lookup are stubbed."""
    events: list[tuple] = []
    saved = (analytics.capture_user, funnel.get_db_context, funnel.note_active)
    analytics.capture_user = lambda who, event, props=None: events.append((event, dict(props or {})))

    @contextlib.contextmanager
    def no_db():
        raise RuntimeError("no database here")
        yield  # noqa: unreachable
    funnel.get_db_context = no_db
    funnel.note_active = lambda *a, **k: None
    try:
        yield events
    finally:
        analytics.capture_user, funnel.get_db_context, funnel.note_active = saved


def outcomes(events):
    return [p for e, p in events if e == "import_outcome"]


# --- d. import_outcome -----------------------------------------------------------

def test_import_outcome_is_enum_guarded():
    with captured_events() as ev:
        funnel.import_outcome(1, "lab_pdf", "failed", code="Traceback: /data/uploads/x.pdf",
                              first=True, duration_s=4)
        funnel.import_outcome(1, "genome_wgs", "completed", code="busy", first=False, duration_s=700)
        funnel.import_outcome(1, "workouts", "failed", code="nothing_found", duration_s=30)
    o = outcomes(ev)
    check("outcome: an unknown code is 'error'", o[0].get("code") == "error", o[0])
    check("outcome: duration bucketed", o[0].get("duration_bucket") == "<10s"
          and o[1].get("duration_bucket") == "10m+" and o[2].get("duration_bucket") == "10-60s", o)
    check("outcome: code only when failed", "code" not in o[1], o[1])
    check("outcome: a known code passes", o[2].get("code") == "nothing_found", o[2])
    check("outcome: first unknown is left out", "first" not in o[2], o[2])
    check("outcome: only allowlisted props", all(set(p) <= funnel.EVENT_PROPS["import_outcome"] for p in o))
    for bad in (dict(type_="dicom", outcome="completed"), dict(type_="lab_pdf", outcome="great")):
        try:
            funnel.import_outcome(1, bad["type_"], bad["outcome"])
            check(f"outcome: {bad} refused", False)
        except ValueError:
            check(f"outcome: {bad} refused", True)


def test_duration_buckets():
    b = funnel.duration_bucket
    check("buckets", [b(0), b(9.9), b(10), b(59), b(60), b(599), b(600), b(None)]
          == ["<10s", "<10s", "10-60s", "10-60s", "1-10m", "1-10m", "10m+", None])


def test_code_enums_cover_every_route_code():
    lab = set(up.BLOOD_TEST_ERRORS)
    check("enum: every BLOOD_TEST_ERRORS code", lab <= set(funnel.IMPORT_CODES["lab_pdf"]),
          lab - set(funnel.IMPORT_CODES["lab_pdf"]))
    gen = set(up.GENOME_ERRORS)
    for t in ("genome_array", "genome_wgs"):
        check(f"enum: every GENOME_ERRORS code for {t}", gen <= set(funnel.IMPORT_CODES[t]),
              gen - set(funnel.IMPORT_CODES[t]))
    check("enum: Strong", set(up.STRONG_ERRORS) == set(funnel.IMPORT_CODES["workouts"]))
    check("enum: nutrition is the HUD-27 reasons",
          tuple(funnel.IMPORT_CODES["nutrition"]) == funnel.NUTRITION_REASONS)


def test_genome_and_nutrition_events_send_an_outcome():
    with captured_events() as ev:
        funnel.genome_import_event(1, "genome_import_failed", kind="array", reason="malformed_input",
                                   code="zip_contents", duration_s=3)
        funnel.genome_import_event(1, "genome_import_completed", kind="vcf", primary=True,
                                   sites_bucket="1M+", duration_s=120)
        funnel.genome_import_event(1, "genome_import_duplicate", kind="genome_bundle")
        funnel.nutrition_import_event(1, "nutrition_import_started", vendor="mfp", container="zip")
        funnel.nutrition_import_event(1, "nutrition_import_failed", vendor="mfp", container="zip",
                                      reason="encoding")
        funnel.nutrition_import_event(1, "nutrition_import_completed", vendor="cronometer",
                                      container="csv", rows_bucket="6-20", days_bucket="1-5",
                                      conflicts=False)
    o = outcomes(ev)
    check("bridge: started sends none, the rest one each", len(o) == 5, o)
    check("bridge: array failure keeps its code", o[0] == {"type": "genome_array", "outcome": "failed",
                                                           "code": "zip_contents", "duration_bucket": "<10s"}, o[0])
    check("bridge: vcf completed is genome_wgs", o[1]["type"] == "genome_wgs" and o[1]["outcome"] == "completed"
          and o[1]["duration_bucket"] == "1-10m", o[1])
    check("bridge: bundle duplicate", o[2]["type"] == "genome_wgs" and o[2]["outcome"] == "duplicate", o[2])
    check("bridge: nutrition failure code", o[3] == {"type": "nutrition", "outcome": "failed",
                                                     "code": "encoding"}, o[3])
    check("bridge: nutrition completed", o[4]["outcome"] == "completed", o[4])
    gen = [p for e, p in ev if e.startswith("genome_")]
    check("bridge: duration and code stay off the genome events",
          all("duration_s" not in p and "code" not in p for p in gen), gen)


# --- a. lab dedup ------------------------------------------------------------------

EARLIER = {"id": 9, "test_date": "2026-08-14", "lab_name": "Labcorp", "parser": "rules",
           "date_source": "report", "unread_count": 0}
EARLIER_ROWS = [
    {"biomarker_name": "LDL Cholesterol", "biomarker_category": "Lipids", "value": 4.2, "unit": "mmol/L",
     "reference_low": None, "reference_high": 3.0, "flag": "H", "value_comparator": None, "unresolved": None},
    {"biomarker_name": "CRP", "biomarker_category": "Inflammation", "value": 0.5, "unit": "mg/L",
     "reference_low": None, "reference_high": 5.0, "flag": None, "value_comparator": "<", "unresolved": None},
]


class DedupConn(base.FakeConn):
    """base.FakeConn, answering the dedup queries from `known`: the earlier
    report's sha256 and its (lab_name, test_date, date_source)."""
    sha = None
    lab_rows: list = []
    # The earlier report's stored rows: (canonical_id, biomarker_name, value),
    # and its marker_fingerprint (None: a report from before m171's column).
    markers: list = []
    fingerprint = None

    def execute(self, sql, params=()):
        flat = " ".join(sql.split())
        known_sha, lab_rows = DedupConn.sha, DedupConn.lab_rows

        class R:
            def __init__(self, one=None, many=None):
                self.one, self.many = one, many or []

            def fetchone(self):
                return self.one

            def fetchall(self):
                return self.many
        if "FROM blood_test_reports WHERE user_id = %s AND file_sha256" in flat:
            self.sql.append((flat, tuple(params)))
            return R({"id": 9} if known_sha and params[1] == known_sha and params[0] == 7 else None)
        if "SELECT id, lab_name FROM blood_test_reports" in flat:
            self.sql.append((flat, tuple(params)))
            return R(many=[r for r in lab_rows if params[0] == 7 and r["test_date"] == params[1]])
        if flat.startswith("SELECT id, test_date, lab_name, parser"):
            self.sql.append((flat, tuple(params)))
            return R(EARLIER if params == (9, 7) else None)
        if flat.startswith("SELECT marker_fingerprint FROM blood_test_reports"):
            self.sql.append((flat, tuple(params)))
            return R({"marker_fingerprint": DedupConn.fingerprint} if params == (9, 7) else None)
        if flat.startswith("SELECT r.canonical_id, r.biomarker_name, r.value, r.value_comparator"):
            self.sql.append((flat, tuple(params)))
            return R(many=[{"canonical_id": c, "biomarker_name": n, "value": v, "value_comparator": None}
                           for c, n, v in DedupConn.markers] if params == (9, 7) else [])
        if flat.startswith("SELECT r.biomarker_name"):
            self.sql.append((flat, tuple(params)))
            return R(many=EARLIER_ROWS if params == (9, 7) else [])
        return super().execute(sql, params)


class SeekFile(base.FakeFile):
    def __init__(self, content=b"%PDF-1.4 stub", filename="panel.pdf"):
        self.content, self.filename = content, filename

    async def seek(self, pos):
        pass


@contextlib.contextmanager
def lab(sha=None, lab_rows=(), markers=(), fingerprint=None, **harness_kw):
    DedupConn.sha, DedupConn.lab_rows, DedupConn.markers = sha, list(lab_rows), list(markers)
    DedupConn.fingerprint = fingerprint
    saved = base.FakeConn
    base.FakeConn = DedupConn
    saved_f = funnel.get_db_context
    try:
        with base.harness(base._rows(10), **harness_kw) as (conn, events):
            # funnel's `first` lookup answers from the same fake.
            funnel.get_db_context = up.get_db_context
            yield conn, events
    finally:
        base.FakeConn = saved
        funnel.get_db_context = saved_f


def tracked(content=b"%PDF-1.4 stub", filename="panel.pdf"):
    return asyncio.run(up.upload_blood_test_tracked(file=SeekFile(content, filename), user=base.FakeUser()))


def test_lab_key():
    k = lab_dedup.lab_key
    check("lab key: case, space, punctuation blind",
          k("LabCorp") == k("Labcorp") == k("lab corp") == k("Lab-Corp."), [k("LabCorp"), k("lab corp")])
    check("lab key: different labs differ", k("Quest Diagnostics") != k("Labcorp"))
    check("lab key: none for empty", k(None) is None and k("") is None and k(" - ") is None)


def test_same_file_is_already_imported_before_any_parse():
    pdf = b"%PDF-1.4 the same file"
    sha = hashlib.sha256(pdf).hexdigest()
    with lab(sha=sha) as (conn, events):
        calls = []
        real = up._parse_pdf_text

        async def counting(b):
            calls.append(1)
            return await real(b)
        up._parse_pdf_text = counting
        res = tracked(pdf)
    check("file dup: 200 with duplicate", res.duplicate is True and res.code == "already_imported", res)
    check("file dup: the earlier report", res.report_id == 9 and res.lab_name == "Labcorp"
          and res.test_date == "2026-08-14", res)
    check("file dup: matched by file", res.duplicate_match == "file")
    check("file dup: its stored rows, flagged first", [m.name for m in res.results] == ["LDL Cholesterol", "CRP"]
          and res.flagged_count == 1 and res.results[1].value_comparator == "<", res.results)
    check("file dup: nothing parsed", calls == [])
    check("file dup: nothing stored", conn.inserts("blood_test_reports") == [])
    o = outcomes(events)
    check("file dup: import_outcome duplicate", o and o[-1]["outcome"] == "duplicate"
          and o[-1]["type"] == "lab_pdf" and o[-1].get("first") is False, o)


def _stored_markers():
    """The harness panel as _store_blood_test stores it: (canonical_id,
    stored name, canonical value), from the same resolution path."""
    from backend.services import biomarker_registry as breg
    with base.harness([]) as _:
        rows = up._resolve_rule_rows(base._rows(10))
        pairs = up._new_marker_values(rows)
    out = []
    for (key, value, _c, _t), r in zip(pairs, rows):
        cid = key[3:] if key.startswith("id:") else None
        out.append((cid, breg.display_name_for_id(cid) or r["name"], value))
    return out


def test_same_lab_and_date_from_another_file_is_already_imported():
    # The harness's rule parse reads lab "Test Lab", date 2026-10-01: a
    # re-download of the same report, its values printed with one more
    # decimal place.
    same = [(c, n, round(v * 1.001, 3) if isinstance(v, float) else v) for c, n, v in _stored_markers()]
    with lab(lab_rows=[{"id": 9, "lab_name": "TEST  lab", "test_date": "2026-10-01"}],
             markers=same) as (conn, events):
        res = tracked(b"%PDF-1.4 a different file")
    check("lab+date dup: duplicate", res.duplicate is True and res.report_id == 9
          and res.duplicate_match == "lab_and_date", res)
    check("lab+date dup: nothing stored", conn.inserts("blood_test_reports") == []
          and conn.inserts("blood_test_results") == [])
    check("lab+date dup: the check excludes upload-dated reports",
          any("date_source <> 'upload'" in s for s, _ in conn.sql))
    check("lab+date dup: scoped to the person", all(7 in p for s, p in conn.sql
                                                    if "FROM blood_test_reports" in s and "WHERE" in s))
    o = outcomes(events)
    check("lab+date dup: import_outcome duplicate", o and o[-1]["outcome"] == "duplicate", o)


def test_another_panel_same_lab_and_date_is_stored():
    # A lipid panel already stored for the morning; this PDF is the blood
    # count drawn with it: 2 of its 10 markers shared.
    other = _stored_markers()[:2] + [("ldl", "LDL Cholesterol", 3.1), ("triglycerides", "Triglycerides", 1.2)]
    with lab(lab_rows=[{"id": 9, "lab_name": "Test Lab", "test_date": "2026-10-01"}], markers=other) as (conn, _):
        res = tracked(b"%PDF-1.4 the other panel")
    check("other panel: stored as a new report", res.duplicate is False and res.report_id == 42, res)
    check("other panel: its rows stored", len(conn.inserts("blood_test_results")) == 10)


def test_final_report_after_its_preliminary_is_stored():
    # The preliminary had 8 of the final's 10 results; the final adds 2.
    prelim = _stored_markers()[:8]
    with lab(lab_rows=[{"id": 9, "lab_name": "Test Lab", "test_date": "2026-10-01"}], markers=prelim) as (conn, _):
        res = tracked(b"%PDF-1.4 the final report")
    check("final after prelim: stored", res.duplicate is False and res.report_id == 42, res)


def test_fingerprint_is_compared_and_recorded():
    with base.harness([]) as _:
        fp = [list(m) for m in up._new_marker_values(up._resolve_rule_rows(base._rows(10)))]
    with lab(lab_rows=[{"id": 9, "lab_name": "Test Lab", "test_date": "2026-10-01"}],
             fingerprint=fp) as (conn, _):
        res = tracked(b"%PDF-1.4 re-download")
    check("fingerprint: the same report matches it", res.duplicate is True, res)
    amended = [m[:] for m in fp]
    amended[0][2] = "<"     # "<5.2" where the earlier report printed "5.2"
    with lab(lab_rows=[{"id": 9, "lab_name": "Test Lab", "test_date": "2026-10-01"}],
             fingerprint=amended) as (conn, _):
        res = tracked(b"%PDF-1.4 amended")
    check("fingerprint: a changed comparator is a new report", res.duplicate is False, res)
    upd = [p for s_, p in conn.sql if s_.startswith("UPDATE blood_test_reports SET file_sha256")]
    import json as _json
    check("fingerprint: recorded on the stored report",
          upd and upd[0][2:] == (42, 7) and len(_json.loads(upd[0][1])) == 10, upd)


def test_same_markers_different_values_is_stored():
    changed = [(c, n, v * 1.5 if isinstance(v, float) and n == "Glucose" or c == "glucose" else v)
               for c, n, v in _stored_markers()]
    with lab(lab_rows=[{"id": 9, "lab_name": "Test Lab", "test_date": "2026-10-01"}], markers=changed) as (conn, _):
        res = tracked(b"%PDF-1.4 a corrected report")
    check("changed value: stored", res.duplicate is False, res)


def test_same_report_rule():
    sr = lab_dedup.same_report
    new = [(f"id:m{i}", float(i + 1), None, None) for i in range(45)]
    check("rule: every marker on the earlier report", sr(new[:40], new))
    check("rule: a final (40 + 5 new) after its preliminary is not", not sr(new, new[:40]))
    check("rule: 1% relative", sr([("id:a", 5.2, None, None)], [("id:a", 5.204, None, None)])
          and not sr([("id:a", 5.2, None, None)], [("id:a", 5.4, None, None)]))
    check("rule: no absolute tolerance (troponin 0.03 vs 0.04)",
          not sr([("id:trop", 0.03, None, None)], [("id:trop", 0.04, None, None)]))
    check("rule: both zero is equal", sr([("id:a", 0.0, None, None)], [("id:a", 0.0, None, None)]))
    check("rule: zero and 0.004 differ", not sr([("id:a", 0.0, None, None)], [("id:a", 0.004, None, None)]))
    check("rule: comparator must match", not sr([("id:a", 0.5, "<", None)], [("id:a", 0.5, None, None)]))
    check("rule: text compared, case and space blind",
          sr([("name:hiv", None, None, "non  reactive")], [("name:hiv", None, None, "Non Reactive")]))
    check("rule: amended text (Negative to Positive) is new",
          not sr([("name:hcg", None, None, "positive")], [("name:hcg", None, None, "negative")]))
    check("rule: two blanks are not equal", not sr([("name:x", None, None, None)], [("name:x", None, None, None)]))
    check("rule: a text result never matches an earlier row without text",
          not sr([("name:hiv", None, None, "negative")], [("name:hiv", None, None, None)]))
    check("rule: empty never matches", not sr([], new))
    check("rule: printed-name key", lab_dedup.marker_key(None, "Vitamin  D") == "name:vitamin d")


def test_another_lab_same_date_is_stored_and_the_hash_recorded():
    pdf = b"%PDF-1.4 new report"
    with lab(lab_rows=[{"id": 9, "lab_name": "Quest", "test_date": "2026-10-01"}]) as (conn, events):
        res = tracked(pdf)
    check("new: stored", res.duplicate is False and res.code is None and res.report_id == 42, res)
    upd = [(s, p) for s, p in conn.sql if s.startswith("UPDATE blood_test_reports SET file_sha256")]
    check("new: the file's hash recorded on the new report",
          upd and upd[0][1][0] == hashlib.sha256(pdf).hexdigest() and upd[0][1][2:] == (42, 7), upd)
    o = outcomes(events)
    check("new: import_outcome completed", o and o[-1]["outcome"] == "completed"
          and o[-1].get("first") is True, o)


def test_upload_dated_report_never_matches_by_date():
    from datetime import datetime
    today = datetime.now().strftime("%Y-%m-%d")
    with lab(lab_rows=[{"id": 9, "lab_name": "Test Lab", "test_date": today}]) as (conn, _):
        real = up._parse_pdf_text

        async def undated(b):
            out = await real(b)
            out["test_date"] = None
            return out
        up._parse_pdf_text = undated
        res = tracked(b"%PDF-1.4 undated")
    check("undated: stored, not matched on the upload date", res.duplicate is False
          and res.test_date_from_upload is True, res)
    check("undated: no lab+date query", not any("SELECT id, lab_name" in s for s, _ in conn.sql))


def test_lab_failure_sends_a_coded_outcome():
    with lab() as (conn, events):
        try:
            tracked(b"not a pdf at all", "panel.pdf")
            err = None
        except HTTPException as e:
            err = e
    check("failed: not_a_pdf", getattr(err, "code", None) == "not_a_pdf", err)
    o = outcomes(events)
    check("failed: import_outcome failed with the code", o and o[-1]["outcome"] == "failed"
          and o[-1]["code"] == "not_a_pdf", o)
    rec = conn.inserts("lab_upload_failures")
    check("failed: recorded for the history, code and hash only",
          len(rec) == 1 and rec[0][1] == (7, "not_a_pdf", hashlib.sha256(b"not a pdf at all").hexdigest()), rec)
    check("failed: old failures pruned for this person only",
          any(s_.startswith("DELETE FROM lab_upload_failures WHERE user_id = %s") and p_ == (7,)
              for s_, p_ in conn.sql))


def test_busy_is_not_a_history_entry():
    with lab() as (conn, _):
        up._BLOOD_TEST_IN_FLIGHT.add(7)
        try:
            tracked(b"%PDF-1.4 busy")
        except HTTPException as e:
            check("busy: refused busy", e.code == "busy", e.code)
        finally:
            up._BLOOD_TEST_IN_FLIGHT.discard(7)
    check("busy: not recorded", conn.inserts("lab_upload_failures") == [])


def test_failures_api_is_scoped_and_hides_retried_files():
    from datetime import datetime
    seen = []

    class C:
        def execute(self, sql, params=()):
            seen.append((" ".join(sql.split()), params))

            class R:
                def fetchall(self):
                    return [{"id": 1, "error_code": "nothing_found", "created_at": datetime(2026, 10, 9, 8)}]
            return R()
    saved = up.get_db_context
    up.get_db_context = contextlib.contextmanager(lambda: (yield C()))
    try:
        out = up.list_lab_failures(user=ALICE)
    finally:
        up.get_db_context = saved
    sql, params = seen[0]
    check("failures api: scoped to the person", "f.user_id = %s" in sql and params == (7,), seen)
    check("failures api: a file imported later is left out", "r.file_sha256 = f.file_sha256" in sql
          and "r.user_id = f.user_id" in sql, sql)
    check("failures api: shape", out == {"failures": [{"id": 1, "error_code": "nothing_found",
                                                       "created_at": "2026-10-09T08:00:00"}]}, out)


def test_report_api_hides_the_hash():
    src = Path(ROOT, "backend/routers/blood_tests.py").read_text()
    check("report api: file_sha256 popped twice", src.count('pop("file_sha256", None)') == 2)
    check("report api: marker_fingerprint popped twice", src.count('pop("marker_fingerprint", None)') == 2)


# --- b. coded genome errors --------------------------------------------------------

app = FastAPI()
app.include_router(up.router)
app.add_exception_handler(CodedHTTPException, coded_error_response)
ALICE = User(email="alice@example.com", name="Alice", picture="", user_id=7)
app.dependency_overrides[require_auth] = lambda: ALICE
client = TestClient(app)


def _refused(fn, *a):
    try:
        fn(*a)
    except HTTPException as e:
        return e
    return None


def test_filename_and_content_refusals_are_coded():
    e = _refused(up._classify_dna_filename, "scan.dcm")
    check("genome: unknown name is unsupported_format", getattr(e, "code", None) == "unsupported_format", e)
    junk = TMP / "junk.zip"
    junk.write_bytes(b"PK\x03\x04" + b"\x00" * 40)
    e = _refused(up._resolve_by_content, junk, "array")
    check("genome: damaged zip", getattr(e, "code", None) == "damaged" and e.status_code == 400, e)
    mh = TMP / "mh.txt"
    mh.write_text("# MyHeritage DNA raw data.\nRSID,CHROMOSOME,POSITION,RESULT\n")
    e = _refused(up._resolve_by_content, mh, "array")
    check("genome: a refused vendor", getattr(e, "code", None) in ("refused_vendor", "unsupported_format"), e)
    big = TMP / "big.txt"
    with open(big, "wb") as f:
        f.truncate(up.MAX_ARRAY_UPLOAD_SIZE + 1)
    e = _refused(up._resolve_by_content, big, "array")
    check("genome: array too large", getattr(e, "code", None) == "too_large" and e.status_code == 413
          and e.detail == up.ARRAY_TOO_LARGE, e)


def test_no_room_names_no_figures():
    import shutil
    real = shutil.disk_usage
    shutil.disk_usage = lambda p: type("U", (), {"free": 10})()
    try:
        e = _refused(up._refuse_without_room, TMP, 10 ** 9, "vcf")
    finally:
        shutil.disk_usage = real
    check("genome: no_room is 507", getattr(e, "code", None) == "no_room" and e.status_code == 507, e)
    check("genome: no_room says no sizes", e is not None and "MB" not in e.detail, getattr(e, "detail", None))


def test_chunked_http_shapes():
    r = client.post("/api/upload/dna/chunked", json={"filename": "x.vcf.gz", "size": 0})
    check("chunked: empty file coded", r.status_code == 400 and r.json().get("code") == "empty_file", r.text)
    r = client.post("/api/upload/dna/chunked", json={"filename": "x.vcf.gz",
                                                     "size": up.MAX_GENOME_UPLOAD_SIZE + 1})
    check("chunked: too large coded", r.status_code == 413 and r.json().get("code") == "too_large", r.text)
    r = client.post("/api/upload/dna/chunked", json={"filename": "x.docx", "size": 10})
    check("chunked: unsupported coded", r.json().get("code") == "unsupported_format", r.text)
    r = client.put("/api/upload/dna/chunked/" + "0" * 32, params={"offset": 0}, content=b"x")
    check("chunked: a gone session is upload_interrupted (404)",
          r.status_code == 404 and r.json().get("code") == "upload_interrupted", r.text)
    s = client.post("/api/upload/dna/chunked", json={"filename": "x.vcf.gz", "size": 4}).json()
    r = client.put(f"/api/upload/dna/chunked/{s['session_id']}", params={"offset": 2}, content=b"ab")
    body = r.json()
    check("chunked: offset mismatch keeps detail.received", r.status_code == 409
          and body.get("code") == "offset_mismatch" and body["detail"]["received"] == 0, body)
    r = client.post(f"/api/upload/dna/chunked/{s['session_id']}/finish")
    body = r.json()
    check("chunked: early finish keeps its dict and is upload_interrupted", r.status_code == 400
          and body.get("code") == "upload_interrupted" and body["detail"]["size"] == 4, body)
    client.delete(f"/api/upload/dna/chunked/{s['session_id']}")


class JobsDB:
    def __init__(self, dup=None):
        self.statements, self.dup = [], dup

    def execute(self, sql, params=()):
        flat = " ".join(sql.split())
        self.statements.append((flat, tuple(params or ())))
        dup = self.dup

        class R:
            def fetchone(self):
                return dup if "file_sha256 = ?" in flat and "SELECT" in flat else None

            def fetchall(self):
                return []
        return R()

    def commit(self):
        pass


def test_duplicate_genome_is_coded_and_names_no_hash():
    db = JobsDB(dup={"id": "job-1", "status": "completed"})
    saved = up.get_db_context
    up.get_db_context = contextlib.contextmanager(lambda: (yield db))
    p = TMP / "dup.vcf"
    p.write_text("##fileformat=VCFv4.2\n")
    try:
        with captured_events():
            out = up._dispatch_dna_job(ALICE, "dup.vcf", p, "vcf", None)
    finally:
        up.get_db_context = saved
    check("dup genome: code", out.get("code") == "already_imported" and out["duplicate"] is True, out)
    check("dup genome: message has no hash or job id", out["message"] == "Already imported.", out)


def test_failed_job_writes_code_and_fixed_line():
    db = JobsDB()
    saved = up.get_db_context
    up.get_db_context = contextlib.contextmanager(lambda: (yield db))
    try:
        line = up._set_job_failed("job-2", "busy")
    finally:
        up.get_db_context = saved
    sql, params = db.statements[-1]
    check("job: one update with code, line, message", "error_code = ?" in sql and "status_line = ?" in sql
          and params[0] == "failed" and "busy" in params and params.count(line) == 2
          and line == up.GENOME_ERRORS["busy"][1], (sql, params))


def test_bundle_failure_never_echoes_the_error():
    from backend.services import genome_bundle as GB
    db = JobsDB()

    class FileRow(JobsDB):
        def execute(self, sql, params=()):
            flat = " ".join(sql.split())
            self.statements.append((flat, tuple(params or ())))

            class R:
                def fetchone(self):
                    return {"filename": "alex.genome.tar"} if "SELECT filename" in flat else None
            return R()
    db = FileRow()
    from backend import database as D
    saved = (up.get_db_context, GB.import_bundle, D.get_db_context)
    up.get_db_context = D.get_db_context = contextlib.contextmanager(lambda: (yield db))

    def boom(*a, **k):
        raise GB.BundleError("manifest lists /data/uploads/abc/secret.parquet but it is not in the bundle")
    GB.import_bundle = boom
    p = TMP / "b.genome.tar"
    p.write_bytes(b"x")
    try:
        with captured_events() as ev:
            up._process_genome_background("job-3", str(p), 7)
    finally:
        up.get_db_context, GB.import_bundle, D.get_db_context = saved
    writes = [prm for s, prm in db.statements if "error_code = ?" in s]
    check("bundle: coded failure written", writes and "malformed_input" in writes[-1], db.statements)
    check("bundle: no path or member in what the person reads",
          not any("secret" in str(prm) or "/data" in str(prm) for s, prm in db.statements), db.statements)
    o = outcomes(ev)
    check("bundle: import_outcome failed malformed_input", o and o[-1]["code"] == "malformed_input", o)


def test_a_failed_bundle_load_says_the_previous_genome_is_unchanged():
    """HUD-400: the .genome worker's generic failure carries the kept line."""
    from backend.services import genome_bundle as GB
    from backend import database as D

    class FileRow(JobsDB):
        def execute(self, sql, params=()):
            flat = " ".join(sql.split())
            self.statements.append((flat, tuple(params or ())))

            class R:
                def fetchone(self):
                    if "SELECT filename" in flat:
                        return {"filename": "alex.genome.tar"}
                    return {"job_id": "job-old"} if "FROM genome_sources" in flat else None
            return R()
    db = FileRow()
    saved = (up.get_db_context, GB.import_bundle, D.get_db_context)
    up.get_db_context = D.get_db_context = contextlib.contextmanager(lambda: (yield db))

    def boom(*a, **k):
        raise RuntimeError("the load rolled back")
    GB.import_bundle = boom
    p = TMP / "b-kept.genome.tar"
    p.write_bytes(b"x")
    try:
        with captured_events():
            up._process_genome_background("job-4", str(p), 7)
    finally:
        up.get_db_context, GB.import_bundle, D.get_db_context = saved
    writes = [prm for s, prm in db.statements if "error_code = ?" in s]
    want = f"{up.GENOME_ERRORS['error'][1]} {up.GENOME_KEPT}"
    check("bundle: a failed load's line says the previous genome is unchanged",
          writes and want in writes[-1] and "error" in writes[-1], writes)


def test_bundle_build_refusals_are_coded_and_worded():
    from backend.services import genome_bundle as GB
    from backend import database as D

    class FileRow(JobsDB):
        def execute(self, sql, params=()):
            flat = " ".join(sql.split())
            self.statements.append((flat, tuple(params or ())))

            class R:
                def fetchone(self):
                    return {"filename": "alex.genome.tar"} if "SELECT filename" in flat else None
            return R()

    for code, raised in (("wrong_build", "wrong_build"), ("unknown_build", "unknown_build"),
                         ("malformed_input", "surprise")):
        db = FileRow()
        saved = (up.get_db_context, GB.import_bundle, D.get_db_context)
        up.get_db_context = D.get_db_context = contextlib.contextmanager(lambda: (yield db))

        def boom(*a, _c=raised, **k):
            raise GB.BundleError("votes {'GRCh37': 5}", _c)
        GB.import_bundle = boom
        p = TMP / "b2.genome.tar"
        p.write_bytes(b"x")
        try:
            with captured_events() as ev:
                up._process_genome_background("job-4", str(p), 7)
        finally:
            up.get_db_context, GB.import_bundle, D.get_db_context = saved
        writes = [prm for s, prm in db.statements if "error_code = ?" in s]
        sentence = up.GENOME_BUNDLE_REFUSED.get(code, up.GENOME_BUNDLE_UNREADABLE)
        check(f"bundle {raised}: coded as {code} with its sentence",
              writes and code in writes[-1] and sentence in writes[-1], db.statements)
        o = outcomes(ev)
        check(f"bundle {raised}: import_outcome code {code}", o and o[-1]["code"] == code, o)


def test_job_view():
    v = up._job_view
    legacy = v({"status": "failed", "error_message": "psycopg2.errors.UndefinedColumn: column x", "error_code": None,
                "status_line": None})
    check("jobs: a legacy failure reads as the generic sentence", legacy["error_code"] == "error"
          and legacy["status_line"] == up.GENOME_ERRORS["error"][1]
          and legacy["error_message"] == legacy["status_line"], legacy)
    coded = v({"status": "failed", "error_message": "x", "error_code": "busy", "status_line": "Busy line."})
    check("jobs: a coded failure keeps its line", coded["error_code"] == "busy" and coded["status_line"] == "Busy line.")
    running = v({"status": "processing", "error_message": "Loading ~4,000,000 variants...",
                 "error_code": None, "status_line": None})
    check("jobs: a running job's line is its progress", running["status_line"] == "Loading ~4,000,000 variants..."
          and running["error_code"] is None, running)
    # HUD-512: legacy rows with NULL (or negative/malformed) progress counts
    # must coerce to >= 0 int rather than 500ing GET /api/upload/jobs{,/{id}}.
    null_prog = v({
        "id": "job-legacy", "job_type": "genome", "status": "completed",
        "filename": "old.genome.tar.gz", "progress_current": None, "progress_total": None,
        "error_message": "Complete", "created_at": "2026-01-28T17:18:22",
        "started_at": "2026-01-28T17:33:49", "completed_at": None,
        "error_code": None, "status_line": None,
    })
    parsed = up.UploadJob(**null_prog)
    check("jobs: NULL progress counts coerce to 0", parsed.progress_current == 0 and parsed.progress_total == 0, parsed)
    neg_prog = v({
        "id": "job-neg", "job_type": "genome", "status": "failed",
        "filename": "bad.genome", "progress_current": -4, "progress_total": None,
        "error_message": "Traceback: secret", "created_at": "2026-01-28T17:18:22",
        "started_at": None, "completed_at": None, "error_code": None, "status_line": None,
    })
    parsed_neg = up.UploadJob(**neg_prog)
    check("jobs: negative/NULL failed row clamps to 0 and scrubs error",
          parsed_neg.progress_current == 0 and parsed_neg.progress_total == 0
          and parsed_neg.error_code == "error" and "secret" not in (parsed_neg.status_line or ""),
          parsed_neg)

    # End-to-end HTTP check: GET /api/upload/jobs and GET /api/upload/jobs/{id}
    # return 200 when legacy NULL-progress rows sit beside an active job.
    fake_rows = [
        {
            "id": "job-live", "job_type": "genome", "status": "processing",
            "filename": "new.genome.tar.gz", "progress_current": 500_000, "progress_total": 5_000_000,
            "error_message": "Loading: 500,000/5,000,000", "created_at": "2026-12-05T18:31:14",
            "started_at": "2026-12-05T18:31:14", "completed_at": None,
            "error_code": None, "status_line": None,
        },
        {
            "id": "job-legacy", "job_type": "vcf", "status": "completed",
            "filename": "old.vcf", "progress_current": None, "progress_total": None,
            "error_message": "Done", "created_at": "2026-01-28T17:18:22",
            "started_at": "2026-01-28T17:33:49", "completed_at": None,
            "error_code": None, "status_line": None,
        },
    ]

    class FakeJobsConn:
        def execute(self, sql, params=()):
            class R:
                def fetchall(self_inner):
                    return fake_rows
                def fetchone(self_inner):
                    return next((r for r in fake_rows if r["id"] == params[0]), None)
            return R()

    saved_ctx = up.get_db_context
    app = FastAPI()
    app.include_router(up.router)
    app.dependency_overrides[require_auth] = lambda: User(user_id="1", email="u@example.com", name="Test", picture="")
    up.get_db_context = contextlib.contextmanager(lambda: (yield FakeJobsConn()))
    try:
        client = TestClient(app)
        resp = client.get("/api/upload/jobs")
        body = resp.json() if resp.status_code == 200 else resp.text
        check("jobs HTTP: list 200 with legacy NULL progress rows",
              resp.status_code == 200 and len(body) == 2
              and body[0]["id"] == "job-live"
              and body[0]["progress_current"] == 500_000
              and body[0]["progress_total"] == 5_000_000
              and body[0]["status_line"] == "Loading: 500,000/5,000,000"
              and body[1]["id"] == "job-legacy"
              and body[1]["progress_current"] == 0
              and body[1]["progress_total"] == 0,
              f"status={resp.status_code} body={body}")
        one = client.get("/api/upload/jobs/job-legacy")
        one_body = one.json() if one.status_code == 200 else one.text
        check("jobs HTTP: single legacy NULL job returns 200 with 0/0",
              one.status_code == 200 and one_body["id"] == "job-legacy"
              and one_body["progress_current"] == 0 and one_body["progress_total"] == 0,
              f"status={one.status_code} body={one_body}")
    finally:
        up.get_db_context = saved_ctx

    fields = up.UploadJob.model_fields
    check("jobs: fields added, none dropped", {"error_code", "status_line", "error_message", "progress_current"}
          <= set(fields))


def test_a_failed_load_says_the_previous_genome_is_unchanged():
    """HUD-400: a load is one transaction, so a failed one keeps the genome
    the person had, and the line says so; only when there is one this job
    didn't write. A database error adds nothing."""
    base = up._genome_text("error")

    def fake(primary_job, has_variants=False, boom=False):
        class C:
            def execute(self, q, params=()):
                if boom:
                    raise RuntimeError("db down")
                class R:
                    def fetchone(self_inner):
                        if "genome_sources" in q:
                            return None if primary_job is None else {"job_id": primary_job}
                        return (1,) if has_variants else None
                return R()
        return contextlib.contextmanager(lambda: (yield C()))

    saved = up.get_db_context
    try:
        cases = [(("job-old",), "job-new", f"{base} {up.GENOME_KEPT}", "another job's genome stays"),
                 (("job-new",), "job-new", base, "this job's own genome committed"),
                 ((None,), "job-new", base, "a first import"),
                 ((None, True), "job-new", f"{base} {up.GENOME_KEPT}", "a genome from before genome_sources"),
                 ((None, True, True), "job-new", base, "a database error")]
        for args, job, want, name in cases:
            up.get_db_context = fake(*args)
            got = up._genome_kept_line(7, job, base)
            check(f"kept line: {name}", got == want, got)
    finally:
        up.get_db_context = saved
    check("kept line: plain copy", up.GENOME_KEPT == "Your previous genome is unchanged.")


def test_every_genome_code_has_copy_without_placeholders_leaking():
    for code in up.GENOME_ERRORS:
        text = up._genome_text(code)
        check(f"copy: {code} renders", text and ("{" not in text or code in ("refused_vendor", "too_large")), text)


def test_vcf_preflight_codes():
    class FakeVCF:
        def __init__(self, samples, chroms):
            self.samples, self._chroms = samples, chroms
            self.raw_header = ""

        def __iter__(self):
            return iter([type("V", (), {"CHROM": c})() for c in self._chroms])

        def close(self):
            pass
    cases = [((["A", "B"], ["chr1"]), "multi_sample"), (([], ["chr1"]), "no_sample"),
             ((["A"], []), "no_variants"), ((["A"], ["NC_000001.11"]), "chrom_names")]
    for (samples, chroms), want in cases:
        try:
            up._preflight_vcf("x.vcf", lambda p: FakeVCF(samples, chroms), lambda m: None)
            got = None
        except up.VCFRejected as e:
            got = e.code
        check(f"vcf: {want}", got == want, got)
        check(f"vcf: {want} has fixed copy", "{" not in up.GENOME_ERRORS[want][1])

    def unreadable(p):
        raise OSError("htslib: /data/uploads/x.vcf: bad magic")
    try:
        up._preflight_vcf("x.vcf", unreadable, lambda m: None)
    except up.VCFRejected as e:
        check("vcf: unreadable is malformed_input", e.code == "malformed_input")


def test_annotation_status_lines_are_fixed():
    import types
    from backend import database as D
    lines = []
    saved = (up._update_job_status, D.get_db_connection, D.release_thread_connection,
             sys.modules.get("pipeline.snpedia_client"), sys.modules.get("pipeline.clinvar_client"))

    class Conn:
        def commit(self):
            pass

        def release(self):
            pass

    def boom():
        raise RuntimeError("relation /data/secret does not exist")
    sys.modules["pipeline.snpedia_client"] = types.SimpleNamespace(annotate_variants_from_snpedia=boom)
    sys.modules["pipeline.clinvar_client"] = types.SimpleNamespace(annotate_variants_from_clinvar=boom)
    up._update_job_status = lambda conn, job_id, status, error_message=None, **k: lines.append(error_message)
    D.get_db_connection = lambda: Conn()
    D.release_thread_connection = lambda: None
    try:
        up._run_annotations("a@example.com", "job-9")
    finally:
        (up._update_job_status, D.get_db_connection, D.release_thread_connection) = saved[:3]
        for name, mod in (("pipeline.snpedia_client", saved[3]), ("pipeline.clinvar_client", saved[4])):
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
    check("annotations: fixed sentences only", up.ANNOTATION_STATUS["annotation_snpedia"] in lines
          and up.ANNOTATION_STATUS["annotation_clinvar"] in lines, lines)
    check("annotations: no exception text", not any("secret" in (l or "") or "Error" in (l or "") for l in lines),
          lines)


# --- c. Strong ---------------------------------------------------------------------

STRONG_HEADER = ("Workout #;Date;Workout Name;Duration (sec);Exercise Name;Set Order;Weight (kg);Reps;RPE;"
                 "Distance (meters);Seconds;Notes;Workout Notes\n")


def _strong(content: bytes, name="strong.csv"):
    with captured_events() as ev:
        saved_db = up.get_db_context
        up.get_db_context = contextlib.contextmanager(lambda: (yield JobsDB()))
        try:
            r = client.post("/api/upload/workout", files={"file": (name, io.BytesIO(content), "text/csv")})
        finally:
            up.get_db_context = saved_db
    return r, outcomes(ev)


def test_strong_refusals_are_coded():
    r, o = _strong(b"a,b\n1,2\n", "export.txt")
    check("strong: not a csv", r.status_code == 400 and r.json().get("code") == "unsupported_format", r.text)
    check("strong: outcome failed", o and o[-1] == {"type": "workouts", "outcome": "failed",
                                                    "code": "unsupported_format", "duration_bucket": "<10s"}, o)
    r, o = _strong(b"Date,Food,Calories\n2026-01-01,apple,95\n")
    check("strong: someone else's csv", r.status_code == 400 and r.json().get("code") == "unsupported_format"
          and "KeyError" not in r.text and "Workout #" not in r.text, r.text)
    r, o = _strong(STRONG_HEADER.encode())
    check("strong: no workouts", r.status_code == 400 and r.json().get("code") == "nothing_found", r.text)
    check("strong: copy is fixed", r.json().get("detail") == up.STRONG_ERRORS["nothing_found"][1], r.text)


# --- migrations --------------------------------------------------------------------

def test_migrations():
    sys.path.insert(0, os.path.join(ROOT, "backend", "migrations"))
    import m171_blood_report_file_sha256 as m171
    import m172_upload_job_error_code as m172

    class Rec:
        def __init__(self):
            self.sql, self.commits = [], 0

        def execute(self, sql, params=()):
            self.sql.append(" ".join(sql.split()))

        def commit(self):
            self.commits += 1
    a, b = Rec(), Rec()
    m171.migrate(a)
    m172.migrate(b)
    check("m171: version", m171.MIGRATION_VERSION == 171)
    check("m171: column and per-person indexes", any("ADD COLUMN IF NOT EXISTS file_sha256 TEXT" in s for s in a.sql)
          and any("(user_id, file_sha256)" in s for s in a.sql) and any("(user_id, test_date)" in s for s in a.sql), a.sql)
    check("m172: version", m172.MIGRATION_VERSION == 172)
    check("m172: both columns", any("error_code TEXT" in s for s in b.sql)
          and any("status_line TEXT" in s for s in b.sql), b.sql)
    check("m172: lab_upload_failures, owner column, no filename",
          any("CREATE TABLE IF NOT EXISTS lab_upload_failures" in s and "user_id INTEGER NOT NULL" in s
              and "filename" not in s for s in b.sql), b.sql)
    # mcp_server/test_table_registry.py enforces the registration; this names it.
    src = Path(ROOT, "mcp_server/dna_server.py").read_text()
    owned = src.split("_SQL_OWNED_TABLES = {", 1)[1].split("}", 1)[0]
    check("m172: lab_upload_failures behind the SQL reader policy", '"lab_upload_failures"' in owned)


def _run():
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    for t in tests:
        print(t.__name__)
        try:
            t()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            failures.append(f"{t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{'all passed' if not failures else f'{len(failures)} failed: {failures}'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
