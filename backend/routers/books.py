"""Books library API router."""

import html as html_module
import json
import logging
import re
import subprocess
from typing import Optional, List
from urllib.parse import urlparse, unquote
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, Field
import httpx

from ..database import get_db_context
from ..services import safe_fetch
from ..auth.dependencies import require_auth, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/books", tags=["books"])


class Book(BaseModel):
    id: int
    title: str
    author: Optional[str] = None
    acquired_date: Optional[str] = None
    source: str = "kindle"
    status: str = "unread"
    rating: Optional[int] = None
    notes: Optional[str] = None
    cover_url: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class BookCreate(BaseModel):
    title: str = Field(..., max_length=500)
    author: Optional[str] = Field(None, max_length=300)
    acquired_date: Optional[str] = None
    source: str = "kindle"
    status: str = "unread"
    rating: Optional[int] = Field(None, ge=1, le=5)
    notes: Optional[str] = None
    cover_url: Optional[str] = None


class BookUpdate(BaseModel):
    title: Optional[str] = Field(None, max_length=500)
    author: Optional[str] = Field(None, max_length=300)
    acquired_date: Optional[str] = None
    source: Optional[str] = None
    status: Optional[str] = None
    rating: Optional[int] = Field(None, ge=1, le=5)
    notes: Optional[str] = None
    cover_url: Optional[str] = None


class BookStats(BaseModel):
    total: int
    by_source: dict
    by_status: dict
    top_authors: list


def _row_to_book(row) -> Book:
    return Book(
        id=row['id'],
        title=row['title'],
        author=row['author'],
        acquired_date=row['acquired_date'].isoformat() if row['acquired_date'] else None,
        source=row['source'],
        status=row['status'],
        rating=row['rating'],
        notes=row['notes'],
        cover_url=row.get('cover_url'),
        created_at=row['created_at'].isoformat() if row['created_at'] else None,
        updated_at=row['updated_at'].isoformat() if row['updated_at'] else None,
    )


@router.get("/stats", response_model=BookStats)
def get_stats(user: User = Depends(require_auth)):
    """Get book statistics."""
    with get_db_context() as conn:
        cursor = conn.execute("SELECT COUNT(*) as cnt FROM books WHERE user_id = %s", (user.user_id,))
        total = cursor.fetchone()['cnt']

        cursor = conn.execute(
            "SELECT source, COUNT(*) as cnt FROM books WHERE user_id = %s GROUP BY source",
            (user.user_id,)
        )
        by_source = {row['source']: row['cnt'] for row in cursor.fetchall()}

        cursor = conn.execute(
            "SELECT status, COUNT(*) as cnt FROM books WHERE user_id = %s GROUP BY status",
            (user.user_id,)
        )
        by_status = {row['status']: row['cnt'] for row in cursor.fetchall()}

        cursor = conn.execute(
            "SELECT author, COUNT(*) as cnt FROM books WHERE user_id = %s AND author IS NOT NULL "
            "GROUP BY author ORDER BY cnt DESC LIMIT 10",
            (user.user_id,)
        )
        top_authors = [{"author": row['author'], "count": row['cnt']} for row in cursor.fetchall()]

        return BookStats(
            total=total,
            by_source=by_source,
            by_status=by_status,
            top_authors=top_authors,
        )


@router.get("", response_model=List[Book])
def list_books(
    source: Optional[str] = None,
    status: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(require_auth),
):
    """List books with optional filters."""
    with get_db_context() as conn:
        conditions = ["user_id = %s"]
        params: list = [user.user_id]

        if source:
            conditions.append("source = %s")
            params.append(source)
        if status:
            conditions.append("status = %s")
            params.append(status)
        if search:
            conditions.append("(title ILIKE %s OR author ILIKE %s)")
            params.extend([f"%{search}%", f"%{search}%"])

        where = " AND ".join(conditions)
        params.extend([limit, offset])

        cursor = conn.execute(
            f"SELECT * FROM books WHERE {where} ORDER BY acquired_date DESC NULLS LAST, id DESC LIMIT %s OFFSET %s",
            params
        )
        return [_row_to_book(row) for row in cursor.fetchall()]


@router.get("/{book_id}", response_model=Book)
def get_book(book_id: int, user: User = Depends(require_auth)):
    """Get a single book."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "SELECT * FROM books WHERE id = %s AND user_id = %s",
            (book_id, user.user_id)
        )
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")
        return _row_to_book(row)


# ─── URL lookup (Bookshop.org / generic OG) ──────────────


class BookLookupRequest(BaseModel):
    url: str = Field(..., max_length=2048)


class BookLookupResponse(BaseModel):
    url: str
    title: Optional[str] = None
    author: Optional[str] = None
    cover_url: Optional[str] = None
    source: str = "manual"  # suggested source based on host


def _meta_content(html: str, *, name: Optional[str] = None, prop: Optional[str] = None) -> Optional[str]:
    """Pull a <meta> tag's content. Handles both content-after-attr and
    content-before-attr orderings."""
    attr = "property" if prop else "name"
    needle = prop or name
    if not needle:
        return None
    pattern_a = re.compile(
        rf'<meta[^>]+{attr}=["\']{re.escape(needle)}["\'][^>]*content=["\']([^"\']+)["\']',
        re.IGNORECASE,
    )
    pattern_b = re.compile(
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*{attr}=["\']{re.escape(needle)}["\']',
        re.IGNORECASE,
    )
    m = pattern_a.search(html) or pattern_b.search(html)
    if not m:
        return None
    return html_module.unescape(m.group(1)).strip()


def _strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s).strip()


def _walk_jsonld_for_book(node) -> Optional[dict]:
    """Walk a parsed JSON-LD blob looking for a Book/Product node. Returns
    {title, author, cover_url} or None."""
    if isinstance(node, list):
        for item in node:
            found = _walk_jsonld_for_book(item)
            if found:
                return found
        return None
    if not isinstance(node, dict):
        return None
    if "@graph" in node:
        return _walk_jsonld_for_book(node["@graph"])
    types = node.get("@type")
    if isinstance(types, str):
        types = [types]
    types = [t.lower() for t in (types or [])]
    if not any(t in types for t in ("book", "product", "ebook")):
        # Recurse into nested fields just in case.
        for v in node.values():
            found = _walk_jsonld_for_book(v)
            if found:
                return found
        return None

    title = node.get("name") or node.get("headline")
    author_field = node.get("author")
    if isinstance(author_field, dict):
        author = author_field.get("name")
    elif isinstance(author_field, list):
        names = [
            (a.get("name") if isinstance(a, dict) else str(a))
            for a in author_field
        ]
        author = ", ".join(n for n in names if n)
    elif isinstance(author_field, str):
        author = author_field
    else:
        author = None
    image = node.get("image")
    if isinstance(image, list):
        image = image[0] if image else None
    if isinstance(image, dict):
        image = image.get("url") or image.get("contentUrl")
    return {
        "title": title.strip() if isinstance(title, str) else None,
        "author": author.strip() if isinstance(author, str) else None,
        "cover_url": image.strip() if isinstance(image, str) else None,
    }


def _extract_jsonld_book(html: str) -> Optional[dict]:
    """Find <script type="application/ld+json"> blocks and look for a Book."""
    for m in re.finditer(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.+?)</script>',
        html,
        re.IGNORECASE | re.DOTALL,
    ):
        raw = m.group(1).strip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        found = _walk_jsonld_for_book(data)
        if found and (found.get("title") or found.get("cover_url")):
            return found
    return None


def _classify_source(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if "bookshop.org" in host:
        return "bookshop"
    if "goodreads.com" in host:
        return "goodreads"
    return "manual"


@router.post("/lookup", response_model=BookLookupResponse)
def lookup_book_metadata(body: BookLookupRequest, user: User = Depends(require_auth)):
    """Scrape a Bookshop.org / generic book URL and return its
    title, author, and cover image so the frontend can pre-fill the
    add-book form. Caller can still override any field before saving."""
    url = body.url.strip()
    if not url:
        raise HTTPException(400, "url is required")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise HTTPException(400, "url must start with http(s)://")
    try:
        target = safe_fetch.check(url)
    except safe_fetch.UnsafeURL as e:
        raise HTTPException(400, str(e))

    # Use the system `curl` binary for the fetch rather than httpx — many shops
    # (Akamai-fronted sites especially) TLS-fingerprint the client and serve
    # a ~5KB bot-block stub to anything that isn't a real browser TLS
    # handshake. curl's fingerprint passes, httpx's doesn't.
    ua = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    )
    # Redirects are followed by hand, one hop at a time, so each destination
    # is checked before it is fetched — `-L` would have followed a public URL
    # to a private one without asking. `--resolve` pins the connection to the
    # address that was checked, which is what stops the name answering
    # differently the second time (security audit III, finding 1).
    proc = None
    for _hop in range(safe_fetch.MAX_REDIRECTS + 1):
        try:
            proc = subprocess.run(
                [
                    "curl",
                    "-sS",                  # quiet but report errors
                    "--max-redirs", "0",    # this loop follows them instead
                    "--compressed",         # accept + decompress gzip/br
                    "--max-time", "15",
                    "--max-filesize", "8388608",  # 8 MiB ceiling
                    "--resolve", target.resolve_arg,
                    "-A", ua,
                    "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "-H", "Accept-Language: en-GB,en;q=0.9",
                    "-D", "-",              # headers first, so Location is readable
                    "-w", "\n__FETCH_META__%{url_effective}|%{http_code}\n",
                    target.url,
                ],
                capture_output=True,
                timeout=20,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise HTTPException(502, "Fetch timed out")
        if proc.returncode != 0:
            # curl's own message describes the network it failed to reach, so
            # it is logged rather than returned.
            err = (proc.stderr or b"").decode("utf-8", "replace").strip()
            logger.info("book lookup fetch failed for %s: %s", target.host, err)
            raise HTTPException(502, "Couldn't fetch that URL")
        head, _, _rest = (proc.stdout or b"").partition(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        location = None
        for line in head.decode("latin-1", "replace").split("\r\n")[1:]:
            if line.lower().startswith("location:"):
                location = line.split(":", 1)[1].strip()
        if location and " 3" in status_line:
            try:
                target = safe_fetch.check_redirect(location, target.url)
            except safe_fetch.UnsafeURL as e:
                raise HTTPException(400, str(e))
            continue
        break
    else:
        raise HTTPException(502, "Too many redirects")

    # -D - put the headers on stdout ahead of the body; drop them.
    _head, _, body_bytes = (proc.stdout or b"").partition(b"\r\n\r\n")
    raw = (body_bytes or proc.stdout or b"").decode("utf-8", "replace")
    final_url = url
    status_code = 200
    meta_match = re.search(r"\n__FETCH_META__([^|]+)\|(\d+)\n?$", raw)
    if meta_match:
        final_url = meta_match.group(1)
        try:
            status_code = int(meta_match.group(2))
        except ValueError:
            status_code = 200
        html = raw[: meta_match.start()]
    else:
        html = raw
    if status_code >= 400:
        raise HTTPException(502, f"Fetch returned HTTP {status_code}")

    title: Optional[str] = None
    author: Optional[str] = None
    cover_url: Optional[str] = None

    # 1) JSON-LD — best signal, used by Bookshop.org and most modern shops.
    ld = _extract_jsonld_book(html)
    if ld:
        title = ld.get("title")
        author = ld.get("author")
        cover_url = ld.get("cover_url")

    # 2) Open Graph + meta fallback for anything still missing.
    if not title:
        og_title = _meta_content(html, prop="og:title")
        if og_title:
            title = og_title.strip()
    if not cover_url:
        cover_url = _meta_content(html, prop="og:image")
    if not author:
        author = _meta_content(html, name="author") or _meta_content(html, name="book:author")

    # Normalise relative cover URLs.
    if cover_url and cover_url.startswith("//"):
        cover_url = "https:" + cover_url
    elif cover_url and cover_url.startswith("/"):
        parsed = urlparse(final_url)
        cover_url = f"{parsed.scheme}://{parsed.netloc}{cover_url}"

    # Sometimes the title has trailing edition/subtitle noise we don't want.
    if title:
        title = re.sub(r"\s+", " ", title).strip()
        title = unquote(title)

    return BookLookupResponse(
        url=final_url,
        title=title or None,
        author=author or None,
        cover_url=cover_url or None,
        source=_classify_source(final_url),
    )


@router.post("", response_model=Book, status_code=201)
def create_book(book: BookCreate, user: User = Depends(require_auth)):
    """Add a new book."""
    import psycopg2
    title = book.title.strip()
    author = book.author.strip() if book.author else None
    with get_db_context() as conn:
        try:
            cursor = conn.execute(
                """INSERT INTO books (user_id, title, author, acquired_date, source, status, rating, notes, cover_url)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING *""",
                (user.user_id, title, author,
                 book.acquired_date, book.source, book.status, book.rating, book.notes, book.cover_url)
            )
            row = cursor.fetchone()
            conn.commit()
            return _row_to_book(row)
        except psycopg2.errors.UniqueViolation:
            # idx_books_unique_title_source: (user_email, title, source) is
            # unique (the old Kindle sync upserted on it). If you already
            # have this book under the same source, point you at the
            # existing row rather than dumping a 500.
            conn.rollback()
            cursor = conn.execute(
                "SELECT id, source FROM books WHERE user_id = %s AND title = %s AND source = %s",
                (user.user_id, title, book.source),
            )
            existing = cursor.fetchone()
            detail = (
                f"You already have “{title}” in your library "
                f"(source: {existing['source']}). "
                f"Open it via the search filter or pick a different source."
                if existing
                else f"“{title}” is already in your library."
            )
            raise HTTPException(status_code=409, detail=detail)


@router.put("/{book_id}", response_model=Book)
def update_book(book_id: int, book: BookUpdate, user: User = Depends(require_auth)):
    """Update a book."""
    with get_db_context() as conn:
        # Check exists
        cursor = conn.execute(
            "SELECT * FROM books WHERE id = %s AND user_id = %s",
            (book_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Book not found")

        updates = []
        params = []
        for field in ['title', 'author', 'acquired_date', 'source', 'status', 'rating', 'notes', 'cover_url']:
            value = getattr(book, field, None)
            if value is not None:
                updates.append(f"{field} = %s")
                params.append(value.strip() if isinstance(value, str) else value)

        if not updates:
            raise HTTPException(status_code=400, detail="No fields to update")

        updates.append("updated_at = CURRENT_TIMESTAMP")
        params.extend([book_id, user.user_id])

        cursor = conn.execute(
            f"UPDATE books SET {', '.join(updates)} WHERE id = %s AND user_id = %s RETURNING *",
            params
        )
        row = cursor.fetchone()
        conn.commit()
        return _row_to_book(row)


@router.delete("/{book_id}")
def delete_book(book_id: int, user: User = Depends(require_auth)):
    """Delete a book."""
    with get_db_context() as conn:
        cursor = conn.execute(
            "DELETE FROM books WHERE id = %s AND user_id = %s RETURNING id",
            (book_id, user.user_id)
        )
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Book not found")
        conn.commit()
        return {"status": "deleted"}
