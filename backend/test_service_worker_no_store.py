#!/usr/bin/env python3
"""/sw.js is served with no-store and a JavaScript type (HUD-320).

The service worker that shows web push notifications has a fixed name, like
index.html. A copy cached at Cloudflare or in the browser keeps an old worker
running, so the SPA catch-all serves it with the same no-store headers as
index.html. Other build files keep their default caching.

`python backend/test_service_worker_no_store.py`.
"""

import os
import pathlib
import sys
import tempfile
import types

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda *a, **k: None
    sys.modules["sentry_sdk"] = fake
    for name in ("sentry_sdk.integrations", "sentry_sdk.integrations.fastapi",
                 "sentry_sdk.integrations.starlette", "sentry_sdk.integrations.logging"):
        mod = types.ModuleType(name)
        for attr in ("FastApiIntegration", "StarletteIntegration", "LoggingIntegration"):
            setattr(mod, attr, lambda *a, **k: None)
        sys.modules[name] = mod

# A build directory of our own, set before main.py reads FRONTEND_DIST_DIR.
_TMP = tempfile.TemporaryDirectory()
DIST = pathlib.Path(_TMP.name) / "dist"
(DIST / "assets").mkdir(parents=True)
(DIST / "index.html").write_text("<!doctype html><title>x</title>")
(DIST / "sw.js").write_text("self.addEventListener('push', () => {});")
(DIST / "favicon.svg").write_text("<svg/>")
os.environ["FRONTEND_DIST_DIR"] = str(DIST)

from fastapi.testclient import TestClient  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def test_sw_is_no_store():
    from backend.main import app
    client = TestClient(app, raise_server_exceptions=False)
    r = client.get("/sw.js")
    cc = r.headers.get("cache-control", "")
    check("/sw.js answers 200 with the worker", r.status_code == 200 and "addEventListener" in r.text, r.status_code)
    check("/sw.js is no-store", "no-store" in cc and "no-cache" in cc, cc)
    check("/sw.js is JavaScript", r.headers.get("content-type", "").startswith("text/javascript"),
          r.headers.get("content-type"))
    f = client.get("/favicon.svg")
    check("other build files keep default caching", f.status_code == 200 and "no-store" not in f.headers.get("cache-control", ""))
    i = client.get("/gratitude")
    icc = i.headers.get("cache-control", "")
    check("the SPA fallback revalidates without blocking bfcache", "no-cache" in icc and "no-store" not in icc, icc)


def _run():
    try:
        test_sw_is_no_store()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("test raised", False, repr(e))
    finally:
        _TMP.cleanup()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
