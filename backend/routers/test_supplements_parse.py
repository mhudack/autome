#!/usr/bin/env python3
"""The two supplement quick-add routes, called for real (HUD-492).

`POST /api/supplements/parse-text` and `POST /api/supplements/scan-label`
answered 500 in production from the day they shipped: both imported a module
that doesn't exist, inside the route function, and no test ever called
either past its first line (HUD-491). These call them through the app, with
only the model stubbed, so an error anywhere on the path fails here.

No database, no network, no model: `extract_text` and `extract_with_images`
are replaced, and the person is on their own connection so no fallback cap
is read. Every value is made up.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="supplements_parse_test_"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test")
os.environ["UPLOAD_DIR"] = str(TMP)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from backend.auth.dependencies import require_auth, User  # noqa: E402
from backend.errors import CodedHTTPException, coded_error_response  # noqa: E402
from backend.middleware import rate_limit  # noqa: E402
from backend.routers import supplements as R  # noqa: E402
from backend.services import claude_channel as CC  # noqa: E402
from backend.services import claude_extract as CE  # noqa: E402
from backend.services import supplement_label as SL  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:400]}"))
    if not cond:
        failures.append(name)


app = FastAPI()
app.add_exception_handler(CodedHTTPException, coded_error_response)
app.include_router(R.router)


# As backend/main.py answers these two for every route. If the route turned
# one into a 502 of its own, the checks below would see that instead.
@app.exception_handler(CC.ClaudeNotConnected)
async def _not_connected(request, exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=409, content={"detail": str(exc), "code": "claude_not_connected"})


@app.exception_handler(CC.ClaudeBusy)
async def _busy(request, exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=429, content={"detail": str(exc), "code": "claude_busy"},
                        headers={"Retry-After": "30"})


_n = {"uid": 9000}


def _fresh_user():
    """A new person per test, so one test's calls never meet another's rate limit."""
    _n["uid"] += 1
    return User(email=f"p{_n['uid']}@example.com", name="P", picture="", user_id=_n["uid"])


current = {"user": _fresh_user()}
app.dependency_overrides[require_auth] = lambda: current["user"]
client = TestClient(app, raise_server_exceptions=False)

REPLY = json.dumps({
    "name": "Magnesium Glycinate", "brand": "Synthetic Labs", "kind": "supplement", "form": "capsule",
    "dose_amount": 200, "dose_unit": "mg", "frequency": "daily", "timing": "evening",
    "notes": "with food", "made_up_key": "dropped",
})
calls: list[dict] = []
SL.on_shared_fallback = lambda uid: False          # their own connection: no cap, no database


def _stub(reply=REPLY, raises=None):
    calls.clear()

    async def extract_text(prompt, text, **kw):
        calls.append({"fn": "extract_text", "prompt": prompt, "text": text, **kw})
        if raises:
            raise raises
        return reply

    async def extract_with_images(prompt, images, **kw):
        calls.append({"fn": "extract_with_images", "prompt": prompt, "images": images, **kw})
        if raises:
            raise raises
        return reply
    CE.extract_text, CE.extract_with_images = extract_text, extract_with_images


def _png(size=(120, 80)) -> bytes:
    buf = io.BytesIO()
    Image.effect_noise(size, 64).convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def test_parse_text_returns_the_parsed_supplement():
    current["user"] = _fresh_user()
    _stub()
    r = client.post("/api/supplements/parse-text", json={"text": "  magnesium glycinate 200mg at night  "})
    check("parse-text answers 200", r.status_code == 200, (r.status_code, r.text[:300]))
    got = r.json()
    check("with exactly what the reply parser makes of the model's answer", got == SL.parse_reply(REPLY), got)
    check("the fields a form is prefilled from",
          got.get("name") == "Magnesium Glycinate" and got.get("brand") == "Synthetic Labs"
          and got.get("kind") == "supplement" and got.get("form") == "capsule"
          and got.get("evening_amount") == 200.0 and got.get("evening_dose") == "200 mg"
          and got.get("morning_dose") is None and got.get("dose_unit") == "mg"
          and got.get("timing") == "evening" and got.get("frequency") == "daily" and got.get("notes") == "with food",
          got)
    check("and nothing the model added on its own", "made_up_key" not in got)
    c = calls[0] if calls else {}
    check("the model was asked once, through the tool-less text extractor", len(calls) == 1 and c.get("fn") == "extract_text")
    check("with the person's text, trimmed, as data beside the fixed prompt",
          c.get("text") == "magnesium glycinate 200mg at night" and c.get("prompt") == SL.TEXT_PROMPT, c)
    check("for that person, on Haiku, under the buffered timeout cap, counted under the shared quick-add feature",
          c.get("user_id") == current["user"].user_id and c.get("model") == CE.MODEL_HAIKU
          and c.get("timeout_ms") == CC.cap_buffered_timeout(None) and c.get("feature") == SL.TEXT_FEATURE == SL.FEATURE,
          {k: v for k, v in c.items() if k not in ("prompt", "text")})


def test_parse_text_refuses_what_it_should():
    current["user"] = _fresh_user()
    _stub()
    r = client.post("/api/supplements/parse-text", json={"text": "   "})
    check("empty text: 422 empty, and the model isn't asked",
          r.status_code == 422 and r.json().get("code") == "empty" and calls == [], (r.status_code, r.text[:200]))
    r = client.post("/api/supplements/parse-text", json={"text": "x" * (SL.MAX_TEXT + 1)})
    check("over the length limit: 422, and the model isn't asked", r.status_code == 422 and calls == [],
          (r.status_code, r.text[:200]))
    _stub(reply="I can't help with that.")
    r = client.post("/api/supplements/parse-text", json={"text": "vitamin d"})
    check("a reply that isn't the JSON asked for: 422 unreadable, with our own wording",
          r.status_code == 422 and r.json().get("code") == "unreadable" and SL.TEXT_UNREADABLE in r.text
          and "can't help" not in r.text, (r.status_code, r.text[:300]))
    _stub(reply=json.dumps({"brand": "No Name Given"}))
    r = client.post("/api/supplements/parse-text", json={"text": "vitamin d"})
    check("a reply with no name: 422 unreadable", r.status_code == 422 and r.json().get("code") == "unreadable")


def test_parse_text_maps_runner_errors():
    for exc, status, code in ((CC.ClaudeChannelUnavailable("down"), 503, "claude_unavailable"),
                              (CC.ClaudeChannelError("secret detail from the run"), 502, "claude_failed"),
                              (RuntimeError("secret detail from a bug"), 502, "claude_failed")):
        current["user"] = _fresh_user()
        _stub(raises=exc)
        r = client.post("/api/supplements/parse-text", json={"text": "vitamin d"})
        check(f"{type(exc).__name__}: {status} {code}",
              r.status_code == status and r.json().get("code") == code, (r.status_code, r.text[:200]))
        check(f"{type(exc).__name__}: the answer carries none of the exception's text", "secret detail" not in r.text)
    # main.py answers these two for every route (429 claude_busy, 409
    # claude_not_connected); the route must let them through untouched.
    import inspect
    src = inspect.getsource(R.parse_supplement_text)
    check("ClaudeBusy and ClaudeNotConnected are re-raised for main.py's handlers, before the catch-alls",
          "except (ClaudeBusy, ClaudeNotConnected):\n        raise" in src
          and src.index("except (ClaudeBusy, ClaudeNotConnected)") < src.index("except ClaudeChannelUnavailable"))
    current["user"] = _fresh_user()
    _stub(raises=CC.ClaudeNotConnected("connect first"))
    r = client.post("/api/supplements/parse-text", json={"text": "vitamin d"})
    check("so the person is told to connect (409 claude_not_connected), not that Claude 'couldn't read that'",
          r.status_code == 409 and r.json().get("code") == "claude_not_connected", (r.status_code, r.text[:200]))
    check("main.py still registers a handler for each",
          "@app.exception_handler(_ClaudeNotConnected)" in (ROOT / "backend" / "main.py").read_text()
          and "@app.exception_handler(_ClaudeBusy)" in (ROOT / "backend" / "main.py").read_text())


def test_parse_text_is_rate_limited_per_person_and_capped_on_the_shared_connection():
    current["user"] = _fresh_user()
    _stub()
    lim = rate_limit.USER_LIMITS[("POST", "/api/supplements/parse-text")]
    codes = [client.post("/api/supplements/parse-text", json={"text": "vitamin d"}).status_code
             for _ in range(lim.requests + 1)]
    check(f"the {lim.requests + 1}th call in the window is a 429 with Retry-After, and the model was asked {lim.requests} times",
          codes[:-1] == [200] * lim.requests and codes[-1] == 429 and len(calls) == lim.requests, (codes[-3:], len(calls)))

    current["user"] = _fresh_user()
    _stub()
    saved = (SL.on_shared_fallback, SL.reserve_fallback_call, R.get_db_context)
    asked = []
    import contextlib

    @contextlib.contextmanager
    def no_db():
        yield None
    SL.on_shared_fallback = lambda uid: True
    SL.reserve_fallback_call = lambda conn, uid, feature=None: asked.append((uid, feature)) or False
    R.get_db_context = no_db
    try:
        r = client.post("/api/supplements/parse-text", json={"text": "vitamin d"})
    finally:
        SL.on_shared_fallback, SL.reserve_fallback_call, R.get_db_context = saved
    check("on the shared connection with the day's cap used up, the model isn't asked",
          calls == [] and asked == [(current["user"].user_id, SL.FEATURE)], (asked, calls))
    check("and the answer is 429 claude_busy with the cap's own wording",
          r.status_code == 429 and r.json().get("code") == "claude_busy" and r.json().get("detail") == R._SCAN_CAPPED,
          (r.status_code, r.text[:200]))


def test_scan_label_is_rate_limited_capped_and_lets_connection_errors_through():
    current["user"] = _fresh_user()
    _stub()
    png = _png()
    lim = rate_limit.USER_LIMITS[("POST", "/api/supplements/scan-label")]
    rs = [client.post("/api/supplements/scan-label", files={"file": ("label.png", png, "image/png")})
          for _ in range(lim.requests + 1)]
    codes = [r.status_code for r in rs]
    check(f"scan-label: the {lim.requests + 1}th call in the window is a 429 with Retry-After, and the model was asked {lim.requests} times",
          codes[:-1] == [200] * lim.requests and codes[-1] == 429 and rs[-1].headers.get("retry-after")
          and len(calls) == lim.requests, (codes[-3:], len(calls)))

    current["user"] = _fresh_user()
    _stub()
    saved = (SL.on_shared_fallback, SL.reserve_fallback_call, R.get_db_context)
    asked = []
    import contextlib

    @contextlib.contextmanager
    def no_db():
        yield None
    SL.on_shared_fallback = lambda uid: True
    SL.reserve_fallback_call = lambda conn, uid, feature=None: asked.append((uid, feature)) or False
    R.get_db_context = no_db
    try:
        r = client.post("/api/supplements/scan-label", files={"file": ("label.png", png, "image/png")})
    finally:
        SL.on_shared_fallback, SL.reserve_fallback_call, R.get_db_context = saved
    check("scan-label on the shared connection with the cap used up: the model isn't asked, 429 claude_busy",
          calls == [] and asked == [(current["user"].user_id, SL.FEATURE)] and r.status_code == 429
          and r.json().get("code") == "claude_busy", (asked, r.status_code, r.text[:200]))

    current["user"] = _fresh_user()
    _stub(raises=CC.ClaudeNotConnected("connect first"))
    r = client.post("/api/supplements/scan-label", files={"file": ("label.png", png, "image/png")})
    check("scan-label lets ClaudeNotConnected through: 409, not a 502 'couldn't read the label'",
          r.status_code == 409 and r.json().get("code") == "claude_not_connected", (r.status_code, r.text[:200]))


def test_scan_label_returns_the_extracted_fields():
    current["user"] = _fresh_user()
    _stub()
    png = _png()
    r = client.post("/api/supplements/scan-label", files={"file": ("label.png", png, "image/png")},
                    data={"note": "the blue bottle"})
    check("scan-label answers 200", r.status_code == 200, (r.status_code, r.text[:300]))
    check("with the parsed fields", r.json() == SL.parse_reply(REPLY) and r.json().get("name") == "Magnesium Glycinate",
          r.text[:300])
    c = calls[0] if calls else {}
    check("the model was asked once, through the tool-less image extractor",
          len(calls) == 1 and c.get("fn") == "extract_with_images")
    imgs = c.get("images") or []
    sent, media = imgs[0] if imgs else (b"", "")
    check("with one image: a re-encoded JPEG, not the uploaded bytes (HUD-492)",
          len(imgs) == 1 and media == "image/jpeg" and sent != png
          and Image.open(io.BytesIO(sent)).format == "JPEG" and len(Image.open(io.BytesIO(sent)).getexif()) == 0,
          (len(imgs), media))
    check("the note rides in the prompt, fenced as data", c.get("prompt") == SL.photo_prompt("the blue bottle")
          and "the blue bottle" in c.get("prompt", ""))
    check("for that person, on Haiku, counted under the quick-add feature",
          c.get("user_id") == current["user"].user_id and c.get("model") == CE.MODEL_HAIKU
          and c.get("feature") == SL.FEATURE and c.get("timeout_ms") == CC.cap_buffered_timeout(None))


def test_scan_label_refuses_what_it_should():
    current["user"] = _fresh_user()
    _stub()
    r = client.post("/api/supplements/scan-label", files={"file": ("label.png", b"this is not an image", "image/png")})
    check("a file that isn't an image, whatever it is named: 415, and the model isn't asked",
          r.status_code == 415 and calls == [], (r.status_code, r.text[:200]))
    calls.clear()
    r = client.post("/api/supplements/scan-label", files={"file": ("label.png", b"", "image/png")})
    check("an empty upload: 400", r.status_code == 400 and calls == [], (r.status_code, r.text[:200]))
    from backend.services import supplement_images
    calls.clear()
    r = client.post("/api/supplements/scan-label",
                    files={"file": ("big.png", b"\x89PNG\r\n\x1a\n" + b"0" * supplement_images.MAX_IMAGE_BYTES, "image/png")})
    check("over 5 MB: 413", r.status_code == 413 and calls == [], (r.status_code, r.text[:200]))
    # A real PNG signature and header declaring 13,000 x 13,000, no pixels.
    import struct
    import zlib

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)
    bomb = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 13000, 13000, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b""))
    calls.clear()
    r = client.post("/api/supplements/scan-label", files={"file": ("bomb.png", bomb, "image/png")})
    check("a small file declaring 169 megapixels: refused with a 4xx, and the model isn't asked",
          r.status_code == 415 and calls == [], (r.status_code, r.text[:200]))
    calls.clear()
    r = client.post("/api/supplements/scan-label", files={"file": ("label.png", _png(), "image/png")},
                    data={"note": "x" * (SL.MAX_TEXT + 1)})
    check("a note over the limit: 422", r.status_code == 422 and calls == [], (r.status_code, r.text[:200]))
    current["user"] = _fresh_user()
    _stub(raises=CC.ClaudeChannelUnavailable("down"))
    r = client.post("/api/supplements/scan-label", files={"file": ("label.png", _png(), "image/png")})
    check("the runner unavailable: 503 claude_unavailable",
          r.status_code == 503 and r.json().get("code") == "claude_unavailable", (r.status_code, r.text[:200]))
    current["user"] = _fresh_user()
    _stub(reply="no label here")
    r = client.post("/api/supplements/scan-label", files={"file": ("label.png", _png(), "image/png")})
    check("a reply that isn't the JSON asked for: 422 unreadable",
          r.status_code == 422 and r.json().get("code") == "unreadable" and SL.UNREADABLE in r.text,
          (r.status_code, r.text[:200]))


def _run() -> int:
    saved = (CE.extract_text, CE.extract_with_images, SL.on_shared_fallback)
    try:
        for name, fn in sorted(globals().items()):
            if name.startswith("test_") and callable(fn):
                print(name)
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()
                    check(f"{name} raised", False, repr(e))
    finally:
        CE.extract_text, CE.extract_with_images, SL.on_shared_fallback = saved
        import shutil
        shutil.rmtree(TMP, ignore_errors=True)
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
