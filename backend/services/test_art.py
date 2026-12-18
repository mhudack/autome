#!/usr/bin/env python3
"""The new-tab art service (HUD-416): records from both museums normalize to
one shape, anything not public domain or without an image is dropped, links
off the museums' own hosts are refused, and one museum failing falls back to
the other. No network: the fetches are replaced.

    .venv/bin/python backend/services/test_art.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import art  # noqa: E402

MET = {
    "objectID": 436535, "isPublicDomain": True, "title": "Wheat Field with Cypresses",
    "artistDisplayName": "Vincent van Gogh", "objectDate": "1889", "medium": "Oil on canvas",
    "primaryImage": "https://images.metmuseum.org/CRDImages/ep/original/DP-42549-001.jpg",
    "primaryImageSmall": "https://images.metmuseum.org/CRDImages/ep/web-large/DP-42549-001.jpg",
    "objectURL": "https://www.metmuseum.org/art/collection/search/436535",
}
CMA = {
    "id": 151904, "share_license_status": "CC0", "title": "The Biglin Brothers Turning the Stake",
    "creation_date": "1873", "technique": "oil on canvas", "url": "https://clevelandart.org/art/1927.1984",
    "creators": [{"description": "Thomas Eakins (American, 1844–1916)"}],
    "images": {"web": {"url": "https://openaccess-cdn.clevelandart.org/1927.1984/1927.1984_web.jpg"},
               "print": {"url": "https://openaccess-cdn.clevelandart.org/1927.1984/1927.1984_print.jpg"}},
}
KEYS = {"id", "title", "artist", "date", "medium", "museum", "image", "url"}


def test_met_normalizes_to_the_web_image():
    a = art.normalize_met(MET)
    assert set(a) == KEYS, a
    assert a["id"] == "met:436535" and a["artist"] == "Vincent van Gogh"
    assert "/web-large/" in a["image"], "the 8 MB original must not load on every tab"
    assert a["url"].startswith("https://www.metmuseum.org/")


def test_cma_normalizes_to_the_web_image():
    a = art.normalize_cma(CMA)
    assert set(a) == KEYS, a
    assert a["id"] == "cma:151904" and a["artist"] == "Thomas Eakins", a["artist"]
    assert a["image"].endswith("_web.jpg")


def test_not_public_domain_or_no_image_is_dropped():
    assert art.normalize_met({**MET, "isPublicDomain": False}) is None
    assert art.normalize_met({**MET, "primaryImage": "", "primaryImageSmall": ""}) is None
    assert art.normalize_cma({**CMA, "share_license_status": "Copyrighted"}) is None
    assert art.normalize_cma({**CMA, "images": {}}) is None


def test_links_off_the_museums_hosts_are_refused():
    assert art._safe_url("https://evil.example/x.jpg") is None
    assert art._safe_url("http://images.metmuseum.org/x.jpg") is None
    assert art._safe_url("javascript:alert(1)") is None
    assert art._safe_url("https://images.metmuseum.org.evil.example/x.jpg") is None
    assert art._safe_url(None) is None
    a = art.normalize_met({**MET, "objectURL": "javascript:alert(1)"})
    assert a is not None and a["url"] is None
    assert art.normalize_met({**MET, "primaryImage": "https://evil.example/a.jpg",
                              "primaryImageSmall": "https://evil.example/b.jpg"}) is None


def test_one_museum_down_falls_back_to_the_other():
    def boom():
        raise RuntimeError("museum down")
    good = art.normalize_cma(CMA)
    orig = dict(art.SOURCES)
    try:
        art.SOURCES.clear()
        art.SOURCES.update({"met": boom, "cma": lambda: good})
        for _ in range(10):  # either shuffle order
            assert art.random_artwork() == good
        art.SOURCES.update({"cma": boom})
        assert art.random_artwork() is None
    finally:
        art.SOURCES.clear()
        art.SOURCES.update(orig)


def test_cma_pool_is_fetched_once_and_cached():
    calls = []

    def fake_get(url, params=None):
        calls.append(url)
        return {"data": [CMA, {**CMA, "share_license_status": "x"}]}
    orig_get, orig_pool = art._get, art._cma_pool
    try:
        art._get = fake_get
        art._cma_pool = (0.0, [])
        assert art._cma_random()["id"] == "cma:151904"
        assert art._cma_random()["id"] == "cma:151904"
        assert len(calls) == 1, calls
    finally:
        art._get, art._cma_pool = orig_get, orig_pool


def test_met_pages_ids_then_caches_objects():
    calls = []

    def fake_get(url, params=None):
        calls.append(url)
        if url == art.MET_SEARCH:
            return {"total": 1, "objectIDs": [436535]}
        return MET
    orig = (art._get, art._met_ids, dict(art._met_objects))
    try:
        art._get = fake_get
        art._met_ids = (0.0, [])
        art._met_objects.clear()
        assert art._met_random()["id"] == "met:436535"
        assert art._met_random()["id"] == "met:436535"
        assert calls.count(art.MET_SEARCH) == 1 and len(calls) == 2, calls
    finally:
        art._get, art._met_ids = orig[0], orig[1]
        art._met_objects.clear()
        art._met_objects.update(orig[2])


def test_router_answers_503_when_no_art():
    from fastapi import HTTPException
    from backend.routers import art as router
    orig = art.random_artwork
    try:
        art.random_artwork = lambda: None
        try:
            router.random_art(user=None)
            raise AssertionError("expected 503")
        except HTTPException as e:
            assert e.status_code == 503
    finally:
        art.random_artwork = orig


def _reset():
    art._met_ids = (0.0, [])
    art._met_objects.clear()
    art._cma_pool = (0.0, [])
    art._rijks_ids = (0.0, [])
    art._rijks_objects.clear()
    art._smk_pool = (0.0, [])
    art._failed_until.clear()


def _with_get(fake):
    """Run with art._get replaced and every cache empty, restoring both."""
    class Ctx:
        def __enter__(self):
            self.orig = art._get
            art._get = fake
            _reset()

        def __exit__(self, *a):
            art._get = self.orig
            _reset()
    return Ctx()


def test_route_requires_sign_in():
    from backend.auth.dependencies import require_auth
    from backend.routers import art as router
    route = next(r for r in router.router.routes if r.path == "/api/art/random")
    deps = [d.call for d in route.dependant.dependencies]
    assert require_auth in deps, deps


def test_met_pages_by_offset_until_the_total():
    sent = []

    def fake_get(url, params=None):
        assert url == art.MET_SEARCH
        sent.append(dict(params))
        sizes = {0: 200, 200: 200, 400: 21}
        n = sizes.get(params["offset"], 0)
        return {"total": 421, "objectIDs": list(range(params["offset"], params["offset"] + n))}
    with _with_get(fake_get):
        art._fill_met_ids()
        assert len(art._met_ids[1]) == 421
    assert [p["offset"] for p in sent] == [0, 200, 400], sent
    assert all(p["medium"] == "Paintings" and p["isHighlight"] == "true" for p in sent)


def test_met_skips_an_unusable_object_for_the_next():
    def fake_get(url, params=None):
        if url == art.MET_SEARCH:
            return {"total": 2, "objectIDs": [1, 2]}
        if url.endswith("/1"):
            return {**MET, "objectID": 1, "isPublicDomain": False}
        return {**MET, "objectID": 2}
    with _with_get(fake_get):
        for _ in range(10):
            assert art._met_random()["id"] == "met:2"


def test_met_404_is_remembered_not_a_failure():
    import httpx

    def fake_get(url, params=None):
        if url == art.MET_SEARCH:
            return {"total": 2, "objectIDs": [1, 2]}
        if url.endswith("/1"):
            req = httpx.Request("GET", url)
            raise httpx.HTTPStatusError("gone", request=req, response=httpx.Response(404, request=req))
        return {**MET, "objectID": 2}
    with _with_get(fake_get):
        for _ in range(10):
            assert art._met_random()["id"] == "met:2"
        assert art._met_objects[1] is None
        assert "met" not in art._failed_until


def test_a_failed_source_backs_off_instead_of_retrying_every_request():
    calls = []

    def fake_get(url, params=None):
        calls.append(url)
        raise RuntimeError("museum down")
    with _with_get(fake_get):
        assert art._cma_random() is None
        assert art._cma_random() is None
        assert art._met_random() is None
        assert art._met_random() is None
        assert len(calls) == 2, calls  # one per source, then the backoff
        art._failed_until.clear()
        assert art._cma_random() is None
        assert len(calls) == 3


def test_a_refill_in_progress_is_not_waited_on():
    import threading
    import time as _time
    entered, release = threading.Event(), threading.Event()

    def slow_get(url, params=None):
        entered.set()
        release.wait(5)
        return {"data": [CMA]}
    with _with_get(slow_get):
        t = threading.Thread(target=art._cma_random)
        t.start()
        assert entered.wait(5)
        t0 = _time.monotonic()
        assert art._cma_random() is None  # nothing cached yet, and no waiting
        # Had it waited, the refill would have finished first (it's held for 5s)
        # and the call would return a painting, so the None above is the proof.
        # The bound only has to sit below that hold: 0.5s flaked under the
        # parallel suite on the dev box (HUD-485).
        assert _time.monotonic() - t0 < 4.0
        release.set()
        t.join(5)
        assert art._cma_random()["id"] == "cma:151904"


def test_a_failed_refresh_keeps_serving_the_stale_pool():
    def fake_get(url, params=None):
        raise RuntimeError("museum down")
    with _with_get(fake_get):
        stale = art.normalize_cma(CMA)
        art._cma_pool = (0.0, [stale])  # long expired
        assert art._cma_random() == stale


def test_page_and_route_pins():
    root = Path(__file__).resolve().parent.parent.parent / "frontend" / "src"
    routes = (root / "AppRoutes.tsx").read_text()
    page = (root / "pages" / "NewTab.tsx").read_text()
    line = next(l for l in routes.splitlines() if 'path="/newtab"' in l)
    assert "<Layout>" not in line, "the new tab has no app chrome"
    assert routes.index("<ProtectedRoute />") < routes.index('path="/newtab"'), "signed in only"
    assert page.count('referrerPolicy') >= 2 and "rel=\"noopener noreferrer\"" in page
    assert "fetch('/api/art/random'" in page
    # HUD-421: the clock overlapped the painting on small screens.
    clock = [w for w in ("toLocaleTimeString", "toLocaleDateString", "toLocaleString",
                         "DateTimeFormat", "getHours", "setInterval(", "useClock") if w in page]
    assert not clock, f"HUD-421: no clock on /newtab, found {clock}"


EN = {"id": "http://vocab.getty.edu/aat/300388277"}
NL = {"id": "http://vocab.getty.edu/aat/300388256"}
RIJKS = {
    "id": "https://id.rijksmuseum.nl/200100988",
    "identified_by": [
        {"type": "Identifier", "content": "SK-C-1726"},
        {"type": "Name", "content": "Mistige zee", "language": [NL]},
        {"type": "Name", "content": "Misty Sea", "language": [EN]},
    ],
    "produced_by": {
        "part": [{"carried_out_by": [{"notation": [{"@language": "nl", "@value": "Meester Toorop"},
                                                    {"@language": "en", "@value": "Jan Toorop"}]}]},
                 {"carried_out_by": [{"notation": [{"@language": "en", "@value": "Jan Toorop"}]}]}],
        "timespan": {"identified_by": [{"content": "1899", "language": [EN]}]},
    },
    "referred_to_by": [
        {"classified_as": [{"id": "http://vocab.getty.edu/aat/300435429"}], "content": "olieverf op doek", "language": [NL]},
        {"classified_as": [{"id": "http://vocab.getty.edu/aat/300435429"}], "content": "oil on canvas", "language": [EN]},
    ],
    "made_of": [{"notation": [{"@language": "nl", "@value": "doek"}, {"@language": "en", "@value": "canvas"}]}],
    "subject_of": [
        {"digitally_carried_by": [{"access_point": [{"id": "https://iiif.micr.io/mPymb/full/max/0/default.jpg"}],
                                   "referred_to_by": [{"_label": "Public Domain",
                                                       "content": "https://creativecommons.org/publicdomain/mark/1.0/"}]}]},
        {"digitally_carried_by": [{"format": "text/html", "access_point": [
            {"id": "https://www.rijksmuseum.nl/nl/collectie/object/SK-C-1726--d666"}]}]},
    ],
}
SMK = {
    "object_number": "KMS8892", "public_domain": True,
    "titles": [{"title": "Udsigt", "language": "dansk"}, {"title": "View from a Road near Næstved", "language": "engelsk"}],
    "production": [{"creator": "Ring, L.A.", "creator_forename": "L.A.", "creator_surname": "Ring"}],
    "production_date": [{"period": "1893-1896"}],
    "techniques": ["Oil on canvas"],
    "image_iiif_id": "https://iip.smk.dk/iiif/jp2/9p290d734_KMS8892.tif.jp2",
    "frontend_url": "https://open.smk.dk/artwork/image/KMS8892",
}


def test_rijks_normalizes_in_english_at_web_size():
    a = art.normalize_rijks(RIJKS)
    assert set(a) == KEYS, a
    # English labels over Dutch, and the same artist once.
    assert a["id"] == "rijks:200100988" and a["title"] == "Misty Sea" and a["artist"] == "Jan Toorop"
    assert a["date"] == "1899" and a["medium"] == "oil on canvas", a
    assert a["image"] == "https://iiif.micr.io/mPymb/full/1600,/0/default.jpg", "not the full scan"
    assert a["url"] == "https://www.rijksmuseum.nl/en/collection/object/SK-C-1726--d666", a["url"]


def test_rijks_without_a_public_domain_image_is_dropped():
    import copy
    no_licence = copy.deepcopy(RIJKS)
    no_licence["subject_of"][0]["digitally_carried_by"][0]["referred_to_by"] = [{"_label": "In copyright"}]
    assert art.normalize_rijks(no_licence) is None
    elsewhere = copy.deepcopy(RIJKS)
    elsewhere["subject_of"][0]["digitally_carried_by"][0]["access_point"] = [{"id": "https://evil.example/full/max/0/x.jpg"}]
    assert art.normalize_rijks(elsewhere) is None
    off_site = copy.deepcopy(RIJKS)
    off_site["subject_of"][1]["digitally_carried_by"][0]["access_point"] = [{"id": "https://evil.example/nl/collectie/x"}]
    assert art.normalize_rijks(off_site)["url"] is None
    by_content = copy.deepcopy(RIJKS)
    by_content["subject_of"][0]["digitally_carried_by"][0]["referred_to_by"] = [
        {"content": "https://creativecommons.org/publicdomain/mark/1.0/"}]
    assert art.normalize_rijks(by_content) is not None, "the licence URL alone is enough"
    no_statement = copy.deepcopy(RIJKS)
    no_statement["referred_to_by"] = []
    assert art.normalize_rijks(no_statement)["medium"] == "canvas"


def test_rijks_pages_by_cursor_and_only_follows_its_own_links():
    sent = []
    pages = {
        art.RIJKS_SEARCH: {"orderedItems": [{"id": "https://id.rijksmuseum.nl/1"}, {"id": "https://evil.example/2"},
                                            {"id": "https://id.rijksmuseum.nl/9\n"}],
                           "next": {"id": "https://data.rijksmuseum.nl/search/collection?pageToken=a"}},
        "https://data.rijksmuseum.nl/search/collection?pageToken=a": {
            "orderedItems": [{"id": "https://id.rijksmuseum.nl/3"}],
            "next": {"id": "https://evil.example/search/collection?pageToken=b"}},
    }

    def fake_get(url, params=None, accept=None):
        sent.append((url, params))
        return pages[url]
    with _with_get(fake_get):
        art._fill_rijks_ids()
        assert art._rijks_ids[1] == ["https://id.rijksmuseum.nl/1", "https://id.rijksmuseum.nl/3"], art._rijks_ids
    assert len(sent) == 2, sent
    assert sent[0][1] == {"type": "painting", "imageAvailable": "true"} and sent[1][1] is None

    # Five pages a day at most, however many the cursor offers.
    calls = []

    def endless(url, params=None, accept=None):
        calls.append(url)
        n = len(calls)
        return {"orderedItems": [{"id": f"https://id.rijksmuseum.nl/{n}"}],
                "next": {"id": f"https://data.rijksmuseum.nl/search/collection?pageToken={n}"}}
    with _with_get(endless):
        art._fill_rijks_ids()
        assert len(art._rijks_ids[1]) == 5
    assert len(calls) == 5, calls


def test_rijks_objects_are_fetched_as_linked_art_and_cached():
    calls = []

    def fake_get(url, params=None, accept=None):
        calls.append((url, accept))
        if url == art.RIJKS_SEARCH:
            return {"orderedItems": [{"id": RIJKS["id"]}]}
        return RIJKS
    with _with_get(fake_get):
        assert art._rijks_random()["id"] == "rijks:200100988"
        assert art._rijks_random()["id"] == "rijks:200100988"
    assert calls[1] == (RIJKS["id"], "application/ld+json") and len(calls) == 2, calls


def test_smk_normalizes_with_forename_first_from_the_thumbnail_server():
    a = art.normalize_smk(SMK)
    assert set(a) == KEYS, a
    assert a["id"] == "smk:KMS8892" and a["title"] == "View from a Road near Næstved"
    assert a["artist"] == "L.A. Ring" and a["date"] == "1893-1896" and a["medium"] == "Oil on canvas"
    assert a["image"] == "https://iip-thumb.smk.dk/iiif/jp2/9p290d734_KMS8892.tif.jp2/full/!1600,/0/default.jpg"
    assert a["url"] == "https://open.smk.dk/artwork/image/KMS8892"


def test_smk_not_public_domain_or_odd_image_id_is_dropped():
    assert art.normalize_smk({**SMK, "public_domain": False}) is None
    assert art.normalize_smk({k: v for k, v in SMK.items() if k != "public_domain"}) is None
    assert art.normalize_smk({**SMK, "public_domain": "true"}) is None
    assert art.normalize_smk({**SMK, "production": [{"creator": "Ring, L.A."}]})["artist"] == "Ring, L.A."
    assert art.normalize_smk({**SMK, "image_iiif_id": "https://evil.example/iiif/jp2/x"}) is None
    assert art.normalize_smk({**SMK, "image_iiif_id": "https://iip.smk.dk/iiif/jp2/../../x?y"}) is None
    # Not a field the search will return (asking is a 500): built from the
    # object number, which must look like one.
    assert art.normalize_smk({k: v for k, v in SMK.items() if k != "frontend_url"})["url"] \
        == "https://open.smk.dk/artwork/image/KMS8892"
    assert art.normalize_smk({**SMK, "frontend_url": None, "object_number": "../x?y"})["url"] is None


def test_smk_asks_for_public_domain_paintings_and_falls_back_to_the_start():
    sent = []

    def fake_get(url, params=None, accept=None):
        sent.append(dict(params))
        return {"items": []} if params["offset"] else {"items": [SMK]}
    with _with_get(fake_get):
        art._fill_smk()
        assert [a["id"] for a in art._smk_pool[1]] == ["smk:KMS8892"]
    assert "[public_domain:true]" in sent[0]["filters"] and "[object_names:painting]" in sent[0]["filters"]
    assert {"image_iiif_id", "public_domain", "titles"} <= set(sent[0]["fields"])
    assert "frontend_url" not in sent[0]["fields"], "SMK answers 500 to it"
    assert len(sent) == 2 and sent[1]["offset"] == 0, sent


def test_smk_starts_from_a_random_offset_in_range():
    sent = []
    orig = art.random.randrange
    try:
        art.random.randrange = lambda a, b: (sent.append(("range", a, b)), 1234)[1]

        def fake_get(url, params=None, accept=None):
            sent.append(dict(params))
            return {"items": [SMK]}
        with _with_get(fake_get):
            art._fill_smk()
    finally:
        art.random.randrange = orig
    assert sent[0] == ("range", 0, 4000), sent  # ~4,600 paintings, 500 a page
    assert sent[1]["offset"] == 1234 and sent[1]["rows"] == 500 and len(sent) == 2, sent


def test_a_malformed_record_is_skipped_not_a_source_failure():
    """Security review: a museum's own bad record (a string where a dict
    belongs) is cached as unusable; the source keeps serving."""
    good = {**RIJKS, "id": "https://id.rijksmuseum.nl/2"}

    def fake_get(url, params=None, accept=None):
        if url == art.RIJKS_SEARCH:
            return {"orderedItems": [{"id": "https://id.rijksmuseum.nl/1"}, {"id": good["id"]}]}
        if url.endswith("/1"):
            return ["a list, not an object"]  # .get on it raises AttributeError
        return good
    with _with_get(fake_get):
        for _ in range(10):
            assert art._rijks_random()["id"] == "rijks:2"
        assert art._rijks_objects["https://id.rijksmuseum.nl/1"] is None
        assert "rijks" not in art._failed_until
    # And a record the type guards catch without raising: unusable, not fatal.
    assert art.normalize_rijks({**RIJKS, "subject_of": ["x", {"digitally_carried_by": [{"access_point": [{"id": 5}]}]}]}) is None


def test_a_failed_object_fetch_backs_off_that_source_only():
    import httpx
    calls = []

    def fake_get(url, params=None, accept=None):
        calls.append(url)
        if url == art.RIJKS_SEARCH:
            return {"orderedItems": [{"id": "https://id.rijksmuseum.nl/1"}, {"id": "https://id.rijksmuseum.nl/2"}]}
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError("down", request=req, response=httpx.Response(500, request=req))
    with _with_get(fake_get):
        assert art._rijks_random() is None
        assert "rijks" in art._failed_until and "met" not in art._failed_until
        n = len(calls)
        assert art._rijks_random() is None
        assert len(calls) == n, "backing off: no fetch"
        # A piece fetched before the outage still shows.
        seen = art.normalize_rijks(RIJKS)
        art._rijks_objects["https://id.rijksmuseum.nl/2"] = seen
        assert art._rijks_random() == seen


def test_ids_must_match_exactly():
    assert art._RIJKS_OBJECT.fullmatch("https://id.rijksmuseum.nl/123")
    assert not art._RIJKS_OBJECT.fullmatch("https://id.rijksmuseum.nl/123\n")
    assert not art._RIJKS_OBJECT.fullmatch("https://id.rijksmuseum.nl.evil.com/123")
    assert art.normalize_smk({**SMK, "image_iiif_id": SMK["image_iiif_id"] + "\n"}) is None


def test_every_source_has_a_refill_lock():
    assert set(art.SOURCES) == set(art._refill_locks) == {"met", "cma", "rijks", "smk"}


def _run() -> int:
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  FAIL {name}: {e!r}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(_run())
