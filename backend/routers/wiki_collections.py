"""Wiki graph, concept map, page properties, and collections.

Mounted on backend.routers.wiki.router (prefix /api/wiki).
"""

import logging
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi import Path as PathParam
from pydantic import BaseModel, Field

from ..auth.dependencies import require_auth, User
from ..services import wiki_cache

logger = logging.getLogger(__name__)
router = APIRouter()


def get_db_context():
    from . import wiki as _parent
    return _parent.get_db_context()


def _extract_links(content: str):
    from . import wiki as _parent
    return _parent._extract_links(content)


def _is_daily_title(title: str):
    from . import wiki as _parent
    return _parent._is_daily_title(title)


def _normalise_title(title: str):
    from . import wiki as _parent
    return _parent._normalise_title(title)


# ─── Graph view ───────────────────────────────────────────────────


@router.get("/graph")
def graph(user: User = Depends(require_auth)):
    """Nodes = pages (existing + ghost targets that are linked-to but not
    yet created). Edges = wikilinks. The frontend renders a force-directed
    graph and lets the user click a node to navigate."""
    with get_db_context() as conn:
        # All pages without correlated per-page COUNT(*) subqueries — degrees
        # are tallied in O(E) from the link rows fetched right below.
        cursor = conn.execute(
            """
            SELECT p.id, p.title, p.is_daily
            FROM wiki_pages p
            WHERE p.user_id = %s
              AND p.title NOT LIKE '\\_\\_supp\\_notes\\_\\_:%%' ESCAPE '\\'
            """,
            (user.user_id,),
        )
        page_rows = cursor.fetchall()

        cursor = conn.execute(
            """
            SELECT l.source_page_id, p.title AS source_title, l.target_title
            FROM wiki_links l
            JOIN wiki_pages p ON p.id = l.source_page_id AND p.user_id = l.user_id
            WHERE l.user_id = %s
              AND p.title NOT LIKE '\\_\\_supp\\_notes\\_\\_:%%' ESCAPE '\\'
            """,
            (user.user_id,),
        )
        link_rows = cursor.fetchall()

    existing_lower = {r["title"].lower() for r in page_rows}
    out_counts: dict[int, int] = {}
    in_counts: dict[str, int] = {}
    ghost_targets: set[str] = set()
    for r in link_rows:
        sid = r["source_page_id"]
        out_counts[sid] = out_counts.get(sid, 0) + 1
        t_low = r["target_title"].lower()
        in_counts[t_low] = in_counts.get(t_low, 0) + 1
        if t_low not in existing_lower:
            ghost_targets.add(r["target_title"])

    nodes = [
        {
            "id": r["title"],
            "is_daily": bool(r["is_daily"]),
            "ghost": False,
            "degree": in_counts.get(r["title"].lower(), 0) + out_counts.get(r["id"], 0),
        }
        for r in page_rows
    ]
    nodes.extend([{"id": t, "is_daily": False, "ghost": True, "degree": 0} for t in ghost_targets])
    edges = [{"source": r["source_title"], "target": r["target_title"]} for r in link_rows]
    return {"nodes": nodes, "edges": edges}


# ─── Concept map ──────────────────────────────────────────────────
# The graph page reads this. /graph above stays for iOS builds cut before
# the concept map shipped; it can go once no installed build calls it.


def _concept_rows(conn, user_id) -> dict:
    cursor = conn.execute(
        "SELECT concept, label, parent, same_as, hidden FROM wiki_concept_map WHERE user_id = %s",
        (user_id,),
    )
    return {r["concept"]: dict(r) for r in cursor.fetchall()}


def _build_concept_map_bundle(user_id):
    """Build or return the cached `(concept_map, resolver, context_index, etag)`
    for `user_id`."""
    cached = wiki_cache.get_cached_concept_map(user_id)
    if cached is not None:
        return cached

    from ..services import wiki_concepts as wc
    supp = "p.title NOT LIKE '\\_\\_supp\\_notes\\_\\_:%%' ESCAPE '\\'"
    with get_db_context() as conn:
        pages = conn.execute(
            f"SELECT p.id, p.title, p.is_daily, p.mode, "
            f"CASE WHEN p.mode <> 'outline' AND strpos(p.content, '[[') > 0 THEN p.content ELSE '' END AS content "
            f"FROM wiki_pages p "
            f"WHERE p.user_id = %s AND {supp}",
            (user_id,),
        ).fetchall()
        outline_total = int(conn.execute(
            f"SELECT COUNT(*) AS n FROM wiki_blocks b "
            f"JOIN wiki_pages p ON p.id = b.page_id AND p.user_id = b.user_id "
            f"WHERE b.user_id = %s AND p.mode = 'outline' AND {supp}",
            (user_id,),
        ).fetchone()["n"])
        blocks = [dict(r) for r in conn.execute(
            f"SELECT b.id, b.page_id, b.parent_block_id, b.content FROM wiki_blocks b "
            f"JOIN wiki_pages p ON p.id = b.page_id AND p.user_id = b.user_id "
            f"WHERE b.user_id = %s AND p.mode = 'outline' AND {supp} "
            f"AND strpos(b.content, '[[') > 0",
            (user_id,),
        ).fetchall()]
        aliases = {
            wc.key(r["alias"]): wc.key(r["title"]) for r in conn.execute(
                "SELECT a.alias, p.title FROM wiki_aliases a "
                "JOIN wiki_pages p ON p.id = a.page_id AND p.user_id = a.user_id "
                "WHERE a.user_id = %s",
                (user_id,),
            ).fetchall()
        }
        rows = _concept_rows(conn, user_id)
    # A markdown-mode page has no blocks; each link-bearing line stands in for one.
    md_bullets = 0
    for p in pages:
        if p["mode"] != "outline" and p["content"]:
            for i, line in enumerate(p["content"].splitlines()):
                if "[[" in line:
                    blocks.append({"id": -(p["id"] * 100000 + i), "page_id": p["id"],
                                   "parent_block_id": None, "content": line})
                    md_bullets += 1
    page_list = [{"id": p["id"], "title": p["title"], "is_daily": bool(p["is_daily"])} for p in pages]
    m = wc.build(blocks, page_list, aliases, rows, _extract_links, total_bullets=outline_total + md_bullets)
    resolve = wc.make_resolver(aliases, rows)
    return wiki_cache.store_cached_concept_map(user_id, m, resolve)


def _build_concept_map(user_id):
    """The built concept map, and the resolver it was built with, so a page
    title can be looked up the way its links were counted."""
    m, resolve, _idx, _etag = _build_concept_map_bundle(user_id)
    return m, resolve


@router.get("/concept-map")
def concept_map(
    user: User = Depends(require_auth),
    request: Request = None,
    response: Response = None,
):
    """Concepts (link targets and pages), how often each is linked, which
    pairs are linked together, and the by-meaning grouping from
    wiki_concept_map. See services/wiki_concepts.py."""
    m, _resolve, _idx, etag = _build_concept_map_bundle(user.user_id)
    if request is not None and wiki_cache.etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, no-cache"})
    if response is not None:
        response.headers["ETag"] = etag
        response.headers["Cache-Control"] = "private, no-cache"
    return m


@router.get("/concept-context/{title:path}")
def concept_context(title: str, user: User = Depends(require_auth)):
    """Where one page sits in the concept map: its groups, the rest of its
    group, and what it's linked alongside. For the foot of the page."""
    from ..services import wiki_concepts as wc
    _m, resolve, idx, _etag = _build_concept_map_bundle(user.user_id)
    return wc.context_indexed(idx, resolve(title))


class ConceptBody(BaseModel):
    parent: Optional[str] = Field(None, max_length=500)
    same_as: Optional[str] = Field(None, max_length=500)
    hidden: bool = False
    label: Optional[str] = Field(None, max_length=500)


@router.put("/concept-map/{concept:path}")
def set_concept(concept: str, body: ConceptBody, user: User = Depends(require_auth)):
    """Place one concept: group it under `parent`, fold it into `same_as`, or
    hide it. Every field is replaced, so send the whole placement. A
    placement with nothing in it deletes the row."""
    from ..services import wiki_concepts as wc
    k = wc.key(concept)
    if not k:
        raise HTTPException(400, "empty concept")
    parent = body.parent.strip() if body.parent and body.parent.strip() else None
    same_as = body.same_as.strip() if body.same_as and body.same_as.strip() else None
    label = body.label.strip() if body.label and body.label.strip() else None
    if parent and wc.key(parent) == k or same_as and wc.key(same_as) == k:
        raise HTTPException(400, "a concept can't be grouped under or merged into itself")
    with get_db_context() as conn:
        rows = _concept_rows(conn, user.user_id)
        if parent and wc.would_cycle(k, parent, rows):
            raise HTTPException(400, f"{parent} is already grouped under {concept}")
        if not (parent or same_as or body.hidden or label):
            conn.execute("DELETE FROM wiki_concept_map WHERE user_id = %s AND concept = %s",
                         (user.user_id, k))
        else:
            conn.execute(
                """
                INSERT INTO wiki_concept_map (user_id, concept, label, parent, same_as, hidden, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (user_id, concept) DO UPDATE SET
                    label = EXCLUDED.label, parent = EXCLUDED.parent, same_as = EXCLUDED.same_as,
                    hidden = EXCLUDED.hidden, updated_at = now()
                """,
                (user.user_id, k, label, wc.key(parent) if parent else None,
                 wc.key(same_as) if same_as else None, body.hidden),
            )
        # A new group with no page of its own keeps the casing it was typed
        # with ("Selling Morse"), since there's no page title to take it from.
        if parent and wc.key(parent) not in rows:
            has_page = conn.execute(
                "SELECT 1 FROM wiki_pages WHERE user_id = %s AND lower(title) = %s",
                (user.user_id, wc.key(parent)),
            ).fetchone()
            if not has_page:
                conn.execute(
                    "INSERT INTO wiki_concept_map (user_id, concept, label) VALUES (%s, %s, %s) "
                    "ON CONFLICT (user_id, concept) DO NOTHING",
                    (user.user_id, wc.key(parent), parent),
                )
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"concept": k, "parent": parent, "same_as": same_as, "hidden": body.hidden, "label": label}



# ─── Collections (pages listed as a table) ────────────────────────
# A collection page carries a schema in wiki_pages.properties; its members
# are the concepts grouped under it in wiki_concept_map, and each member page
# carries values for the schema. See services/wiki_collections.py.


def _page_by_title(conn, user_id, title: str):
    """Single-query lookup matching exact title > alias > case-insensitive title."""
    return conn.execute(
        """
        SELECT id, title, properties, updated_at
        FROM (
            SELECT p.id, p.title, p.properties, p.updated_at,
                   CASE WHEN p.title = %s THEN 0 ELSE 2 END AS prio
            FROM wiki_pages p
            WHERE p.user_id = %s AND lower(p.title) = lower(%s)
            UNION ALL
            SELECT p.id, p.title, p.properties, p.updated_at, 1 AS prio
            FROM wiki_aliases a
            JOIN wiki_pages p ON p.id = a.page_id AND p.user_id = a.user_id
            WHERE a.user_id = %s AND lower(a.alias) = lower(%s)
        ) matched
        ORDER BY prio, id
        LIMIT 1
        """,
        (title, user_id, title, user_id, title),
    ).fetchone()


def _collection_of(conn, user_id, title: str):
    """The collection page this page is grouped under, if it's grouped under one."""
    from ..services import wiki_collections as wcol, wiki_concepts as wc
    row = conn.execute(
        "SELECT parent FROM wiki_concept_map WHERE user_id = %s AND concept = %s",
        (user_id, wc.key(title)),
    ).fetchone()
    if not row or not row["parent"]:
        return None
    parent = _page_by_title(conn, user_id, row["parent"])
    if not parent or not wcol.is_collection(parent["properties"]):
        return None
    return parent


@router.get("/page/{title}/properties")
def page_properties(title: str, user: User = Depends(require_auth)):
    """A page's structured fields, and the collection it belongs to (whose
    schema says which fields it has). Both empty for an ordinary page."""
    from ..services import wiki_collections as wcol, wiki_concepts as wc
    title = _normalise_title(title)
    with get_db_context() as conn:
        row = conn.execute(
            """
            WITH target AS (
                SELECT id, title, properties, updated_at
                FROM (
                    SELECT p.id, p.title, p.properties, p.updated_at,
                           CASE WHEN p.title = %s THEN 0 ELSE 2 END AS prio
                    FROM wiki_pages p
                    WHERE p.user_id = %s AND lower(p.title) = lower(%s)
                    UNION ALL
                    SELECT p.id, p.title, p.properties, p.updated_at, 1 AS prio
                    FROM wiki_aliases a
                    JOIN wiki_pages p ON p.id = a.page_id AND p.user_id = a.user_id
                    WHERE a.user_id = %s AND lower(a.alias) = lower(%s)
                ) matched
                ORDER BY prio, id
                LIMIT 1
            )
            SELECT t.id, t.title, t.properties, cm.parent
            FROM target t
            LEFT JOIN wiki_concept_map cm
              ON cm.user_id = %s AND cm.concept = lower(btrim(regexp_replace(t.title, '\\s+', ' ', 'g')))
            """,
            (title, user.user_id, title, user.user_id, title, user.user_id),
        ).fetchone()
        if row:
            props = row["properties"] or {}
            parent_key = row["parent"]
            coll = _page_by_title(conn, user.user_id, parent_key) if parent_key else None
            if coll and not wcol.is_collection(coll["properties"]):
                coll = None
        else:
            props = {}
            coll = _collection_of(conn, user.user_id, title)
    return {
        "properties": props,
        "collection": {"title": coll["title"], "fields": coll["properties"]["fields"]} if coll else None,
    }


class PropertiesBody(BaseModel):
    properties: dict


@router.put("/page/{title}/properties")
def set_page_properties(title: str, body: PropertiesBody, user: User = Depends(require_auth)):
    """Replace a page's fields. A collection page sends its schema
    (`view: collection`, `fields`); a member page sends values, checked
    against its collection's schema."""
    import json
    from ..services import wiki_collections as wcol
    title = _normalise_title(title)
    with get_db_context() as conn:
        page = _page_by_title(conn, user.user_id, title)
        if not page:
            raise HTTPException(404, "page not found")
        if body.properties.get("view") == "collection":
            # Making a page a collection, or editing one, is a schema change:
            # it may convert values already stored on its members.
            return {"properties": _apply_schema(conn, user.user_id, page, body.properties)}
        coll = _collection_of(conn, user.user_id, page["title"])
        if not coll:
            raise HTTPException(400, "this page isn't in a collection, so it has no fields")
        try:
            props = wcol.validate_values(coll["properties"]["fields"], body.properties)
        except ValueError as e:
            raise HTTPException(400, str(e))
        conn.execute(
            "UPDATE wiki_pages SET properties = %s::jsonb, updated_at = NOW() WHERE id = %s AND user_id = %s",
            (json.dumps(props), page["id"], user.user_id),
        )
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"properties": props}


@router.patch("/page/{title}/properties")
def patch_page_properties(title: str, body: PropertiesBody, user: User = Depends(require_auth)):
    """Change some of a member page's fields and leave the rest: what a table
    cell sends, so two quick edits on one row can't overwrite each other.
    A null value clears the field."""
    import json
    from ..services import wiki_collections as wcol
    title = _normalise_title(title)
    with get_db_context() as conn:
        page = _page_by_title(conn, user.user_id, title)
        if not page:
            raise HTTPException(404, "page not found")
        coll = _collection_of(conn, user.user_id, page["title"])
        if not coll:
            raise HTTPException(400, "this page isn't in a collection, so it has no fields")
        fields = coll["properties"]["fields"]
        merged = {**wcol.clean_values(fields, page["properties"] or {}), **body.properties}
        merged = {k: v for k, v in merged.items() if v is not None}
        try:
            props = wcol.validate_values(fields, merged)
        except ValueError as e:
            raise HTTPException(400, str(e))
        conn.execute(
            "UPDATE wiki_pages SET properties = %s::jsonb, updated_at = NOW() WHERE id = %s AND user_id = %s",
            (json.dumps(props), page["id"], user.user_id),
        )
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"properties": props}


def _collection_items(conn, user_id, coll) -> list:
    from ..services import wiki_collections as wcol, wiki_concepts as wc
    fields = coll["properties"]["fields"]
    members = conn.execute(
        "SELECT concept, label FROM wiki_concept_map WHERE user_id = %s AND parent = %s "
        "AND same_as IS NULL AND NOT hidden",
        (user_id, wc.key(coll["title"])),
    ).fetchall()
    if not members:
        return []
    keys = [m["concept"] for m in members]
    pages = {
        wc.key(r["title"]): r for r in conn.execute(
            "SELECT id, title, properties, updated_at FROM wiki_pages WHERE user_id = %s AND lower(title) = ANY(%s)",
            (user_id, keys),
        ).fetchall()
    }
    reach = {k: {k} for k in keys}
    page_ids = {p["id"]: k for k, p in pages.items()}
    if page_ids:
        for a in conn.execute(
            "SELECT page_id, alias FROM wiki_aliases WHERE user_id = %s AND page_id = ANY(%s)",
            (user_id, list(page_ids)),
        ).fetchall():
            reach[page_ids[a["page_id"]]].add(wc.key(a["alias"]))
    names = sorted({n for ns in reach.values() for n in ns})
    links = conn.execute(
        "SELECT p.title AS source_title, lower(l.target_title) AS target FROM wiki_links l "
        "JOIN wiki_pages p ON p.id = l.source_page_id "
        "WHERE l.user_id = %s AND p.is_daily AND lower(l.target_title) = ANY(%s)",
        (user_id, names),
    ).fetchall()
    stats = wcol.mention_stats([dict(r) for r in links], reach)
    labels = {m["concept"]: m["label"] for m in members}
    items = []
    for k in keys:
        p = pages.get(k)
        items.append({
            "title": p["title"] if p else (labels[k] or k),
            "has_page": bool(p),
            "key": k,
            "properties": wcol.clean_values(fields, (p["properties"] if p else None) or {}),
            "updated_at": p["updated_at"].isoformat() if p and p["updated_at"] else None,
            **stats[k],
        })
    return wcol.sort_items(items, fields)


@router.get("/collection/{title}")
def get_collection(title: str, user: User = Depends(require_auth)):
    from ..services import wiki_collections as wcol
    title = _normalise_title(title)
    with get_db_context() as conn:
        coll = _page_by_title(conn, user.user_id, title)
        if not coll or not wcol.is_collection(coll["properties"]):
            raise HTTPException(404, "not a collection")
        items = _collection_items(conn, user.user_id, coll)
    view = coll["properties"]
    return {
        "title": coll["title"], "fields": view["fields"], "items": items,
        "item": view.get("item") or "item", "title_label": view.get("title_label") or (view.get("item") or "item").capitalize(),
        "sort": view.get("sort"), "order": view.get("order") or [],
    }


def _apply_schema(conn, user_id, coll, payload: dict) -> dict:
    """Save a collection's schema and carry its members' values across:
    deleted columns' values go, retyped ones convert where they fit, renamed
    select options rename on every page. One transaction."""
    import json
    from ..services import wiki_collections as wcol
    old = coll["properties"] if wcol.is_collection(coll["properties"]) else {}
    old_fields = old.get("fields") or []
    try:
        fields = wcol.validate_fields(payload.get("fields"), taken={f["key"] for f in old_fields})
        view = wcol.validate_view(payload, old or None)
    except ValueError as e:
        raise HTTPException(400, str(e))
    members = []
    if old_fields:
        keys = [r["concept"] for r in conn.execute(
            "SELECT concept FROM wiki_concept_map WHERE user_id = %s AND parent = %s",
            (user_id, wc_key(coll["title"])),
        ).fetchall()]
        if keys:
            members = conn.execute(
                "SELECT id, properties FROM wiki_pages WHERE user_id = %s AND lower(title) = ANY(%s)",
                (user_id, keys),
            ).fetchall()
    fields = wcol.grow_select_options(old_fields, fields, [m["properties"] or {} for m in members])
    renames = payload.get("option_renames") or {}
    if not isinstance(renames, dict):
        raise HTTPException(400, "option_renames is {field: {old: new}}")
    transform = wcol.plan_schema_change(old_fields, fields, renames)
    for m in members:
        before = m["properties"] or {}
        after = transform(before)
        if after != before:
            conn.execute("UPDATE wiki_pages SET properties = %s::jsonb WHERE id = %s AND user_id = %s",
                         (json.dumps(after), m["id"], user_id))
    props = {**view, "fields": fields}
    conn.execute("UPDATE wiki_pages SET properties = %s::jsonb, updated_at = NOW() WHERE id = %s AND user_id = %s",
                 (json.dumps(props), coll["id"], user_id))
    conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user_id)
    return props


def wc_key(s: str) -> str:
    from ..services import wiki_concepts as wc
    return wc.key(s)


@router.put("/collection/{title}/schema")
def set_collection_schema(title: str, body: PropertiesBody, user: User = Depends(require_auth)):
    """Columns renamed, added, deleted, retyped, reordered or hidden; the
    sort; the manual row order. Send the whole schema; `option_renames`
    ({field: {old: new}}) renames select options in place."""
    from ..services import wiki_collections as wcol
    title = _normalise_title(title)
    with get_db_context() as conn:
        coll = _page_by_title(conn, user.user_id, title)
        if not coll or not wcol.is_collection(coll["properties"]):
            raise HTTPException(404, "not a collection")
        props = _apply_schema(conn, user.user_id, coll, body.properties)
    return {"properties": props}


class CollectionItemBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    properties: dict = Field(default_factory=dict)


@router.post("/collection/{title}/items")
def add_collection_item(title: str, body: CollectionItemBody, user: User = Depends(require_auth)):
    """New member: creates the page (markdown, empty) if it doesn't exist,
    groups it under the collection, and sets its fields."""
    import json
    from ..services import wiki_collections as wcol, wiki_concepts as wc
    title = _normalise_title(title)
    item_title = _normalise_title(body.title)
    if _is_daily_title(item_title):
        raise HTTPException(400, "a daily note can't be a collection item")
    with get_db_context() as conn:
        coll = _page_by_title(conn, user.user_id, title)
        if not coll or not wcol.is_collection(coll["properties"]):
            raise HTTPException(404, "not a collection")
        if wc.key(item_title) == wc.key(coll["title"]):
            raise HTTPException(400, "a collection can't contain itself")
        try:
            props = wcol.validate_values(coll["properties"]["fields"], body.properties)
        except ValueError as e:
            raise HTTPException(400, str(e))
        page = _page_by_title(conn, user.user_id, item_title)
        if page:
            if props:
                merged = {**(page["properties"] or {}), **props}
                conn.execute("UPDATE wiki_pages SET properties = %s::jsonb WHERE id = %s AND user_id = %s",
                             (json.dumps(merged), page["id"], user.user_id))
            item_title = page["title"]
        else:
            conn.execute(
                "INSERT INTO wiki_pages (user_id, title, content, mode, is_daily, properties) "
                "VALUES (%s, %s, '', 'markdown', FALSE, %s::jsonb)",
                (user.user_id, item_title, json.dumps(props)),
            )
        conn.execute(
            """
            INSERT INTO wiki_concept_map (user_id, concept, parent, updated_at) VALUES (%s, %s, %s, now())
            ON CONFLICT (user_id, concept) DO UPDATE SET parent = EXCLUDED.parent, same_as = NULL,
                hidden = FALSE, updated_at = now()
            """,
            (user.user_id, wc.key(item_title), wc.key(coll["title"])),
        )
        conn.commit()
    wiki_cache.invalidate_user_wiki_cache(user.user_id)
    return {"title": item_title, "collection": coll["title"]}

