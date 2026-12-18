#!/usr/bin/env python3
"""Unit & regression tests for HUD-534 server-side Wiki performance optimizations.

Run directly:
    .venv/bin/python backend/services/test_hud534_wiki_perf.py
"""

from __future__ import annotations

import contextlib
import datetime
import os
import sqlite3
import sys
import time
import types
from unittest import mock

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, REPO_ROOT)

from fastapi import Response  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from backend.migrations import m261_wiki_perf_indexes  # noqa: E402
from backend.routers import wiki, wiki_collections, wiki_resolve  # noqa: E402
from backend.services import disclosure, wiki_ai_notes, wiki_cache, wiki_concepts as wc  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


# ─── 1. Migration m261 ────────────────────────────────────────────────


def test_m261_migration():
    check("m261 version is 261", m261_wiki_perf_indexes.MIGRATION_VERSION == 261)

    # Postgres path: autocommit toggled & CONCURRENTLY used for all 5 indexes.
    executed: list[str] = []

    class FakePgRaw:
        def __init__(self):
            self.autocommit = False
            self.autocommit_seen: list[bool] = []

        def cursor(self):
            raw = self

            class Cur:
                def execute(self, sql, params=None):
                    if "to_regclass" in sql:
                        return
                    raw.autocommit_seen.append(raw.autocommit)
                    executed.append(sql)

                def fetchone(self):
                    return ("public.ok",)

                def close(self):
                    pass

            return Cur()

    class FakePgConn:
        def __init__(self):
            self._conn = FakePgRaw()

        def commit(self):
            pass

    pg_conn = FakePgConn()
    with mock.patch.object(m261_wiki_perf_indexes, "_is_postgres", return_value=True):
        m261_wiki_perf_indexes.migrate(pg_conn)
    check("m261 runs 5 index DDL statements on Postgres", len(executed) == 5, str(len(executed)))
    check("m261 uses CONCURRENTLY on every Postgres index",
          all("CREATE INDEX CONCURRENTLY IF NOT EXISTS" in s for s in executed))
    check("m261 runs every Postgres index under autocommit=True",
          all(pg_conn._conn.autocommit_seen))
    check("m261 restores prior autocommit=False", pg_conn._conn.autocommit is False)
    expected_names = {
        "idx_wiki_pages_user_title_lower",
        "idx_wiki_blocks_user_parent_pos",
        "idx_wiki_blocks_user_root_created",
        "idx_wiki_links_user_source_author",
        "idx_wiki_concept_map_user_parent",
    }
    check("m261 creates all 5 expected indexes",
          all(any(name in s for s in executed) for name in expected_names))

    # SQLite fallback: idempotent on a minimal schema.
    sq = sqlite3.connect(":memory:")
    sq.executescript("""
        CREATE TABLE wiki_pages (id INTEGER PRIMARY KEY, user_id INT, title TEXT);
        CREATE TABLE wiki_blocks (id INTEGER PRIMARY KEY, user_id INT, parent_block_id INT, position INT, created_at TEXT);
        CREATE TABLE wiki_links (id INTEGER PRIMARY KEY, user_id INT, source_page_id INT, author TEXT);
        CREATE TABLE wiki_concept_map (user_id INT, concept TEXT, parent TEXT);
    """)

    class FakeSqliteConn:
        is_postgres = False

        def execute(self, sql):
            return sq.execute(sql)

        def commit(self):
            sq.commit()

    sconn = FakeSqliteConn()
    m261_wiki_perf_indexes.migrate(sconn)
    m261_wiki_perf_indexes.migrate(sconn)  # idempotent
    idx_names = {r[0] for r in sq.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
    check("m261 SQLite fallback creates all 5 indexes idempotently",
          expected_names.issubset(idx_names), str(idx_names))


# ─── 2. wiki_cache & SECURITY.md ──────────────────────────────────────


def test_wiki_cache():
    wiki_cache.invalidate_user_wiki_cache(None)
    m1 = {"nodes": [{"id": "a", "label": "A", "mentions": 1, "parent": None, "is_group": False, "has_page": True}], "edges": [], "groups": [], "stats": {"u": 1}}
    m2 = {"nodes": [{"id": "b", "label": "B", "mentions": 1, "parent": None, "is_group": False, "has_page": True}], "edges": [], "groups": [], "stats": {"u": 2}}
    wiki_cache.store_cached_concept_map(1, m1, lambda x: x)
    wiki_cache.store_cached_concept_map(2, m2, lambda x: x)

    got1 = wiki_cache.get_cached_concept_map(1)
    got2 = wiki_cache.get_cached_concept_map(2)
    check("user 1 gets only user 1 cache entry", got1 is not None and got1[0] == m1)
    check("user 2 gets only user 2 cache entry", got2 is not None and got2[0] == m2)

    wiki_cache.invalidate_user_wiki_cache(1)
    check("invalidation removes user 1", wiki_cache.get_cached_concept_map(1) is None)
    check("invalidation keeps user 2 intact", wiki_cache.get_cached_concept_map(2) is not None)

    # TTL expiry
    with mock.patch.object(wiki_cache, "CONCEPT_CACHE_TTL_SECONDS", 0.01):
        wiki_cache.store_cached_concept_map(3, m1, lambda x: x)
        time.sleep(0.02)
        check("expired entry returns None", wiki_cache.get_cached_concept_map(3) is None)

    # Bounded eviction
    wiki_cache.invalidate_user_wiki_cache(None)
    with mock.patch.object(wiki_cache, "CONCEPT_CACHE_MAX_ENTRIES", 4):
        for uid in range(10):
            wiki_cache.store_cached_concept_map(uid, m1, lambda x: x)
        check("cache stays bounded at CONCEPT_CACHE_MAX_ENTRIES",
              len(wiki_cache._CONCEPT_CACHE) <= 4, str(len(wiki_cache._CONCEPT_CACHE)))
    wiki_cache.invalidate_user_wiki_cache(None)

    # ETag helpers
    et = wiki_cache.make_weak_etag({"a": 1, "b": [2, 3]})
    check("weak ETag format", et.startswith('W/"') and et.endswith('"'), et)
    check("etag_matches exact", wiki_cache.etag_matches(et, et))
    check("etag_matches strong equivalent", wiki_cache.etag_matches(et[2:], et))
    check("etag_matches comma list", wiki_cache.etag_matches(f'W/"other", {et}', et))
    check("etag_matches wildcard", wiki_cache.etag_matches("*", et))
    check("etag_matches mismatch", not wiki_cache.etag_matches('W/"nope"', et))
    check("etag_matches None", not wiki_cache.etag_matches(None, et))

    # Security & account deletion invariants
    sec_md = open(os.path.join(REPO_ROOT, "SECURITY.md"), encoding="utf-8").read()
    acct_py = open(os.path.join(REPO_ROOT, "backend", "services", "account_data.py"), encoding="utf-8").read()
    check("SECURITY.md documents wiki_cache.py", "backend/services/wiki_cache.py" in sec_md)
    check("account_data.py invalidates wiki_cache on account deletion",
          "invalidate_user_wiki_cache" in acct_py)


# ─── 3. wiki_concepts indexed context & total_bullets ─────────────────


def test_wiki_concepts_indexed_parity():
    pages = [
        {"id": 1, "title": "2026-10-01", "is_daily": True, "mode": "outline", "content": ""},
        {"id": 2, "title": "Longevity", "is_daily": False, "mode": "markdown",
         "content": "Linked to [[Sleep]] and [[Exercise]]"},
        {"id": 3, "title": "Sleep", "is_daily": False, "mode": "outline", "content": ""},
        {"id": 4, "title": "Exercise", "is_daily": False, "mode": "outline", "content": ""},
        {"id": 5, "title": "Health", "is_daily": False, "mode": "outline", "content": ""},
        {"id": 6, "title": "Nutrition", "is_daily": False, "mode": "outline", "content": ""},
        {"id": 7, "title": "Random Note", "is_daily": False, "mode": "markdown", "content": "No links here"},
    ]
    all_blocks = [
        {"id": 10, "page_id": 1, "parent_block_id": None, "content": "Worked on [[Longevity]] and [[Sleep]]"},
        {"id": 11, "page_id": 1, "parent_block_id": 10, "content": "Sub-bullet about [[Exercise]]"},
        {"id": 12, "page_id": 1, "parent_block_id": None, "content": "Plain note with no wikilinks"},
        {"id": 13, "page_id": 3, "parent_block_id": None, "content": "Tracking [[Longevity]] and [[Nutrition]]"},
        {"id": 14, "page_id": 4, "parent_block_id": None, "content": "Another plain note"},
    ]
    link_blocks = [b for b in all_blocks if "[[" in b["content"]]
    aliases = {"healthspan": "longevity"}
    placements = {
        "longevity": {"concept": "longevity", "parent": "health", "same_as": None, "hidden": False, "label": None},
        "sleep": {"concept": "sleep", "parent": "health", "same_as": None, "hidden": False, "label": None},
        "exercise": {"concept": "exercise", "parent": "health", "same_as": None, "hidden": False, "label": None},
        "nutrition": {"concept": "nutrition", "parent": "health", "same_as": None, "hidden": False, "label": None},
        "health": {"concept": "health", "parent": "life", "same_as": None, "hidden": False, "label": None},
        "life": {"concept": "life", "parent": None, "same_as": None, "hidden": False, "label": "Life"},
    }

    resolver = wc.make_resolver(aliases, placements)
    full_map = wc.build(all_blocks, pages, aliases, placements, wiki._extract_links)
    filtered_map = wc.build(
        link_blocks, pages, aliases, placements, wiki._extract_links, total_bullets=len(all_blocks)
    )
    check("pre-filtered build matches full build exactly", full_map == filtered_map)

    idx = wc.build_context_index(filtered_map)
    for title in ("Longevity", "Healthspan", "Sleep", "Health", "Life", "Random Note", "Nonexistent"):
        for lim in (2, 10):
            expected = wc.context(full_map, resolver(title), limit=lim)
            actual = wc.context_indexed(idx, resolver(title), limit=lim)
            check(f"context_indexed parity for {title!r} (limit={lim})",
                  actual == expected, f"\nexpected={expected}\nactual={actual}")


# ─── 4. POST /api/wiki/resolve-batch + APOE gating ───────────────────


def test_resolve_batch_and_apoe_gating():
    check("disclosure.ROUTES registers POST /api/wiki/resolve-batch",
          ("POST", "/api/wiki/resolve-batch") in disclosure.ROUTES)

    # Pydantic validation
    try:
        wiki_resolve.ResolveBatchBody(items=[])
        check("empty batch rejected", False)
    except ValidationError:
        check("empty batch rejected", True)

    try:
        wiki_resolve.ResolveBatchBody(items=[{"type": "gene", "q": f"G{i}"} for i in range(51)])
        check(">50 batch rejected", False)
    except ValidationError:
        check(">50 batch rejected", True)

    # Fake DB for gene + book + miss + dedupe + APOE gating
    gene_queries = 0

    class FakeBatchConn:
        def execute(self, sql, params=()):
            nonlocal gene_queries
            if "FROM user_gene_variant_counts" in sql:
                gene_queries += 1
                wanted = set(params[1])
                rows = []
                if "ugt1a1" in wanted:
                    rows.append({"symbol": "UGT1A1", "variant_count": 4, "max_magnitude": 2.5})
                if "tomm40" in wanted:
                    rows.append({"symbol": "TOMM40", "variant_count": 9, "max_magnitude": 3.0})
                if "apoe" in wanted:
                    rows.append({"symbol": "APOE", "variant_count": 2, "max_magnitude": 3.5})
                return types.SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: rows[0] if rows else None)
            if "FROM books" in sql:
                q = params[1]
                if q.lower() == "dune":
                    row = {"id": 7, "title": "Dune", "author": "Frank Herbert",
                           "cover_url": None, "status": "read", "rating": 5}
                    return types.SimpleNamespace(fetchone=lambda: row, fetchall=lambda: [row])
                return types.SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
            return types.SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    @contextlib.contextmanager
    def fake_ctx():
        yield FakeBatchConn()

    class U:
        user_id = 42

    body = wiki_resolve.ResolveBatchBody(items=[
        {"type": "gene", "q": "APOE"},
        {"type": "gene", "q": "UGT1A1"},
        {"type": "gene", "q": "ugt1a1"},  # duplicate, different case
        {"type": "gene", "q": "TOMM40"},  # aggregate gene adjacent to APOE
        {"type": "book", "q": "Dune"},
        {"type": "book", "q": "Missing Book"},
    ])

    with mock.patch.object(wiki_resolve, "get_db_context", fake_ctx), \
         mock.patch.object(disclosure, "apoe_hidden", return_value=True), \
         mock.patch.object(disclosure, "visible_gene_counts",
                           return_value={"TOMM40": {"n": 3, "max_magnitude": 1.5}}) as vis_mock:
        res = wiki_resolve.resolve_batch(body, U())

    results = res["results"]
    check("batch returns exact item count in order", len(results) == 6)
    check("hidden APOE returns hidden_by_preference=True",
          results[0] is not None and results[0].get("hidden_by_preference") is True
          and results[0]["variant_count"] is None)
    check("UGT1A1 resolved", results[1] is not None and results[1]["variant_count"] == 4)
    check("duplicate gene resolved identically", results[2] == results[1])
    check("batch queried user_gene_variant_counts only ONCE", gene_queries == 1, str(gene_queries))
    check("aggregate gene TOMM40 uses visible_gene_counts when APOE hidden",
          results[3] is not None and results[3]["variant_count"] == 3 and results[3]["max_magnitude"] == 1.5)
    check("visible_gene_counts called once for aggregate gene", vis_mock.call_count == 1)
    check("book match resolved", results[4] is not None and results[4]["title"] == "Dune")
    check("book miss returns None (not 404)", results[5] is None)

    # When APOE is NOT hidden, APOE resolves normally from user_gene_variant_counts.
    with mock.patch.object(wiki_resolve, "get_db_context", fake_ctx), \
         mock.patch.object(disclosure, "apoe_hidden", return_value=False):
        res_shown = wiki_resolve.resolve_batch(
            wiki_resolve.ResolveBatchBody(items=[{"type": "gene", "q": "APOE"}]), U()
        )
    check("shown APOE returns real count without hidden_by_preference",
          res_shown["results"][0]["variant_count"] == 2
          and "hidden_by_preference" not in res_shown["results"][0])


# ─── 5. GET /api/wiki/today?include=full vs default ──────────────────


def test_today_include_full():
    now = datetime.datetime(2026, 12, 7, 9, 0, 0)
    page_row = {
        "id": 99, "title": "2026-12-07", "content": "", "mode": "outline",
        "mood": 4, "is_daily": True, "created_at": now, "updated_at": now,
    }
    block_row = {
        "id": 501, "page_id": 99, "parent_block_id": None, "position": 0,
        "content": "Morning coffee", "created_at": now,
    }

    class FakeTodayConn:
        def execute(self, sql, params=()):
            if "FROM wiki_pages" in sql:
                return types.SimpleNamespace(fetchone=lambda: page_row, fetchall=lambda: [page_row])
            if "FROM wiki_blocks" in sql:
                return types.SimpleNamespace(fetchall=lambda: [block_row])
            if "FROM wiki_aliases" in sql:
                return types.SimpleNamespace(fetchall=lambda: [{"alias": "TodayAlias"}])
            if "FROM wiki_ai_notes" in sql:
                return types.SimpleNamespace(fetchall=lambda: [])
            if "FROM daily_diary" in sql:
                return types.SimpleNamespace(fetchone=lambda: {"gratitude": "Sunshine"})
            return types.SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

        def commit(self):
            pass

    @contextlib.contextmanager
    def fake_ctx():
        yield FakeTodayConn()

    class U:
        user_id = 1

    with mock.patch.object(wiki, "get_db_context", fake_ctx), \
         mock.patch.object(wiki, "_gratitude_for_daily", return_value=[{"id": 1, "body": "Sunshine"}]):
        default_out = wiki.get_today(user=U(), include=None)
        full_out = wiki.get_today(user=U(), include="full")

    check("default /today keeps lightweight _row_to_page shape (empty blocks, no ai_notes/gratitude)",
          default_out["blocks"] == []
          and "ai_notes" not in default_out
          and "ai_note_items" not in default_out
          and "gratitude" not in default_out, str(default_out.keys()))
    check("/today?include=full returns blocks, aliases, ai_notes, ai_note_items, gratitude",
          all(k in full_out for k in ("blocks", "aliases", "ai_notes", "ai_note_items", "gratitude"))
          and len(full_out["blocks"]) == 1
          and full_out["blocks"][0]["content"] == "Morning coffee"
          and full_out["aliases"] == ["TodayAlias"]
          and full_out["gratitude"] == [{"id": 1, "body": "Sunshine"}], str(full_out))


# ─── 6. ETag / 304 on /pages and /concept-map ────────────────────────


def test_etag_304():
    now = datetime.datetime(2026, 12, 7, 10, 0, 0)
    rows = [{"id": 1, "title": "Longevity", "is_daily": False, "mood": None, "updated_at": now}]

    class FakePagesConn:
        def execute(self, sql, params=()):
            return types.SimpleNamespace(fetchall=lambda: rows)

    @contextlib.contextmanager
    def fake_ctx():
        yield FakePagesConn()

    class U:
        user_id = 77

    resp = Response()
    req_empty = types.SimpleNamespace(headers={})
    with mock.patch.object(wiki, "get_db_context", fake_ctx):
        data = wiki.list_pages(user=U(), q=None, limit=500, request=req_empty, response=resp)
        etag = resp.headers.get("etag")
        check("/pages sets weak ETag", bool(etag and etag.startswith('W/"')), str(etag))
        check("/pages returns list payload", isinstance(data, list) and len(data) == 1)

        req_hit = types.SimpleNamespace(headers={"if-none-match": etag})
        hit_resp = wiki.list_pages(user=U(), q=None, limit=500, request=req_hit, response=Response())
        check("/pages returns 304 on matching If-None-Match",
              isinstance(hit_resp, Response) and hit_resp.status_code == 304)

    # /concept-map ETag + 304
    wiki_cache.invalidate_user_wiki_cache(None)
    _m, _r, _idx, bundle_etag = wiki_cache.store_cached_concept_map(
        77, {"nodes": [], "edges": [], "groups": [], "stats": {}}, lambda x: x
    )
    cm_resp = Response()
    cm_data = wiki_collections.concept_map(user=U(), request=req_empty, response=cm_resp)
    check("/concept-map sets weak ETag", cm_resp.headers.get("etag") == bundle_etag)
    check("/concept-map returns dict", isinstance(cm_data, dict))
    cm_304 = wiki_collections.concept_map(
        user=U(), request=types.SimpleNamespace(headers={"if-none-match": bundle_etag}), response=Response()
    )
    check("/concept-map returns 304 on matching If-None-Match",
          isinstance(cm_304, Response) and cm_304.status_code == 304)
    wiki_cache.invalidate_user_wiki_cache(None)


# ─── 7. patch_block skips link refresh when no [[ changed ────────────


def test_patch_block_link_refresh_gating():
    now = datetime.datetime(2026, 12, 7, 10, 0, 0)

    def run_patch(old_content: str, body: wiki.BlockPatch) -> int:
        refreshes = 0
        block_row = {
            "id": 10, "page_id": 1, "user_id": 1, "parent_block_id": None, "position": 0,
            "content": old_content, "created_at": now,
        }

        class FakePatchConn:
            def execute(self, sql, params=()):
                if "FROM wiki_blocks WHERE id = %s" in sql:
                    return types.SimpleNamespace(fetchone=lambda: block_row)
                if "UPDATE wiki_blocks SET" in sql and "RETURNING" in sql:
                    updated = dict(block_row)
                    if body.content is not None:
                        updated["content"] = body.content
                    return types.SimpleNamespace(fetchone=lambda: updated)
                return types.SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

            def commit(self):
                pass

        @contextlib.contextmanager
        def fake_ctx():
            yield FakePatchConn()

        def spy_refresh(conn, user_id, page_id):
            nonlocal refreshes
            refreshes += 1

        class U:
            user_id = 1

        with mock.patch.object(wiki, "get_db_context", fake_ctx), \
             mock.patch.object(wiki, "_refresh_links_from_blocks", side_effect=spy_refresh):
            wiki.patch_block(10, body, U())
        return refreshes

    check("position-only patch skips link refresh",
          run_patch("Has [[Link]]", wiki.BlockPatch(position=2)) == 0)
    check("plain-text edit without [[ skips link refresh",
          run_patch("Plain text", wiki.BlockPatch(content="Still plain text")) == 0)
    check("adding [[Link]] triggers link refresh",
          run_patch("Plain text", wiki.BlockPatch(content="Now with [[Link]]")) == 1)
    check("removing [[Link]] triggers link refresh",
          run_patch("Had [[Link]]", wiki.BlockPatch(content="Removed link")) == 1)


# ─── 8. wiki_ai_notes.load_rows_for_pages batching ───────────────────


def test_ai_notes_batch_load():
    queries = 0

    class FakeNotesConn:
        def execute(self, sql, params=()):
            nonlocal queries
            queries += 1
            rows = [
                {"id": 1, "page_id": 10, "author_kind": "agent", "author_slug": "daniel",
                 "body": "Note 1", "created_at": None, "updated_at": None},
                {"id": 2, "page_id": 20, "author_kind": "agent", "author_slug": "daniel",
                 "body": "Note 2", "created_at": None, "updated_at": None},
            ]
            return types.SimpleNamespace(fetchall=lambda: rows)

    grouped = wiki_ai_notes.load_rows_for_pages(FakeNotesConn(), 1, [10, 20, 30])
    check("load_rows_for_pages executes 1 SQL query", queries == 1)
    check("groups rows by page_id", len(grouped.get(10, [])) == 1 and len(grouped.get(20, [])) == 1 and 30 not in grouped)
    check("empty page_ids executes 0 queries", wiki_ai_notes.load_rows_for_pages(FakeNotesConn(), 1, []) == {} and queries == 1)


# ─── 9. wiki_collections.graph degree & ghost calculation ────────────


def test_graph_degrees_and_ghosts():
    class FakeGraphConn:
        def execute(self, sql, params=()):
            if "FROM wiki_pages p" in sql:
                return types.SimpleNamespace(fetchall=lambda: [
                    {"id": 1, "title": "Alpha", "is_daily": False},
                    {"id": 2, "title": "Beta", "is_daily": False},
                ])
            if "FROM wiki_links l" in sql:
                return types.SimpleNamespace(fetchall=lambda: [
                    {"source_page_id": 1, "source_title": "Alpha", "target_title": "Beta"},
                    {"source_page_id": 1, "source_title": "Alpha", "target_title": "GhostPage"},
                    {"source_page_id": 2, "source_title": "Beta", "target_title": "GhostPage"},
                ])
            return types.SimpleNamespace(fetchall=lambda: [])

    @contextlib.contextmanager
    def fake_ctx():
        yield FakeGraphConn()

    class U:
        user_id = 1

    with mock.patch.object(wiki_collections, "get_db_context", fake_ctx):
        g = wiki_collections.graph(user=U())

    nodes = {n["id"]: n for n in g["nodes"]}
    check("Alpha has degree=2, ghost=False",
          nodes["Alpha"]["degree"] == 2 and nodes["Alpha"]["ghost"] is False, str(nodes.get("Alpha")))
    check("Beta has degree=2 (1 in + 1 out), ghost=False",
          nodes["Beta"]["degree"] == 2 and nodes["Beta"]["ghost"] is False, str(nodes.get("Beta")))
    check("GhostPage node created with ghost=True",
          "GhostPage" in nodes and nodes["GhostPage"]["ghost"] is True, str(nodes.get("GhostPage")))
    check("edges match link rows", len(g["edges"]) == 3)


def test_backlinks_null_updated_at():
    aware = datetime.datetime(2026, 12, 7, 10, 0, 0, tzinfo=datetime.timezone.utc)

    class FakeBacklinksConn:
        def execute(self, sql, params=()):
            if "FROM wiki_links" in sql:
                return types.SimpleNamespace(fetchall=lambda: [
                    {"source_page_id": 1, "author": "human"},
                    {"source_page_id": 2, "author": "human"},
                    {"source_page_id": 3, "author": "ai"},
                ])
            if "FROM wiki_pages" in sql:
                return types.SimpleNamespace(fetchall=lambda: [
                    {"id": 1, "title": "OutlineNull", "mode": "outline", "is_daily": False, "updated_at": None, "content": ""},
                    {"id": 2, "title": "MarkdownNull", "mode": "markdown", "is_daily": False, "updated_at": None, "content": "See [[Target]]"},
                    {"id": 3, "title": "AiAware", "mode": "markdown", "is_daily": False, "updated_at": aware, "content": ""},
                ])
            if "FROM wiki_blocks" in sql and "page_id = ANY" in sql:
                return types.SimpleNamespace(fetchall=lambda: [
                    {"id": 11, "page_id": 1, "parent_block_id": None, "position": 0, "content": "Links [[Target]]"},
                ])
            if "FROM wiki_ai_notes" in sql:
                return types.SimpleNamespace(fetchall=lambda: [
                    {"id": 31, "page_id": 3, "content": "AI [[Target]]", "created_at": aware, "updated_at": None},
                ])
            return types.SimpleNamespace(fetchall=lambda: [])

    @contextlib.contextmanager
    def fake_ctx():
        yield FakeBacklinksConn()

    class U:
        user_id = 1

    with mock.patch.object(wiki, "get_db_context", fake_ctx):
        res = wiki.get_backlinks("Target", user=U())
    titles = {e["page"]["title"] for e in res}
    check("get_backlinks handles None and aware updated_at across blocks/markdown/ai",
          titles == {"OutlineNull", "MarkdownNull", "AiAware"}, str(titles))


def _run() -> int:
    for fn in (
        test_m261_migration,
        test_wiki_cache,
        test_wiki_concepts_indexed_parity,
        test_resolve_batch_and_apoe_gating,
        test_today_include_full,
        test_etag_304,
        test_patch_block_link_refresh_gating,
        test_ai_notes_batch_load,
        test_graph_degrees_and_ghosts,
        test_backlinks_null_updated_at,
    ):
        print(fn.__name__)
        fn()
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
