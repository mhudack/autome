"""Collections: schema and value checks, mention counting, row order.

`python backend/services/test_wiki_collections.py`.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import wiki_collections as wcol  # noqa: E402

FIELDS = wcol.validate_fields(wcol.IDEA_FIELDS)


def _raises(fn, *a):
    try:
        fn(*a)
    except ValueError:
        return
    raise AssertionError(f"{fn.__name__}{a!r} accepted")


def test_the_idea_schema_is_valid():
    assert [f["key"] for f in FIELDS] == ["one_liner", "status", "who", "why_us", "kill_criteria"]
    assert [f["key"] for f in FIELDS if f["column"]] == ["one_liner", "status", "who"]


def test_bad_schemas_are_refused():
    _raises(wcol.validate_fields, [{"key": "a", "type": "nope"}])
    _raises(wcol.validate_fields, [{"key": "a", "type": "text"}, {"key": "a", "type": "text"}])
    _raises(wcol.validate_fields, [{"key": "Bad Key", "type": "text"}])
    _raises(wcol.validate_fields, [{"key": "s", "type": "select", "options": "a,b"}])
    # Allowed: a table with only its title column, and a select with no
    # options yet (they're added from the cell).
    assert wcol.validate_fields([]) == []
    assert wcol.validate_fields([{"key": "s", "label": "S", "type": "select"}])[0]["options"] == []


def test_values_are_cleaned_not_refused_for_unknown_or_empty():
    v = wcol.validate_values(FIELDS, {
        "status": "exploring", "one_liner": "  Paid FullDNA  ", "who": ["Simon", " simon ", "James", ""],
        "why_us": "", "gone_field": "x",
    })
    assert v == {"status": "exploring", "one_liner": "Paid FullDNA", "who": ["Simon", "James"]}


def test_wrong_values_are_refused():
    _raises(wcol.validate_values, FIELDS, {"status": "maybe"})
    _raises(wcol.validate_values, FIELDS, ["status"])
    typed = wcol.validate_fields([{"key": "n", "label": "N", "type": "number"},
                                  {"key": "d", "label": "D", "type": "date"}])
    _raises(wcol.validate_values, typed, {"n": "lots"})
    _raises(wcol.validate_values, typed, {"d": "next week"})


def test_values_take_the_obvious_shape_for_their_type():
    f = wcol.validate_fields([
        {"key": "n", "label": "N", "type": "number"}, {"key": "d", "label": "D", "type": "date"},
        {"key": "c", "label": "C", "type": "checkbox"}, {"key": "u", "label": "U", "type": "url"},
        {"key": "w", "label": "W", "type": "concepts"}, {"key": "s", "label": "S", "type": "select", "options": ["Spark"]},
    ])
    v = wcol.validate_values(f, {"n": "1,500", "d": "2026-10-08", "c": True, "u": "morse.com", "w": "Simon, James", "s": "spark"})
    assert v == {"n": 1500, "d": "2026-10-08", "c": True, "u": "https://morse.com", "w": ["Simon", "James"], "s": "Spark"}, v
    assert wcol.validate_values(f, {"c": False}) == {}, "an unticked box is the absence of a value"


def test_reads_drop_what_no_longer_fits_instead_of_failing():
    stale = {"status": "deleted-option", "one_liner": "ok", "gone": 1}
    assert wcol.clean_values(FIELDS, stale) == {"one_liner": "ok"}
    assert wcol.clean_values(FIELDS, None) == {}


def test_new_columns_get_stable_keys_that_never_reuse_a_taken_one():
    f = wcol.validate_fields([{"key": "status", "label": "Status", "type": "text"},
                              {"label": "Status", "type": "text"}, {"label": "Market size ($)", "type": "number"}],
                             taken={"status", "status_2"})
    assert [x["key"] for x in f] == ["status", "status_3", "market_size"], f
    _raises(wcol.validate_fields, [{"label": "", "type": "text"}])


def test_deleting_a_column_drops_its_values():
    new = [f for f in FIELDS if f["key"] != "who"]
    t = wcol.plan_schema_change(FIELDS, new)
    assert t({"who": ["Simon"], "status": "spark"}) == {"status": "spark"}


def test_retyping_converts_what_fits_and_drops_the_rest():
    old = wcol.validate_fields([{"key": "size", "label": "Size", "type": "text"}])
    new = wcol.validate_fields([{"key": "size", "label": "Size", "type": "number"}])
    t = wcol.plan_schema_change(old, new)
    assert t({"size": "40"}) == {"size": 40}
    assert t({"size": "big"}) == {}
    back = wcol.plan_schema_change(new, old)
    assert back({"size": 40}) == {"size": "40"}


def test_renaming_an_option_renames_it_everywhere():
    new = [dict(f, options=["idea", "exploring", "testing", "parked", "killed"]) if f["key"] == "status" else f
           for f in FIELDS]
    t = wcol.plan_schema_change(FIELDS, new, {"status": {"spark": "idea"}})
    assert t({"status": "spark"}) == {"status": "idea"}
    assert t({"status": "testing"}) == {"status": "testing"}


def test_retyping_to_a_select_keeps_existing_values_as_options():
    old = wcol.validate_fields([{"key": "stage", "label": "Stage", "type": "text"}])
    new = wcol.validate_fields([{"key": "stage", "label": "Stage", "type": "select", "options": []}])
    new = wcol.grow_select_options(old, new, [{"stage": "Seed"}, {"stage": "seed"}, {"stage": "Series A"}, {}])
    assert new[0]["options"] == ["Seed", "Series A"]
    t = wcol.plan_schema_change(old, new)
    assert t({"stage": "seed"}) == {"stage": "Seed"}


def test_view_settings():
    v = wcol.validate_view({"item": "idea", "sort": {"key": "status", "dir": "desc"}}, None)
    assert v["title_label"] == "Idea" and v["sort"] == {"key": "status", "dir": "desc"} and v["order"] == []
    kept = wcol.validate_view({}, v)
    assert kept["sort"] == v["sort"], "an edit that doesn't mention the sort keeps it"
    assert wcol.validate_view({"sort": None}, v)["sort"] is None
    _raises(wcol.validate_view, {"sort": {"key": "status", "dir": "up"}}, None)


def test_mentions_count_daily_notes_once_each_through_aliases():
    rows = [
        {"source_title": "2026-06-12", "target": "fulldna subscriptions"},
        {"source_title": "2026-06-12", "target": "fdna"},          # same day, via an alias
        {"source_title": "2026-10-08", "target": "fdna"},
        {"source_title": "business ideas", "target": "fulldna subscriptions"},  # not a daily note
        {"source_title": "2026-09-01", "target": "something else"},
    ]
    s = wcol.mention_stats(rows, {"fulldna subscriptions": {"fulldna subscriptions", "fdna"}, "solo": {"solo"}})
    assert s["fulldna subscriptions"] == {"mentions": 2, "last_mentioned": "2026-10-08"}
    assert s["solo"] == {"mentions": 0, "last_mentioned": None}


def test_rows_sort_by_stage_then_recency_and_unmentioned_sink():
    items = [
        {"title": "Killed one", "properties": {"status": "killed"}, "last_mentioned": "2026-10-08"},
        {"title": "Old spark", "properties": {"status": "spark"}, "last_mentioned": "2026-06-12"},
        {"title": "Never mentioned", "properties": {"status": "spark"}, "last_mentioned": None},
        {"title": "New spark", "properties": {"status": "spark"}, "last_mentioned": "2026-10-01"},
        {"title": "No status", "properties": {}, "last_mentioned": "2026-10-08"},
        {"title": "Testing", "properties": {"status": "testing"}, "last_mentioned": None},
    ]
    order = [i["title"] for i in wcol.sort_items(items, FIELDS)]
    assert order == ["New spark", "Old spark", "Never mentioned", "Testing", "Killed one", "No status"], order


def test_is_collection():
    assert wcol.is_collection({"view": "collection", "fields": FIELDS})
    assert not wcol.is_collection({"status": "spark"})
    assert not wcol.is_collection(None)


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
