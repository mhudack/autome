"""The wiki concept map: what the wiki's concepts are, how often they come up,
which ones are written down together, and how they're grouped by meaning.

Two kinds of relationship, kept apart because they're different claims:

- **Observed**, from the text. Two concepts linked in the same bullet; one
  linked in a bullet and the other in a bullet nested under it; or one linked
  from the other's own page. Counted, never inferred.
- **Grouped**, from `wiki_concept_map`. church → religion → Faith & practice.
  This is a judgment the user (or Claude, on the user's behalf) made, and it
  is edited, not computed.

Pure functions over rows the router has already read, so the shapes can be
tested without a database.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter, defaultdict
from typing import Callable, Iterable, Optional

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
MAX_DEPTH = 8


def key(s: str) -> str:
    return " ".join(s.strip().lower().split())


def make_resolver(aliases: dict[str, str], rows: dict[str, dict]) -> Callable[[str], str]:
    """Concept key for a link target: a wiki alias first (it names a page),
    then any `same_as` chain. A chain that loops resolves every member to
    the same one (the first alphabetically), so a loop is one node, not two
    that each claim to be the other."""
    def resolve(target: str) -> str:
        k = key(target)
        k = aliases.get(k, k)
        chain = [k]
        while rows.get(k, {}).get("same_as"):
            nxt = key(rows[k]["same_as"])
            nxt = aliases.get(nxt, nxt)
            if nxt in chain:
                return min(chain[chain.index(nxt):])
            chain.append(nxt)
            k = nxt
        return k
    return resolve


def would_cycle(concept: str, parent: Optional[str], rows: dict[str, dict]) -> bool:
    """Would grouping `concept` under `parent` make it its own ancestor?"""
    k = key(parent) if parent else None
    for _ in range(MAX_DEPTH * 4):
        if k is None:
            return False
        if k == concept:
            return True
        p = rows.get(k, {}).get("parent")
        k = key(p) if p else None
    return True


def build(blocks: Iterable[dict], pages: Iterable[dict], aliases: dict[str, str],
          rows: dict[str, dict], extract: Callable[[str], list[str]],
          *, total_bullets: Optional[int] = None) -> dict:
    """blocks: id, page_id, parent_block_id, content.
    pages: id, title, is_daily.
    aliases: lower alias -> lower page title.
    rows: concept key -> wiki_concept_map row.
    extract: content -> link targets (the router's own wikilink parser, so
    `metric:` folding matches backlinks exactly).
    total_bullets: optional exact outline+markdown-link bullet count when the
    caller pre-filtered non-link blocks in SQL."""
    resolve = make_resolver(aliases, rows)
    pages = list(pages)
    page_by_id = {p["id"]: p for p in pages}
    titles = {key(p["title"]): p["title"] for p in pages}
    daily = {key(p["title"]) for p in pages if p["is_daily"]}

    def keep(k: str) -> bool:
        return bool(k) and k not in daily and not _DATE_RE.fullmatch(k) \
            and not rows.get(k, {}).get("hidden")

    blocks = list(blocks)
    spelling: dict[str, Counter] = defaultdict(Counter)
    links: dict[int, set[str]] = {}
    for b in blocks:
        content = b["content"] or ""
        if "[[" not in content:
            links[b["id"]] = set()
            continue
        found = set()
        for t in extract(content):
            k = resolve(t)
            if keep(k):
                found.add(k)
                spelling[k][t.strip()] += 1
        links[b["id"]] = found

    mentions: Counter = Counter()
    for found in links.values():
        mentions.update(found)

    same: Counter = Counter()
    nested: Counter = Counter()
    page: Counter = Counter()
    for b in blocks:
        found = links[b["id"]]
        for a, c in itertools.combinations(sorted(found), 2):
            same[(a, c)] += 1
        parent_links = links.get(b["parent_block_id"]) if b["parent_block_id"] else None
        for a in parent_links or ():
            for c in found:
                if a != c:
                    nested[tuple(sorted((a, c)))] += 1
        src = page_by_id.get(b["page_id"])
        if src and not src["is_daily"]:
            s = resolve(src["title"])
            if keep(s):
                for c in found:
                    if c != s:
                        page[tuple(sorted((s, c)))] += 1

    # Every concept: linked, has a page, or is placed in the map. Groups
    # with nothing under them and no page are dropped, so deleting the last
    # member of a group doesn't leave a ghost.
    concepts = set(mentions)
    # A page merged into another (an alias, or same_as) folds into it, not
    # beside it: an empty NHP page is Notting Hill Prep, not a second node.
    concepts |= {k for k in titles if keep(k) and resolve(k) == k}
    for k, r in rows.items():
        if r.get("parent") and keep(k) and not r.get("same_as"):
            concepts.add(k)
    parent_of: dict[str, Optional[str]] = {}
    for k in list(concepts):
        p = rows.get(k, {}).get("parent")
        parent_of[k] = resolve(p) if p else None
    # Walk up so every ancestor is a node, even a group nobody links to.
    frontier = [p for p in parent_of.values() if p]
    while frontier:
        p = frontier.pop()
        if p in parent_of or not keep(p):
            continue
        concepts.add(p)
        pp = rows.get(p, {}).get("parent")
        parent_of[p] = resolve(pp) if pp else None
        if parent_of[p]:
            frontier.append(parent_of[p])
    # The API refuses a cycle, but a `same_as` added later can still close
    # one (a → b, then b same_as a). Break it here rather than recurse.
    resolved = {c: {"parent": v} for c, v in parent_of.items()}
    for k, p in parent_of.items():
        if p and (p not in concepts or would_cycle(k, p, resolved)):
            parent_of[k] = None
            resolved[k] = {"parent": None}

    def label(k: str) -> str:
        if k in titles:
            return titles[k]
        if rows.get(k, {}).get("label"):
            return rows[k]["label"]
        if spelling[k]:
            return spelling[k].most_common(1)[0][0]
        return k[:1].upper() + k[1:]

    nodes = [{
        "id": k,
        "label": label(k),
        "mentions": mentions.get(k, 0),
        "has_page": k in titles,
        "parent": parent_of.get(k),
    } for k in sorted(concepts)]

    edges = []
    for pair in set(same) | set(nested) | set(page):
        a, c = pair
        if a in concepts and c in concepts:
            edges.append({"source": a, "target": c, "same": same[pair],
                          "nested": nested[pair], "page": page[pair]})
    edges.sort(key=lambda e: (e["source"], e["target"]))

    return {
        "nodes": nodes,
        "edges": edges,
        "stats": {"bullets": total_bullets if total_bullets is not None else len(blocks), "concepts": len(mentions)},
    }


def build_context_index(m: dict) -> dict:
    """Pre-index a built concept map so repeated `context_indexed()` lookups
    run in O(degree(concept)) instead of scanning every node and edge."""
    by_id: dict[str, dict] = {}
    children_by_parent: dict[str, list[dict]] = defaultdict(list)
    for n in m["nodes"]:
        by_id[n["id"]] = n
        if n["parent"]:
            children_by_parent[n["parent"]].append(n)
    for kids in children_by_parent.values():
        kids.sort(key=lambda n: (-n["mentions"], n["label"].lower()))

    edges_by_concept: dict[str, list[dict]] = defaultdict(list)
    for e in m["edges"]:
        edges_by_concept[e["source"]].append(e)
        edges_by_concept[e["target"]].append(e)

    return {
        "by_id": by_id,
        "children_by_parent": children_by_parent,
        "edges_by_concept": edges_by_concept,
    }


def context_indexed(idx: dict, concept: str, limit: int = 12) -> dict:
    """O(degree(concept)) equivalent of `context(m, concept, limit)` using a
    pre-built `build_context_index(m)` structure."""
    by_id = idx["by_id"]
    node = by_id.get(concept)
    if node is None:
        return {"concept": None, "path": [], "members": [], "member_count": 0,
                "children": [], "child_count": 0, "related": []}

    def brief(n: dict) -> dict:
        return {"id": n["id"], "label": n["label"], "has_page": n["has_page"]}

    path = []
    seen = {concept}
    p = node["parent"]
    while p and p in by_id and p not in seen:
        seen.add(p)
        path.append(brief(by_id[p]))
        p = by_id[p]["parent"]
    path.reverse()

    children_by_parent = idx["children_by_parent"]
    members = (
        [n for n in children_by_parent.get(node["parent"], ()) if n["id"] != concept]
        if node["parent"] else []
    )
    children = children_by_parent.get(concept, ())

    related = []
    for e in idx["edges_by_concept"].get(concept, ()):
        other = by_id.get(e["target"] if e["source"] == concept else e["source"])
        if other:
            related.append({**brief(other), "count": e["same"] + e["nested"] + e["page"],
                            "_w": e["same"] + e["page"] + 0.5 * e["nested"]})
    related.sort(key=lambda r: (-r["_w"], -r["count"], r["label"].lower()))
    for r in related:
        del r["_w"]

    return {
        "concept": concept,
        "path": path,
        "members": [brief(n) for n in members[:limit]],
        "member_count": len(members),
        "children": [brief(n) for n in children[:limit]],
        "child_count": len(children),
        "related": related[:limit],
    }


def context(m: dict, concept: str, limit: int = 12) -> dict:
    """One concept's place in a built map, for the foot of its page.

    - path: the groups it sits in, outermost first (Faith & practice → religion).
    - members: the rest of its own group, most-linked first.
    - children: what's grouped under it, when it is itself a group.
    - related: concepts linked alongside it in the notes, by how many bullets.

    Grouped and linked stay separate lists, as on the map: one is a judgment,
    the other a count. A concept can appear in both, and that is information.
    """
    by_id = {n["id"]: n for n in m["nodes"]}
    node = by_id.get(concept)
    if node is None:
        return {"concept": None, "path": [], "members": [], "member_count": 0,
                "children": [], "child_count": 0, "related": []}

    def brief(n: dict) -> dict:
        return {"id": n["id"], "label": n["label"], "has_page": n["has_page"]}

    path = []
    seen = {concept}
    p = node["parent"]
    while p and p in by_id and p not in seen:
        seen.add(p)
        path.append(brief(by_id[p]))
        p = by_id[p]["parent"]
    path.reverse()

    def under(parent: str, skip: str = "") -> list[dict]:
        kids = [n for n in m["nodes"] if n["parent"] == parent and n["id"] != skip]
        return sorted(kids, key=lambda n: (-n["mentions"], n["label"].lower()))

    members = under(node["parent"], skip=concept) if node["parent"] else []
    children = under(concept)

    related = []
    for e in m["edges"]:
        if concept not in (e["source"], e["target"]):
            continue
        other = by_id.get(e["target"] if e["source"] == concept else e["source"])
        if other:
            # Ranked as the map ranks it (pages/WikiGraph.tsx `weight`): a
            # nested link is half a same-bullet one. Shown as plain bullets.
            related.append({**brief(other), "count": e["same"] + e["nested"] + e["page"],
                            "_w": e["same"] + e["page"] + 0.5 * e["nested"]})
    related.sort(key=lambda r: (-r["_w"], -r["count"], r["label"].lower()))
    for r in related:
        del r["_w"]

    return {
        "concept": concept,
        "path": path,
        "members": [brief(n) for n in members[:limit]],
        "member_count": len(members),
        "children": [brief(n) for n in children[:limit]],
        "child_count": len(children),
        "related": related[:limit],
    }
