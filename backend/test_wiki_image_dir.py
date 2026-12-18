"""Pasted wiki images resolve to one directory, on the volume, in both readers.

Two things went wrong here and this covers both.

**They were stored inside the git checkout.** WIKI_IMAGES_DIR defaulted to
`<repo>/data/wiki-images`, and on the server the repo IS `/data/FullDNA` — a
working tree. Re-cloning it took every pasted image, while the pages kept
markdown pointing at files that no longer existed. Every image referenced by
a wiki block was a 404 by the time anyone looked; the ones pasted before
Aug 3 2026 are gone. They live with the other uploads now.

**Two readers, one directory.** The backend writes them and
mcp_server/dna_server.py reads the bytes back to inline them for the model.
Those are separate constants in separate files with a comment between them
saying they must agree, which is exactly the arrangement that drifts.

`python backend/test_wiki_image_dir.py`.
"""

import importlib
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp_server"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")


def _resolve(env):
    """(backend dir, mcp dir) under a given environment."""
    old = {k: os.environ.get(k) for k in ("WIKI_IMAGES_DIR", "UPLOAD_DIR")}
    try:
        for k in old:
            os.environ.pop(k, None)
        for k, v in env.items():
            os.environ[k] = v
        import backend.routers.wiki as w
        import dna_server as d
        importlib.reload(w)
        importlib.reload(d)
        return str(w.WIKI_IMAGES_DIR), str(d.WIKI_IMAGES_DIR)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_the_two_readers_agree():
    with tempfile.TemporaryDirectory() as uploads:
        backend_dir, mcp_dir = _resolve({"UPLOAD_DIR": uploads})
        assert backend_dir == mcp_dir, (
            f"the backend writes images to {backend_dir} and the MCP server "
            f"reads them from {mcp_dir}")


def test_images_go_with_the_uploads_not_into_the_checkout():
    with tempfile.TemporaryDirectory() as uploads:
        backend_dir, _ = _resolve({"UPLOAD_DIR": uploads})
        assert backend_dir.startswith(os.path.realpath(uploads)), backend_dir
        assert "FullDNA/data/wiki-images" not in backend_dir


def test_an_explicit_setting_still_wins():
    with tempfile.TemporaryDirectory() as pinned:
        backend_dir, mcp_dir = _resolve({"WIKI_IMAGES_DIR": pinned})
        assert backend_dir == os.path.realpath(pinned)
        assert mcp_dir == os.path.realpath(pinned)


def test_a_local_checkout_keeps_its_images_beside_the_repo():
    """No /data/uploads on a laptop, so the repo-relative path stays."""
    backend_dir, mcp_dir = _resolve({"UPLOAD_DIR": "/nonexistent-upload-root"})
    assert backend_dir.endswith(os.path.join("data", "wiki-images"))
    assert backend_dir == mcp_dir


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0




# ─── The route that serves them ──────────────────────────────────────────
#
# It 404'd for every image on the server and nothing said so. These exercise
# the handler against real files rather than reasoning about it.

def _client_and_dir(grants=()):
    """The app, with auth stubbed and images pointed at a temp directory."""
    import types
    try:
        import sentry_sdk  # noqa: F401
    except ImportError:
        fake = types.ModuleType("sentry_sdk")
        fake.init = lambda *a, **k: None
        sys.modules["sentry_sdk"] = fake
        for name in ("sentry_sdk.integrations", "sentry_sdk.integrations.fastapi",
                     "sentry_sdk.integrations.starlette", "sentry_sdk.integrations.logging"):
            mod = types.ModuleType(name)
            for attr in ("FastApiIntegration", "StarletteIntegration", "LoggingIntegration"):
                setattr(mod, attr, lambda *a, **k: None)
            sys.modules[name] = mod

    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.auth.dependencies import require_auth, User

    app.dependency_overrides[require_auth] = lambda: User(
        email="alice@example.com", name="Alex", picture="", user_id=ME)
    # backend.main binds WIKI_IMAGES_DIR by value at import, and the reload
    # tests above rebind the copy in routers.wiki. The route reads main's, so
    # that is the one to write into — otherwise the file lands somewhere the
    # handler never looks and the test "fails" on its own setup.
    import backend.main as m
    _stub_grants(grants)
    return TestClient(app), m.WIKI_IMAGES_DIR


ME, SOMEONE_ELSE = 1, 2


def _stub_grants(grants):
    """Stand in for the wiki_images grant table.

    The route reads it through `get_db_context`, imported inside the handler,
    so replacing the module attribute is enough. There is no database in this
    test and there does not need to be — what is being checked is whether the
    handler asks the question at all.
    """
    import contextlib
    import backend.database as db

    class _Conn:
        def execute(self, sql, params=()):
            assert "wiki_images" in sql, sql
            filename, user_id = params
            hit = (filename, user_id) in grants
            return type("R", (), {"fetchone": lambda _self: (1,) if hit else None})()

    @contextlib.contextmanager
    def _ctx():
        yield _Conn()

    db.get_db_context = _ctx


PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000d4944415478da63fccfc0500f0004850180" "84a98c21000000004945"
    "4e44ae426082")


def test_the_route_returns_the_bytes_of_a_file_that_exists():
    name = "a" * 64 + ".png"
    client, images_dir = _client_and_dir(grants={(name, ME)})
    target = images_dir / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(PNG)
    try:
        r = client.get(f"/wiki-images/{name}")
        assert r.status_code == 200, f"{r.status_code}: {r.text[:120]}"
        assert r.content == PNG
    finally:
        target.unlink(missing_ok=True)


def test_someone_elses_image_is_a_404_even_with_the_url():
    """The finding: a session was the whole check.

    Names are content hashes, so a URL had to leak first — and they leak, in
    page markdown and in referrers, which is what put the anonymous version of
    this on the first audit. 404 rather than 403, so the answer does not
    confirm the file exists for somebody else.
    """
    name = "c" * 64 + ".png"
    client, images_dir = _client_and_dir(grants={(name, SOMEONE_ELSE)})
    target = images_dir / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(PNG)
    try:
        r = client.get(f"/wiki-images/{name}")
        assert r.status_code == 404, f"{r.status_code}: readable without a grant"
    finally:
        target.unlink(missing_ok=True)


def test_a_missing_file_is_a_404_not_a_500():
    client, _images = _client_and_dir()
    r = client.get("/wiki-images/" + "b" * 64 + ".png")
    assert r.status_code == 404


def test_a_traversing_name_cannot_escape_the_directory():
    """A dotted name must not reach a file outside the image directory.

    Note what this can and cannot show: an HTTP client normalises `..` out of
    a path before it is sent, so `/wiki-images/../../etc/passwd` leaves as
    `/etc/passwd` and lands on the SPA catch-all — 200, an HTML page, and
    nothing to do with this route. The encoded forms are the ones that
    actually arrive here.
    """
    client, images_dir = _client_and_dir()
    outside = images_dir.parent / "escaped.txt"
    outside.write_text("SECRET")
    try:
        for name in ("..%2Fescaped.txt", "..%2f..%2fetc%2fpasswd",
                     "%2e%2e%2Fescaped.txt", "sub%2Fdir%2Fx.png"):
            r = client.get(f"/wiki-images/{name}")
            assert b"SECRET" not in r.content, f"{name} escaped the directory"
            assert b"root:" not in r.content, f"{name} escaped the directory"
    finally:
        outside.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(_run())
