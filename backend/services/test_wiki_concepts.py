"""The wiki concept map: observed links counted from the text, grouping read
from wiki_concept_map, and the two never mixed up.

`python backend/services/test_wiki_concepts.py`.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import wiki_concepts as wc  # noqa: E402

LINK = re.compile(r"\[\[([^\[\]\n]{1,500})\]\]")


def extract(content):
    return [m.strip() for m in LINK.findall(content)]


PAGES = [
    {"id": 1, "title": "2026-05-17", "is_daily": True},
    {"id": 2, "title": "religion", "is_daily": False},
    {"id": 3, "title": "Alice Example", "is_daily": False},
    {"id": 4, "title": "migraine", "is_daily": False},
]
BLOCKS = [
    {"id": 10, "page_id": 1, "parent_block_id": None,
     "content": "Went to [[church]] with [[Alice]] and took [[communion]]."},
    {"id": 11, "page_id": 1, "parent_block_id": 10, "content": "Thinking about [[God]] and [[church]]."},
    {"id": 12, "page_id": 1, "parent_block_id": None, "content": "[[Runination]] again. [[Monday]]."},
    {"id": 13, "page_id": 1, "parent_block_id": None, "content": "Back to [[2026-05-16]] and [[rumination]]."},
    {"id": 14, "page_id": 4, "parent_block_id": None, "content": "Took [[rimegepant]]."},
]
ALIASES = {"alice": "alice example"}


def _build(rows=None):
    return wc.build(BLOCKS, PAGES, ALIASES, rows or {}, extract)


def _node(m, k):
    return next((n for n in m["nodes"] if n["id"] == k), None)


def _edge(m, a, b):
    a, b = sorted((a, b))
    return next((e for e in m["edges"] if (e["source"], e["target"]) == (a, b)), None)


def test_church_and_religion_are_unrelated_until_grouped():
    """The case the map exists for: nothing in the text ties them together."""
    m = _build()
    assert _edge(m, "church", "religion") is None
    assert _node(m, "church")["parent"] is None
    m = _build({"church": {"parent": "religion"}})
    assert _node(m, "church")["parent"] == "religion"
    assert _edge(m, "church", "religion") is None, "a grouping is not an observed link"


def test_same_bullet_and_nested_are_counted_separately():
    m = _build()
    # Both: together in bullet 10, and church again in the bullet under it.
    e = _edge(m, "church", "communion")
    assert (e["same"], e["nested"]) == (1, 1)
    e = _edge(m, "communion", "god")
    assert (e["same"], e["nested"]) == (0, 1)
    # church is in both the parent and the child; that's not a pair with itself.
    assert _edge(m, "church", "church") is None


def test_page_links_count_from_the_concept_page():
    m = _build()
    assert _edge(m, "migraine", "rimegepant")["page"] == 1


def test_alias_folds_into_the_page():
    m = _build()
    assert _node(m, "alice") is None
    n = _node(m, "alice example")
    assert n["mentions"] == 1 and n["label"] == "Alice Example" and n["has_page"]


def test_same_as_folds_spellings():
    m = _build({"runination": {"same_as": "rumination"}})
    assert _node(m, "runination") is None
    assert _node(m, "rumination")["mentions"] == 2


def test_same_as_loop_does_not_hang():
    m = _build({"runination": {"same_as": "rumination"}, "rumination": {"same_as": "runination"}})
    assert sum(1 for n in m["nodes"] if n["id"] in ("rumination", "runination")) == 1


def test_a_merged_page_folds_into_its_target():
    pages = PAGES + [{"id": 5, "title": "NHP", "is_daily": False},
                     {"id": 6, "title": "Notting Hill Prep", "is_daily": False}]
    m = wc.build(BLOCKS, pages, {**ALIASES, "nhp": "notting hill prep"}, {}, extract)
    assert _node(m, "nhp") is None and _node(m, "notting hill prep")
    m = wc.build(BLOCKS, pages, ALIASES, {"nhp": {"same_as": "notting hill prep"}}, extract)
    assert _node(m, "nhp") is None


def test_hidden_and_dates_are_not_concepts():
    m = _build({"monday": {"hidden": True}})
    assert _node(m, "monday") is None
    assert _node(m, "2026-05-16") is None, "a link to a daily note is not a concept"
    assert _node(m, "2026-05-17") is None


def test_groups_without_pages_become_nodes_with_their_label():
    rows = {
        "church": {"parent": "religion"},
        "religion": {"parent": "faith & practice"},
        "faith & practice": {"label": "Faith & practice"},
    }
    m = _build(rows)
    n = _node(m, "faith & practice")
    assert n and n["label"] == "Faith & practice" and not n["has_page"] and n["mentions"] == 0
    assert _node(m, "religion")["parent"] == "faith & practice"


def test_a_cycle_is_broken_not_followed():
    rows = {"church": {"parent": "religion"}, "religion": {"parent": "church"}}
    m = _build(rows)
    parents = {_node(m, "church")["parent"], _node(m, "religion")["parent"]}
    assert None in parents


def test_would_cycle():
    rows = {"church": {"parent": "religion"}, "religion": {"parent": "faith"}}
    assert wc.would_cycle("faith", "church", rows)
    assert not wc.would_cycle("church", "faith", rows)
    assert not wc.would_cycle("church", None, rows)


def test_mentions_count_bullets_not_occurrences():
    m = _build()
    assert _node(m, "church")["mentions"] == 2
    assert m["stats"] == {"bullets": 5, "concepts": len([n for n in m["nodes"] if n["mentions"]])}


GROUPED = {
    "church": {"parent": "religion"},
    "communion": {"parent": "religion"},
    "god": {"parent": "religion"},
    "religion": {"parent": "faith & practice"},
    "faith & practice": {"label": "Faith & practice"},
}


def test_context_path_runs_outermost_first():
    c = wc.context(_build(GROUPED), "church")
    assert [p["label"] for p in c["path"]] == ["Faith & practice", "religion"]
    assert c["path"][1]["has_page"] and not c["path"][0]["has_page"]


def test_context_members_are_the_rest_of_the_group_most_linked_first():
    c = wc.context(_build(GROUPED), "communion")
    assert [n["id"] for n in c["members"]] == ["church", "god"]
    assert c["member_count"] == 2


def test_context_children_when_the_page_is_a_group():
    c = wc.context(_build(GROUPED), "religion")
    assert [n["id"] for n in c["children"]] == ["church", "communion", "god"]
    assert c["members"] == [] and c["child_count"] == 3


def test_context_related_counts_bullets_from_the_text_not_the_grouping():
    c = wc.context(_build(GROUPED), "church")
    counts = {r["id"]: r["count"] for r in c["related"]}
    # Same bullet and nested under it: two bullets each.
    assert counts == {"alice example": 2, "communion": 2, "god": 2}, counts
    # Grouped with church but never written beside it: not related.
    m = _build({"church": {"parent": "religion"}, "rumination": {"parent": "religion"}})
    assert "rumination" not in {r["id"] for r in wc.context(m, "church")["related"]}


def test_context_of_an_ungrouped_page_and_an_unknown_one():
    c = wc.context(_build(GROUPED), "migraine")
    assert c["concept"] == "migraine" and c["path"] == [] and c["members"] == []
    assert [r["id"] for r in c["related"]] == ["rimegepant"]
    assert wc.context(_build(), "nothing here")["concept"] is None


def test_context_limit_caps_lists_but_not_counts():
    c = wc.context(_build(GROUPED), "religion", limit=1)
    assert len(c["children"]) == 1 and c["child_count"] == 3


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
            print(f"  FAIL {t.__name__}: {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
