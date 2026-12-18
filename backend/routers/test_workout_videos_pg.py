#!/usr/bin/env python3
"""Workout exercise & set videos on a real Postgres (HUD-504).

Tests m251 (`workout_videos`), prepare/complete/list/reassign/delete routes,
R2 magic-byte verification and rejection cleanup, set-delete -> set_id NULL
preservation, workout-delete R2 cleanup, cross-user tenant isolation, and
exercise-level + alias video listing. All values are synthetic.

`WORKOUT_VIDEOS_TEST_DATABASE_URL` names a superuser login on a local throwaway
cluster; it creates and drops `hh_workout_videos_test`. Unset under
./scripts/test.sh (FULLDNA_TEST_SUITE=1) it reports and exits 0; unset anywhere
else it fails.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))

URL = os.environ.get("WORKOUT_VIDEOS_TEST_DATABASE_URL", "")
if not URL:
    if os.environ.get("FULLDNA_TEST_SUITE") == "1":
        print("needs WORKOUT_VIDEOS_TEST_DATABASE_URL; run in CI or scripts/pg-suite.sh")
        sys.exit(0)
    print("FAIL: WORKOUT_VIDEOS_TEST_DATABASE_URL is not set. This test needs a throwaway Postgres.")
    sys.exit(1)

import psycopg2  # noqa: E402
from psycopg2.extensions import parse_dsn  # noqa: E402
from fastapi import HTTPException  # noqa: E402

TEST_DB = "hh_workout_videos_test"
_dsn = parse_dsn(URL)
if _dsn.get("host", "") not in ("localhost", "127.0.0.1", "::1") or \
        _dsn.get("hostaddr") not in (None, "127.0.0.1", "::1"):
    sys.exit("FAIL: WORKOUT_VIDEOS_TEST_DATABASE_URL must be a local throwaway cluster.")
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    if os.environ.get(_var):
        sys.exit(f"FAIL: {_var} is set; unset it so the URL alone decides where this connects.")
DB_URL = (f"postgresql://{_dsn.get('user', 'postgres')}"
          + (f":{_dsn['password']}" if _dsn.get("password") else "")
          + f"@{_dsn.get('host')}:{_dsn.get('port', '5432')}/{TEST_DB}")

TMP = Path(tempfile.mkdtemp(prefix="workout_videos_pg_test_"))
os.environ["DATABASE_URL"] = DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "workout-videos-test")
os.environ["UPLOAD_DIR"] = str(TMP / "uploads")
os.environ["WIKI_IMAGES_DIR"] = str(TMP / "uploads" / "wiki-images")
os.environ["EMAIL_KICK"] = "0"
os.environ["R2_ACCOUNT_ID"] = "acct0123456789abcdef"
os.environ["R2_WORKOUT_VIDEOS_BUCKET"] = "autome-workout-videos-test"
os.environ["R2_ACCESS_KEY_ID"] = "test-access-key"
os.environ["R2_SECRET_ACCESS_KEY"] = "test-secret-key"

A_ID, B_ID = 5041, 5042
failures: list[str] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


def _admin():
    c = psycopg2.connect(URL)
    c.autocommit = True
    return c


def sql(q: str, params=None):
    c = psycopg2.connect(DB_URL)
    c.autocommit = True
    cur = c.cursor()
    cur.execute(q, params)
    out = cur.fetchall() if cur.description else None
    c.close()
    return out


@contextmanager
def conn_ctx():
    from backend.database import ConnectionWrapper
    raw = psycopg2.connect(DB_URL)

    class W(ConnectionWrapper):
        def close(self):
            raw.close()
    w = W(raw)
    try:
        yield w
    finally:
        w.close()


class _FakeR2Store:
    """In-memory R2 stub for testing complete/head/range/delete without network."""
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []

    def put(self, key: str, data: bytes) -> None:
        self.objects[key] = data

    def head_object(self, key: str, *, cfg=None):
        data = self.objects.get(key)
        if data is None:
            return None
        return {"content_length": len(data), "content_type": "video/mp4", "etag": "etag1"}

    def get_object_range(self, key: str, start_byte: int = 0, end_byte: int = 15, *, cfg=None):
        data = self.objects.get(key)
        if data is None:
            return None
        return data[start_byte:end_byte + 1]

    def delete_object(self, key: str, *, cfg=None):
        self.deleted.append(key)
        self.objects.pop(key, None)
        return True

    def delete_objects_with_failures(self, keys: list[str], *, cfg=None):
        removed = 0
        failed: list[str] = []
        seen: set[str] = set()
        for k in keys:
            if not k or k in seen:
                continue
            seen.add(k)
            if k in self.fail_delete_keys:
                failed.append(k)
                continue
            self.deleted.append(k)
            self.objects.pop(k, None)
            removed += 1
        return removed, failed

    def delete_objects_best_effort(self, keys: list[str], *, cfg=None):
        removed, _ = self.delete_objects_with_failures(keys, cfg=cfg)
        return removed


def _install_fake_r2():
    from backend.services import r2_storage
    fake = _FakeR2Store()
    fake.fail_delete_keys = set()
    saved = (
        r2_storage.head_object,
        r2_storage.get_object_range,
        r2_storage.delete_object,
        r2_storage.delete_objects_best_effort,
        r2_storage.delete_objects_with_failures,
    )
    r2_storage.head_object = fake.head_object
    r2_storage.get_object_range = fake.get_object_range
    r2_storage.delete_object = fake.delete_object
    r2_storage.delete_objects_best_effort = fake.delete_objects_best_effort
    r2_storage.delete_objects_with_failures = fake.delete_objects_with_failures

    def restore():
        (r2_storage.head_object, r2_storage.get_object_range,
         r2_storage.delete_object, r2_storage.delete_objects_best_effort,
         r2_storage.delete_objects_with_failures) = saved

    return fake, restore


def _patch_ctx():
    from backend.routers import workout_videos as WV
    from backend.routers import workouts_logging as WL

    @contextmanager
    def ctx():
        with conn_ctx() as c:
            yield c

    saved_wv, saved_wl = WV.get_db_context, WL.get_db_context
    WV.get_db_context = ctx
    WL.get_db_context = ctx

    def restore():
        WV.get_db_context = saved_wv
        WL.get_db_context = saved_wl

    return WV, WL, restore


def _raises_http(fn, status: int) -> bool:
    try:
        fn()
        return False
    except HTTPException as e:
        return e.status_code == status


def test_1_schema():
    cols = dict(sql("SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_name = 'workout_videos'"))
    expected = {
        "user_id", "id", "workout_id", "set_id", "exercise_name", "r2_key",
        "thumb_r2_key", "content_type", "size_bytes", "duration_seconds",
        "width", "height", "original_filename", "status", "created_at",
    }
    check("m251 creates workout_videos with expected columns", set(cols) == expected, cols)
    pk = sql("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
             "WHERE conrelid = 'public.workout_videos'::regclass AND contype = 'p'")
    check("keyed on (user_id, id)", pk and pk[0][0] == "PRIMARY KEY (user_id, id)", pk)


def test_2_prepare_complete_list_reassign_and_isolation():
    WV, WL, restore_ctx = _patch_ctx()
    fake, restore_r2 = _install_fake_r2()
    user_a = SimpleNamespace(user_id=A_ID)
    user_b = SimpleNamespace(user_id=B_ID)
    try:
        w_id = sql(
            "INSERT INTO manual_workouts (user_id, name, start_time, status) "
            "VALUES (%s, 'Leg Day', '2026-11-28T10:00:00+00:00', 'completed') RETURNING id",
            (A_ID,),
        )[0][0]
        s1 = sql(
            "INSERT INTO manual_sets (user_id, workout_id, exercise_name, set_order, set_type, weight_kg, reps) "
            "VALUES (%s, %s, 'Back Squat', 1, 'working', 100.0, 5) RETURNING id",
            (A_ID, w_id),
        )[0][0]
        s2 = sql(
            "INSERT INTO manual_sets (user_id, workout_id, exercise_name, set_order, set_type, weight_kg, reps) "
            "VALUES (%s, %s, 'Back Squat', 2, 'working', 110.0, 5) RETURNING id",
            (A_ID, w_id),
        )[0][0]

        # 1. Set-level video upload (prepare -> R2 put -> complete)
        prep = WV.prepare_workout_video(
            w_id,
            WV.VideoPrepareRequest(
                set_id=s1,
                content_type="video/mp4",
                size_bytes=2048,
                original_filename="../evil/squat_set1.mp4",
                thumb_size_bytes=512,
            ),
            user=user_a,
        )
        vid1 = prep["video_id"]
        check("prepare returns presigned video + thumbnail PUT URLs",
              "X-Amz-Signature=" in prep["upload_url"] and "X-Amz-Signature=" in prep.get("thumb_upload_url", ""),
              prep)

        # Look up server-generated R2 keys and simulate browser upload
        row = sql("SELECT r2_key, thumb_r2_key, original_filename, status FROM workout_videos WHERE id = %s", (vid1,))[0]
        check("r2_key is opaque per-user path and filename sanitized",
              row[0] == f"u/{A_ID}/workouts/{w_id}/{vid1}.mp4"
              and row[1] == f"u/{A_ID}/workouts/{w_id}/{vid1}.jpg"
              and row[2] == "squat_set1.mp4"
              and row[3] == "pending",
              row)

        fake.put(row[0], b"\x00\x00\x00\x18ftypisom" + b"\x00" * 2036)
        fake.put(row[1], b"\xff\xd8\xff\xe0" + b"\x00" * 508)

        done = WV.complete_workout_video(
            w_id,
            vid1,
            WV.VideoCompleteRequest(duration_seconds=18.4, width=1080, height=1920, has_thumbnail=True),
            user=user_a,
        )
        check("complete flips to ready and returns presigned playback + thumb URLs",
              done["set_id"] == s1 and done["exercise_name"] == "Back Squat"
              and done["size_bytes"] == 2048 and done["duration_seconds"] == 18.4
              and "X-Amz-Signature=" in (done["video_url"] or "")
              and "X-Amz-Signature=" in (done["thumbnail_url"] or ""),
              done)

        # 2. Disguised HTML file rejected on complete and deleted from R2 + DB
        bad_prep = WV.prepare_workout_video(
            w_id,
            WV.VideoPrepareRequest(
                set_id=None,
                exercise_name="Back Squat",
                content_type="video/mp4",
                size_bytes=128,
            ),
            user=user_a,
        )
        bad_vid = bad_prep["video_id"]
        bad_key = sql("SELECT r2_key FROM workout_videos WHERE id = %s", (bad_vid,))[0][0]
        fake.put(bad_key, b"<!DOCTYPE html><html><script>alert(1)</script></html>")
        check("complete rejects disguised HTML with 400",
              _raises_http(
                  lambda: WV.complete_workout_video(w_id, bad_vid, WV.VideoCompleteRequest(), user=user_a),
                  400,
              ))
        check("rejected upload removed from R2 and DB",
              bad_key in fake.deleted and bad_key not in fake.objects
              and sql("SELECT count(*) FROM workout_videos WHERE id = %s", (bad_vid,))[0][0] == 0)

        # 3. Cross-user isolation: user B cannot prepare, list, reassign, or delete user A's workout/video
        check("user B cannot prepare video on user A's workout",
              _raises_http(
                  lambda: WV.prepare_workout_video(
                      w_id, WV.VideoPrepareRequest(set_id=s1, content_type="video/mp4", size_bytes=100), user=user_b),
                  404,
              ))
        check("user B cannot list user A's workout videos",
              _raises_http(lambda: WV.list_workout_videos(w_id, user=user_b), 404))
        check("user B cannot reassign user A's video",
              _raises_http(
                  lambda: WV.reassign_workout_video(w_id, vid1, WV.VideoReassignRequest(set_id=None), user=user_b),
                  404,
              ))
        check("user B cannot delete user A's video",
              _raises_http(lambda: WV.delete_workout_video(w_id, vid1, user=user_b), 404))
        check("user B sees zero videos on Back Squat exercise listing",
              WV.list_exercise_videos("Back Squat", user=user_b)["videos"] == [])

        # 4. Reassign video from set 1 -> set 2 -> exercise-level (None) -> back to set 2
        moved = WV.reassign_workout_video(w_id, vid1, WV.VideoReassignRequest(set_id=s2), user=user_a)
        check("reassign moves video to set 2", moved["set_id"] == s2, moved)
        moved_ex = WV.reassign_workout_video(w_id, vid1, WV.VideoReassignRequest(set_id=None), user=user_a)
        check("reassign moves video to exercise-level (set_id=None)",
              moved_ex["set_id"] is None and moved_ex["exercise_name"] == "Back Squat", moved_ex)
        moved_back = WV.reassign_workout_video(w_id, vid1, WV.VideoReassignRequest(set_id=s2), user=user_a)
        check("reassign moves video back to set 2", moved_back["set_id"] == s2, moved_back)

        # 5. Exercise listing includes set context (weight_kg, reps, workout_date)
        ex_list = WV.list_exercise_videos("Back Squat", user=user_a)
        check("exercise video listing returns video with set context",
              len(ex_list["videos"]) == 1
              and ex_list["videos"][0]["id"] == vid1
              and ex_list["videos"][0]["weight_kg"] == 110.0
              and ex_list["videos"][0]["reps"] == 5,
              ex_list)

        # 6. Deleting set 2 preserves the video at exercise-level (set_id -> NULL)
        WL.delete_set(w_id, s2, user=user_a)
        after_set_del = WV.list_workout_videos(w_id, user=user_a)["videos"]
        check("deleting a set preserves its video with set_id = None",
              len(after_set_del) == 1 and after_set_del[0]["set_id"] is None,
              after_set_del)

        # 7. Deleting the workout cascades workout_videos rows and deletes R2 objects
        WL.delete_workout(w_id, user=user_a)
        check("deleting workout removes DB rows and deletes video + thumb from R2",
              sql("SELECT count(*) FROM workout_videos WHERE id = %s", (vid1,))[0][0] == 0
              and row[0] in fake.deleted and row[1] in fake.deleted,
              fake.deleted)
    finally:
        restore_r2()
        restore_ctx()


def test_3_security_hardening_quotas_pending_expiry_and_edges():
    WV, WL, restore_ctx = _patch_ctx()
    fake, restore_r2 = _install_fake_r2()
    user_a = SimpleNamespace(user_id=A_ID)
    from backend.middleware import rate_limit
    rate_limit._counter._hits.clear()
    try:
        w_id = sql(
            "INSERT INTO manual_workouts (user_id, name, start_time, status) "
            "VALUES (%s, 'Hardening Session', '2026-11-29T10:00:00+00:00', 'completed') RETURNING id",
            (A_ID,),
        )[0][0]
        s1 = sql(
            "INSERT INTO manual_sets (user_id, workout_id, exercise_name, set_order, set_type, weight_kg, reps) "
            "VALUES (%s, %s, 'Back Squat', 1, 'working', 120.0, 3) RETURNING id",
            (A_ID, w_id),
        )[0][0]

        # 1. PATCH on a pending video must return 404 (cannot mint presigned URLs before verification)
        p_pend = WV.prepare_workout_video(
            w_id,
            WV.VideoPrepareRequest(set_id=s1, content_type="video/mp4", size_bytes=1024),
            user=user_a,
        )
        vid_pend = p_pend["video_id"]
        pend_key = sql("SELECT r2_key FROM workout_videos WHERE id = %s", (vid_pend,))[0][0]
        fake.put(pend_key, b"<!--ftyp--><html><script>alert(1)</script></html>")
        check("PATCH on pending video returns 404",
              _raises_http(
                  lambda: WV.reassign_workout_video(w_id, vid_pend, WV.VideoReassignRequest(set_id=None), user=user_a),
                  404,
              ))
        # Polyglot header is rejected on complete and cleaned up
        check("complete rejects <!--ftyp polyglot with 400",
              _raises_http(
                  lambda: WV.complete_workout_video(w_id, vid_pend, WV.VideoCompleteRequest(), user=user_a),
                  400,
              ))
        check("polyglot upload removed from R2 and DB",
              pend_key in fake.deleted and sql("SELECT count(*) FROM workout_videos WHERE id = %s", (vid_pend,))[0][0] == 0)

        # 2. Expired pending row is rejected on complete AND reaped on prepare
        p_exp = WV.prepare_workout_video(
            w_id,
            WV.VideoPrepareRequest(set_id=s1, content_type="video/mp4", size_bytes=1024),
            user=user_a,
        )
        vid_exp = p_exp["video_id"]
        exp_key = sql("SELECT r2_key FROM workout_videos WHERE id = %s", (vid_exp,))[0][0]
        fake.put(exp_key, b"\x00\x00\x00\x18ftypisom" + b"\x00" * 1012)
        sql("UPDATE workout_videos SET created_at = NOW() - INTERVAL '2 hours' WHERE id = %s", (vid_exp,))
        check("complete rejects expired pending upload with 400",
              _raises_http(
                  lambda: WV.complete_workout_video(w_id, vid_exp, WV.VideoCompleteRequest(), user=user_a),
                  400,
              ))
        check("expired pending upload cleaned up from R2 and DB on complete",
              exp_key in fake.deleted and sql("SELECT count(*) FROM workout_videos WHERE id = %s", (vid_exp,))[0][0] == 0)

        p_reap = WV.prepare_workout_video(
            w_id,
            WV.VideoPrepareRequest(set_id=s1, content_type="video/mp4", size_bytes=1024),
            user=user_a,
        )
        vid_reap = p_reap["video_id"]
        reap_key = sql("SELECT r2_key FROM workout_videos WHERE id = %s", (vid_reap,))[0][0]
        fake.put(reap_key, b"\x00\x00\x00\x18ftypisom" + b"\x00" * 1012)
        sql("UPDATE workout_videos SET created_at = NOW() - INTERVAL '2 hours' WHERE id = %s", (vid_reap,))
        # Calling prepare reaps expired pending row and deletes its R2 key
        p_fresh = WV.prepare_workout_video(
            w_id,
            WV.VideoPrepareRequest(set_id=s1, content_type="video/mp4", size_bytes=1024, thumb_size_bytes=256),
            user=user_a,
        )
        check("prepare reaps expired pending row and deletes R2 object",
              reap_key in fake.deleted
              and sql("SELECT count(*) FROM workout_videos WHERE id = %s", (vid_reap,))[0][0] == 0)

        # 3. Corrupt thumbnail fallback: video still completes as ready, thumbnail_url is None, bad thumb deleted
        vid_fresh = p_fresh["video_id"]
        fresh_vkey, fresh_tkey = sql(
            "SELECT r2_key, thumb_r2_key FROM workout_videos WHERE id = %s", (vid_fresh,)
        )[0]
        fake.put(fresh_vkey, b"\x00\x00\x00\x18ftypisom" + b"\x00" * 1012)
        fake.put(fresh_tkey, b"<html>not a jpeg</html>")
        res_bad_thumb = WV.complete_workout_video(
            w_id,
            vid_fresh,
            WV.VideoCompleteRequest(duration_seconds=20000.0, width=720, height=1280, has_thumbnail=True),
            user=user_a,
        )
        check("corrupt thumbnail drops thumb cleanly, clamps >4h duration, and keeps video ready",
              res_bad_thumb["video_url"] is not None
              and res_bad_thumb["thumbnail_url"] is None
              and res_bad_thumb["duration_seconds"] is None
              and fresh_tkey in fake.deleted,
              res_bad_thumb)

        # 4. Alias resolution on list_exercise_videos ("Squat (Barbell)" -> "Back Squat")
        alias_res = WV.list_exercise_videos("Squat (Barbell)", user=user_a)
        check("exercise video listing resolves exercise aliases",
              any(v["id"] == vid_fresh for v in alias_res["videos"]), alias_res)

        # 5. Direct DELETE /log/{workout_id}/videos/{video_id}
        del_res = WV.delete_workout_video(w_id, vid_fresh, user=user_a)
        check("direct DELETE removes DB row and R2 object",
              del_res["status"] == "deleted"
              and fresh_vkey in fake.deleted
              and sql("SELECT count(*) FROM workout_videos WHERE id = %s", (vid_fresh,))[0][0] == 0)

        # 6. 20-video per-workout cap (400) and 5 GB per-user quota (413)
        for i in range(WV.MAX_VIDEOS_PER_WORKOUT):
            sql(
                "INSERT INTO workout_videos "
                "(user_id, id, workout_id, set_id, exercise_name, r2_key, content_type, size_bytes, status) "
                "VALUES (%s, %s, %s, %s, 'Back Squat', %s, 'video/mp4', 1000, 'ready')",
                (A_ID, f"00000000-0000-0000-0000-{i:012d}", w_id, s1, f"u/{A_ID}/workouts/{w_id}/c{i}.mp4"),
            )
        check("prepare enforces 20-video per-workout cap with 400",
              _raises_http(
                  lambda: WV.prepare_workout_video(
                      w_id, WV.VideoPrepareRequest(set_id=s1, content_type="video/mp4", size_bytes=1024), user=user_a),
                  400,
              ))
        sql("DELETE FROM workout_videos WHERE user_id = %s", (A_ID,))

        # 5 GB quota check on prepare (413)
        sql(
            "INSERT INTO workout_videos "
            "(user_id, id, workout_id, set_id, exercise_name, r2_key, content_type, size_bytes, status) "
            "VALUES (%s, '11111111-1111-1111-1111-111111111111', %s, %s, 'Back Squat', %s, 'video/mp4', %s, 'ready')",
            (A_ID, w_id, s1, f"u/{A_ID}/workouts/{w_id}/big.mp4", WV.MAX_USER_VIDEO_BYTES - 500),
        )
        check("prepare enforces 5 GB per-user quota with 413",
              _raises_http(
                  lambda: WV.prepare_workout_video(
                      w_id, WV.VideoPrepareRequest(set_id=s1, content_type="video/mp4", size_bytes=1000), user=user_a),
                  413,
              ))
        # Complete also re-checks quota if another upload completed in between
        p_race = WV.prepare_workout_video(
            w_id, WV.VideoPrepareRequest(set_id=s1, content_type="video/mp4", size_bytes=400), user=user_a,
        )
        race_vid = p_race["video_id"]
        race_key = sql("SELECT r2_key FROM workout_videos WHERE id = %s", (race_vid,))[0][0]
        fake.put(race_key, b"\x00\x00\x00\x18ftypisom" + b"\x00" * 988)  # 1000 bytes > remaining 500
        check("complete re-checks 5 GB per-user quota and cleans up with 413",
              _raises_http(
                  lambda: WV.complete_workout_video(w_id, race_vid, WV.VideoCompleteRequest(), user=user_a),
                  413,
              ))
        check("quota-rejected complete removes R2 object and pending row",
              race_key in fake.deleted
              and sql("SELECT count(*) FROM workout_videos WHERE id = %s", (race_vid,))[0][0] == 0)

        # 7. Unconfigured R2: 503 on prepare, configured=False on list
        saved_bkt = os.environ.pop("R2_WORKOUT_VIDEOS_BUCKET", None)
        try:
            check("unconfigured R2 returns 503 on prepare",
                  _raises_http(
                      lambda: WV.prepare_workout_video(
                          w_id, WV.VideoPrepareRequest(set_id=s1, content_type="video/mp4", size_bytes=100), user=user_a),
                      503,
                  ))
            listed = WV.list_workout_videos(w_id, user=user_a)
            check("unconfigured R2 reports configured=False on list", listed["configured"] is False, listed)
        finally:
            if saved_bkt is not None:
                os.environ["R2_WORKOUT_VIDEOS_BUCKET"] = saved_bkt

        # 8. Registry membership checks
        from backend.services import account_data
        from mcp_server import dna_server
        check("workout_videos registered in _SQL_OWNED_TABLES", "workout_videos" in dna_server._SQL_OWNED_TABLES)
        check("workout_videos registered in account_data.BY_USER_ID and DICTIONARY",
              "workout_videos" in account_data.BY_USER_ID and "workout_videos" in account_data.DICTIONARY)

        WL.delete_workout(w_id, user=user_a)
    finally:
        restore_r2()
        restore_ctx()


def test_4_account_deletion_retries_failed_r2_cleanup():
    fake, restore_r2 = _install_fake_r2()
    from backend.services import account_data
    from backend.services.account_data import Effects
    C_ID = 5043
    try:
        sql("INSERT INTO users (id, email) VALUES (%s, 'c@videos.test')", (C_ID,))
        sql("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', 'c@videos.test', TRUE)", (C_ID,))
        w_id = sql(
            "INSERT INTO manual_workouts (user_id, name, start_time, status) "
            "VALUES (%s, 'Delete Me', '2026-11-30T10:00:00+00:00', 'completed') RETURNING id",
            (C_ID,),
        )[0][0]
        v_key = f"u/{C_ID}/workouts/{w_id}/clip.mp4"
        t_key = f"u/{C_ID}/workouts/{w_id}/clip.jpg"
        sql(
            "INSERT INTO workout_videos "
            "(user_id, id, workout_id, exercise_name, r2_key, thumb_r2_key, content_type, size_bytes, status) "
            "VALUES (%s, '22222222-2222-2222-2222-222222222222', %s, 'Back Squat', %s, %s, 'video/mp4', 1000, 'ready')",
            (C_ID, w_id, v_key, t_key),
        )
        fake.put(v_key, b"\x00" * 16)
        fake.put(t_key, b"\x00" * 16)
        # Simulate R2 failing to delete the thumbnail on first attempt
        fake.fail_delete_keys.add(t_key)

        alerts: list[str] = []
        fx = Effects(
            revoke_provider=lambda s, t: "revoked",
            disconnect_tenant=lambda uid: "removed",
            drop_reader_role=lambda uid: "dropped",
            delete_analytics_person=lambda a: "deleted",
            delete_r2_objects=fake.delete_objects_with_failures,
            refresh_views=lambda: {"v_test": True},
            alert=lambda msg: alerts.append(msg),
            notify=False,
        )
        with conn_ctx() as conn:
            did = account_data.request_deletion(conn, C_ID)
        account_data._run_deletion(conn_ctx, did, fx)
        row1 = sql("SELECT status, context, error, steps FROM account_deletions WHERE id = %s", (did,))[0]
        check("failed R2 object deletion marks account deletion failed, retains context, and alerts",
              row1[0] == "failed" and row1[1] is not None and "r2_objects" in (row1[2] or "")
              and any("r2_objects" in a for a in alerts),
              (row1, alerts))

        # Retry succeeds once R2 recovers
        fake.fail_delete_keys.clear()
        account_data._run_deletion(conn_ctx, did, fx)
        row2 = sql("SELECT status, context, error FROM account_deletions WHERE id = %s", (did,))[0]
        check("retry completes R2 deletion, clears context, and marks account deletion done",
              row2[0] == "done" and row2[1] is None and row2[2] is None and t_key in fake.deleted,
              row2)
    finally:
        restore_r2()


def _run() -> int:
    c = _admin()
    c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    c.cursor().execute(f"CREATE DATABASE {TEST_DB}")
    c.close()
    try:
        from backend import database
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            database._get_pool()
        bad = [line for line in log.getvalue().splitlines() if "failed" in line.lower()]
        check("schema and every migration bootstrap, m251 included", not bad, bad)
        check("m251 is recorded", sql("SELECT count(*) FROM schema_migrations WHERE version = 251")[0][0] == 1)
        for uid, email in ((A_ID, "a@videos.test"), (B_ID, "b@videos.test")):
            sql("INSERT INTO users (id, email) VALUES (%s, %s)", (uid, email))
            sql("INSERT INTO user_identities (user_id, provider, email, is_primary) VALUES (%s, 'google', %s, TRUE)",
                (uid, email))
        for name, fn in sorted(globals().items()):
            if name.startswith("test_") and callable(fn):
                print(f"\n{name}")
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()
                    check(f"{name} raised", False, repr(e))
    finally:
        try:
            from backend import database
            if database._pool is not None:
                database._pool.closeall()
                database._pool = None
        except Exception:  # noqa: BLE001
            pass
        try:
            c = _admin()
            c.cursor().execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
            c.close()
        except Exception as e:  # noqa: BLE001
            print(f"  (cleanup: {e})")
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
