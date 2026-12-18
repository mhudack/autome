"""Public-domain artworks for the new-tab page (HUD-416).

Four open-access collections, all free and keyless: The Met
(collectionapi.metmuseum.org), the Cleveland Museum of Art
(openaccess-api.clevelandart.org), and since HUD-422 the Rijksmuseum
(data.rijksmuseum.nl, Linked Art) and SMK, the National Gallery of Denmark
(api.smk.dk). MoMA, the inspiration, has no open image API. The Art Institute of Chicago does, but it sits behind a Cloudflare
challenge that a server can't pass.

Nothing here runs on a schedule. Each pool is fetched the first time a page
asks for art and is kept in memory for a day, so a busy new tab costs the
museums a request or two a day, not one per tab.
"""

from __future__ import annotations

import logging
import random
import re
import threading
import time
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

USER_AGENT = "Autome/1.0"
TIMEOUT = 5.0
POOL_TTL = 24 * 3600

MET_SEARCH = "https://collectionapi.metmuseum.org/public/collection/v1.1/search"
MET_OBJECT = "https://collectionapi.metmuseum.org/public/collection/v1/objects/{}"
CMA_ARTWORKS = "https://openaccess-api.clevelandart.org/api/artworks/"
RIJKS_SEARCH = "https://data.rijksmuseum.nl/search/collection"
SMK_SEARCH = "https://api.smk.dk/api/v1/art/search/"

# Object and image ids that arrive inside a museum's JSON and that we then
# fetch or build a URL from: checked against the shape each museum uses, so
# a record can't point a request anywhere else.
_RIJKS_OBJECT = re.compile(r"https://id\.rijksmuseum\.nl/\d{1,15}")  # fullmatch
_RIJKS_PAGE = re.compile(r"^https://data\.rijksmuseum\.nl/search/collection\?")
_RIJKS_IIIF = re.compile(r"^https://iiif\.micr\.io/([A-Za-z0-9]{1,40})/full/")
_SMK_OBJECT = re.compile(r"[A-Za-z0-9_.\-]{1,50}")  # fullmatch
_SMK_IIIF = re.compile(r"https://iip\.smk\.dk/iiif/jp2/([A-Za-z0-9_.\-]{1,200})")  # fullmatch
# Getty AAT: the English language, as Linked Art tags names and dates.
_AAT_ENGLISH = "http://vocab.getty.edu/aat/300388277"
# Getty AAT: a materials statement ("oil on canvas").
_AAT_MATERIALS = "http://vocab.getty.edu/aat/300435429"

# Hosts an image or page link may point at. Everything the page renders
# came from a third party's JSON, so links are checked rather than trusted.
_ALLOWED_HOSTS = (
    "images.metmuseum.org", "www.metmuseum.org", "metmuseum.org",
    "openaccess-cdn.clevelandart.org", "clevelandart.org", "www.clevelandart.org",
    "iiif.micr.io", "www.rijksmuseum.nl",
    "iip-thumb.smk.dk", "open.smk.dk",
)

_met_ids: tuple[float, list[int]] = (0.0, [])
_met_objects: dict[int, Optional[dict]] = {}
_cma_pool: tuple[float, list[dict]] = (0.0, [])
_rijks_ids: tuple[float, list[str]] = (0.0, [])
_rijks_objects: dict[str, Optional[dict]] = {}
_smk_pool: tuple[float, list[dict]] = (0.0, [])

# One refill per source at a time, and nobody waits on it: a request that
# finds a refill already running serves whatever is cached, or nothing. A
# source that failed is left alone for FAIL_BACKOFF. The endpoint is sync
# and shares the app's worker threads, so a museum outage must cost one
# timeout every few minutes, not one per open tab (security review).
FAIL_BACKOFF = 300
FILL_DEADLINE = 15.0
_refill_locks = {name: threading.Lock() for name in ("met", "cma", "rijks", "smk")}
_failed_until: dict[str, float] = {}

def _safe_url(url: object) -> Optional[str]:
    """An https URL on one of the museums' own hosts, else None."""
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    host = url[len("https://"):].split("/", 1)[0].lower()
    return url if host in _ALLOWED_HOSTS else None


def _get(url: str, params: Optional[dict] = None, accept: Optional[str] = None) -> dict:
    headers = {"User-Agent": USER_AGENT}
    if accept:
        headers["Accept"] = accept
    r = httpx.get(url, params=params, headers=headers, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def _text(v: object, limit: int = 300) -> str:
    return v.strip()[:limit] if isinstance(v, str) else ""


# --- The Met ---------------------------------------------------------------

def normalize_met(obj: dict) -> Optional[dict]:
    """A Met object record -> an artwork, or None if it isn't public domain
    or has no image we can show."""
    if not obj.get("isPublicDomain"):
        return None
    # web-large (~0.3 MB), not the original (often 8 MB+): this loads on
    # every new tab.
    image = _safe_url(obj.get("primaryImageSmall")) or _safe_url(obj.get("primaryImage"))
    if not image:
        return None
    return {
        "id": f"met:{obj.get('objectID')}",
        "title": _text(obj.get("title")) or "Untitled",
        "artist": _text(obj.get("artistDisplayName")),
        "date": _text(obj.get("objectDate"), 100),
        "medium": _text(obj.get("medium"), 200),
        "museum": "The Metropolitan Museum of Art",
        "image": image,
        "url": _safe_url(obj.get("objectURL")),
    }


def _backing_off(name: str) -> bool:
    return time.time() < _failed_until.get(name, 0.0)


def _refill(name: str, fill) -> None:
    """Run fill() unless the source is backing off or another request is
    already refilling it. A failure starts the backoff."""
    if _backing_off(name):
        return
    lock = _refill_locks[name]
    if not lock.acquire(blocking=False):
        return
    try:
        fill()
        _failed_until.pop(name, None)
    except Exception as e:  # noqa: BLE001 - a museum being down is not our error
        _failed_until[name] = time.time() + FAIL_BACKOFF
        logger.warning("art source %s failed: %s", name, e)
    finally:
        lock.release()


def _fill_met_ids() -> None:
    global _met_ids
    found: list[int] = []
    offset, total = 0, None
    started = time.monotonic()
    # Highlighted paintings with images: about 420 ids, three pages. The
    # medium facet, not q=painting, which also matches card tables.
    while total is None or offset < min(total, 1000):
        if time.monotonic() - started > FILL_DEADLINE:
            break
        data = _get(MET_SEARCH, {"isHighlight": "true", "hasImages": "true",
                                 "medium": "Paintings", "q": "*",
                                 "limit": 200, "offset": offset})
        total = int(data.get("total") or 0)
        page = [i for i in (data.get("objectIDs") or []) if isinstance(i, int)]
        if not page:
            break
        found.extend(page)
        offset += len(page)
    if found:
        _met_ids = (time.time(), found)


def _pick_object(name: str, ids: list, cache: dict, fetch) -> Optional[dict]:
    """A random usable artwork from a museum that needs one request per
    object (The Met, the Rijksmuseum). Tries up to three ids. A 404 or an
    unusable record is remembered and skipped; any other failure backs the
    source off. Falls back to a piece already seen."""
    cached = [o for o in (cache.get(i) for i in ids) if o]
    for oid in random.sample(ids, min(3, len(ids))):
        if oid in cache:
            if cache[oid]:
                return cache[oid]
            continue
        if _backing_off(name):
            break
        try:
            cache[oid] = fetch(oid)
        except (ValueError, TypeError, AttributeError, KeyError, httpx.InvalidURL) as e:
            # The museum's own malformed record (or an id httpx refuses):
            # skip that one, not the whole source.
            logger.warning("art source %s: unusable record %s: %s", name, oid, e)
            cache[oid] = None
            continue
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404:
                _failed_until[name] = time.time() + FAIL_BACKOFF
                logger.warning("art source %s failed: %s", name, e)
                break
            cache[oid] = None  # gone from the collection: don't ask again
        except Exception as e:  # noqa: BLE001
            _failed_until[name] = time.time() + FAIL_BACKOFF
            logger.warning("art source %s failed: %s", name, e)
            break
        if cache[oid]:
            return cache[oid]
    return random.choice(cached) if cached else None


def _met_random() -> Optional[dict]:
    fetched, ids = _met_ids
    if not ids or time.time() - fetched >= POOL_TTL:
        _refill("met", _fill_met_ids)
        ids = _met_ids[1]  # a stale list is still worth using
    return _pick_object("met", ids, _met_objects,
                        lambda oid: normalize_met(_get(MET_OBJECT.format(oid))))


# --- Cleveland Museum of Art -----------------------------------------------

def normalize_cma(rec: dict) -> Optional[dict]:
    """A Cleveland open-access record -> an artwork. Only CC0 records with a
    web image."""
    if rec.get("share_license_status") != "CC0":
        return None
    images = rec.get("images") or {}
    web = images.get("web") or {}
    # The web rendition (~0.8 MB), not print (5 MB+), for the same reason.
    image = _safe_url(web.get("url"))
    if not image:
        return None
    creators = rec.get("creators") or []
    artist = _text(creators[0].get("description")) if creators and isinstance(creators[0], dict) else ""
    # "Frans Hals (Dutch, c. 1581-1666)" -> "Frans Hals", to match the Met's
    # byline; the work's own date follows it on the page.
    artist = re.sub(r"\s*\([^)]*\)\s*$", "", artist)
    return {
        "id": f"cma:{rec.get('id')}",
        "title": _text(rec.get("title")) or "Untitled",
        "artist": artist,
        "date": _text(rec.get("creation_date"), 100),
        "medium": _text(rec.get("technique"), 200),
        "museum": "The Cleveland Museum of Art",
        "image": image,
        "url": _safe_url(rec.get("url")),
    }


def _fill_cma() -> None:
    global _cma_pool
    data = _get(CMA_ARTWORKS, {"has_image": 1, "cc0": 1, "highlight": 1,
                               "type": "Painting", "limit": 300})
    pool = [a for a in (normalize_cma(r) for r in data.get("data") or []) if a]
    if pool:
        _cma_pool = (time.time(), pool)


def _cma_random() -> Optional[dict]:
    fetched, pool = _cma_pool
    if not pool or time.time() - fetched >= POOL_TTL:
        _refill("cma", _fill_cma)
        pool = _cma_pool[1]
    return random.choice(pool) if pool else None


# --- Rijksmuseum --------------------------------------------------------------

def _english(entries: object, key: str = "content") -> str:
    """The English one of a Linked Art list of names (by language), else
    the first."""
    if not isinstance(entries, list):
        return ""
    named = [e for e in entries if isinstance(e, dict) and isinstance(e.get(key), str)]
    for e in named:
        if any(isinstance(l, dict) and l.get("id") == _AAT_ENGLISH for l in e.get("language") or []):
            return e[key]
    return named[0][key] if named else ""


def _notation(node: object) -> str:
    """A Rijksmuseum term's English label (`notation`), else its Dutch one."""
    if not isinstance(node, dict):
        return ""
    labels = [n for n in node.get("notation") or [] if isinstance(n, dict) and isinstance(n.get("@value"), str)]
    for n in labels:
        if n.get("@language") == "en":
            return n["@value"]
    return labels[0]["@value"] if labels else ""


def normalize_rijks(obj: dict) -> Optional[dict]:
    """A Rijksmuseum Linked Art object -> an artwork, or None unless it has
    a public-domain image."""
    image = page = None
    public = False
    for so in obj.get("subject_of") or []:
        if not isinstance(so, dict):
            continue
        for dc in so.get("digitally_carried_by") or []:
            if not isinstance(dc, dict):
                continue
            points = [a.get("id") for a in dc.get("access_point") or [] if isinstance(a, dict)]
            licence = " ".join(str(r.get("content", "")) + " " + str(r.get("_label", ""))
                               for r in dc.get("referred_to_by") or [] if isinstance(r, dict))
            for url in points:
                if not isinstance(url, str):
                    continue
                m = _RIJKS_IIIF.match(url)
                if m and image is None:
                    # 1600 wide (~0.5 MB), not `max` (the full scan).
                    image = f"https://iiif.micr.io/{m.group(1)}/full/1600,/0/default.jpg"
                    public = "publicdomain" in licence.lower() or "public domain" in licence.lower()
                elif dc.get("format") == "text/html" and page is None:
                    page = _safe_url(url.replace("/nl/collectie/", "/en/collection/", 1))
    if not image or not public:
        return None
    names = [n for n in obj.get("identified_by") or [] if isinstance(n, dict) and n.get("type") == "Name"]
    prod = obj.get("produced_by") or {}
    artists = []
    for part in prod.get("part") or []:
        for who in (part or {}).get("carried_out_by") or []:
            name = _notation(who)
            if name and name not in artists:
                artists.append(name)
    statements = [r for r in obj.get("referred_to_by") or [] if isinstance(r, dict)
                  and any(isinstance(c, dict) and c.get("id") == _AAT_MATERIALS for c in r.get("classified_as") or [])]
    # The museum's own "oil on canvas"; the bare list of materials only
    # when there's no statement.
    medium = _english(statements) or ", ".join(m for m in (_notation(x) for x in obj.get("made_of") or []) if m)
    oid = str(obj.get("id", "")).rsplit("/", 1)[-1]
    return {
        "id": f"rijks:{oid}",
        "title": _text(_english(names)) or "Untitled",
        "artist": _text(", ".join(artists)),
        "date": _text(_english((prod.get("timespan") or {}).get("identified_by")), 100),
        "medium": _text(medium, 200),
        "museum": "Rijksmuseum",
        "image": image,
        "url": page,
    }


def _fill_rijks_ids() -> None:
    global _rijks_ids
    found: list[str] = []
    url: Optional[str] = RIJKS_SEARCH
    params: Optional[dict] = {"type": "painting", "imageAvailable": "true"}
    started = time.monotonic()
    # Pages of 100 by cursor; five pages is 500 paintings, plenty for a day.
    for _ in range(5):
        if not url or time.monotonic() - started > FILL_DEADLINE:
            break
        data = _get(url, params)
        params = None  # the next link carries them
        found += [i["id"] for i in data.get("orderedItems") or []
                  if isinstance(i, dict) and _RIJKS_OBJECT.fullmatch(str(i.get("id", "")))]
        nxt = (data.get("next") or {}).get("id")
        url = nxt if isinstance(nxt, str) and _RIJKS_PAGE.match(nxt) else None
    if found:
        _rijks_ids = (time.time(), found)


def _rijks_random() -> Optional[dict]:
    fetched, ids = _rijks_ids
    if not ids or time.time() - fetched >= POOL_TTL:
        _refill("rijks", _fill_rijks_ids)
        ids = _rijks_ids[1]
    return _pick_object("rijks", ids, _rijks_objects,
                        lambda oid: normalize_rijks(_get(oid, accept="application/ld+json")))


# --- SMK, the National Gallery of Denmark ----------------------------------

def _smk_artist(prod: dict) -> str:
    """"Ring, L.A." -> "L.A. Ring", from the forename and surname fields."""
    first, last = _text(prod.get("creator_forename"), 100), _text(prod.get("creator_surname"), 100)
    return f"{first} {last}".strip() if (first or last) else _text(prod.get("creator"), 200)


def normalize_smk(item: dict) -> Optional[dict]:
    """An SMK search record -> an artwork. Public domain with an image only."""
    if item.get("public_domain") is not True:
        return None
    m = _SMK_IIIF.fullmatch(str(item.get("image_iiif_id") or ""))
    if not m:
        return None
    titles = [t for t in item.get("titles") or [] if isinstance(t, dict)]
    title = next((t.get("title") for t in titles if t.get("language") == "engelsk"), None) \
        or (titles[0].get("title") if titles else None)
    artists = []
    for prod in item.get("production") or []:
        name = _smk_artist(prod) if isinstance(prod, dict) else ""
        if name and name not in artists:
            artists.append(name)
    dates = [d.get("period") for d in item.get("production_date") or [] if isinstance(d, dict)]
    techniques = [t for t in item.get("techniques") or [] if isinstance(t, str)]
    number = str(item.get("object_number") or "")
    return {
        "id": f"smk:{_text(item.get('object_number'), 50)}",
        "title": _text(title) or "Untitled",
        "artist": _text(", ".join(artists)),
        "date": _text(dates[0] if dates else "", 100),
        "medium": _text(techniques[0] if techniques else "", 200),
        "museum": "SMK, National Gallery of Denmark",
        # The thumbnail server at 1600 (~0.25 MB); iip.smk.dk at the same
        # size sends 1.4 MB and more.
        "image": f"https://iip-thumb.smk.dk/iiif/jp2/{m.group(1)}/full/!1600,/0/default.jpg",
        "url": _safe_url(item.get("frontend_url")) or (
            f"https://open.smk.dk/artwork/image/{number}" if _SMK_OBJECT.fullmatch(number) else None),
    }


def _fill_smk() -> None:
    global _smk_pool
    base = {"keys": "*", "lang": "en", "rows": 500,
            "filters": "[has_image:true],[public_domain:true],[object_names:painting]",
            # Only what normalize_smk reads: whole records are ~1.8 MB a page.
            # frontend_url isn't a stored field (asking for it is a 500);
            # normalize_smk builds it from object_number.
            "fields": ["object_number", "titles", "production", "production_date", "techniques",
                       "image_iiif_id", "public_domain"]}
    # About 4,600 paintings: a different 500 each day, from a random offset;
    # from the start if that ran past the end.
    data = _get(SMK_SEARCH, {**base, "offset": random.randrange(0, 4000)})
    if not data.get("items"):
        data = _get(SMK_SEARCH, {**base, "offset": 0})
    pool = [a for a in (normalize_smk(i) for i in data.get("items") or [] if isinstance(i, dict)) if a]
    if pool:
        _smk_pool = (time.time(), pool)


def _smk_random() -> Optional[dict]:
    fetched, pool = _smk_pool
    if not pool or time.time() - fetched >= POOL_TTL:
        _refill("smk", _fill_smk)
        pool = _smk_pool[1]
    return random.choice(pool) if pool else None


SOURCES = {"met": _met_random, "cma": _cma_random, "rijks": _rijks_random, "smk": _smk_random}


def random_artwork() -> Optional[dict]:
    """One artwork from a randomly chosen collection, falling back to the
    others in random order. None only if every one fails."""
    order = list(SOURCES)
    random.shuffle(order)
    for name in order:
        try:
            art = SOURCES[name]()
            if art:
                return art
        except Exception as e:  # noqa: BLE001 - a museum being down is not our error
            logger.warning("art source %s failed: %s", name, e)
    return None
