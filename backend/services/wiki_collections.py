"""Collections: a wiki page that lists the pages grouped under it as a table.

The page carries a schema in `properties`:

    {"view": "collection", "item": "idea", "title_label": "Idea",
     "fields": [...], "sort": {"key": "status", "dir": "asc"} | None,
     "order": ["member key", ...]}

and each member page carries values for those fields. Membership is the
concept map's grouping (`wiki_concept_map.parent`), so a member shows up on
the Graph page under its collection too, and regrouping it there moves it
here.

The schema is edited from the table, Notion-style: columns renamed, added,
deleted, retyped, reordered and hidden. A retype converts the values already
stored where they fit; an option renamed in a select renames it on every
page that has it. Field keys never change after creation, so a rename is
only a label.

Pure functions; the router does the reading and writing.
"""

from __future__ import annotations

import math
import re
from datetime import date
from typing import Any, Callable, Iterable, Optional

# `mentions` is computed (daily notes linking the item), never stored.
FIELD_TYPES = {"text", "longtext", "number", "date", "checkbox", "url", "select", "concepts", "mentions"}
COMPUTED = {"mentions"}
MAX_FIELDS = 30
MAX_OPTIONS = 40
MAX_TEXT = 4000
MAX_LIST = 30
_DAILY = re.compile(r"\d{4}-\d{2}-\d{2}")
_KEY = re.compile(r"[a-z][a-z0-9_]{0,40}")

# The schema the business-ideas page was set up with. Statuses run in the
# order an idea moves through them; parked and killed sort last.
IDEA_FIELDS = [
    {"key": "one_liner", "label": "One-liner", "type": "text", "column": True},
    {"key": "status", "label": "Status", "type": "select", "column": True,
     "options": ["spark", "exploring", "testing", "parked", "killed"]},
    {"key": "who", "label": "Who's in", "type": "concepts", "column": True},
    {"key": "why_us", "label": "Why us", "type": "longtext", "column": False},
    {"key": "kill_criteria", "label": "Kill criteria", "type": "longtext", "column": False},
]


def is_collection(props: Optional[dict]) -> bool:
    return bool(props) and props.get("view") == "collection" and isinstance(props.get("fields"), list)


def slug_key(label: str, taken: set[str]) -> str:
    """A stable key for a new column, from its first label. Never changes
    afterwards — renaming a column is a label change only."""
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:30] or "field"
    if not base[0].isalpha():
        base = "f_" + base
    k, n = base, 2
    while k in taken:
        k, n = f"{base}_{n}", n + 1
    return k


def validate_fields(fields: Any, taken: Optional[set[str]] = None) -> list[dict]:
    """A collection's schema, checked: known types, unique keys, options for
    a select. A field sent without a key is new and gets one. Raises
    ValueError with the reason."""
    if not isinstance(fields, list) or len(fields) > MAX_FIELDS:
        raise ValueError(f"fields must be a list of at most {MAX_FIELDS}")
    out, seen = [], set()
    pending_keys = []
    for f in fields:
        if not isinstance(f, dict):
            raise ValueError("each field is an object")
        label = str(f.get("label") or "").strip()[:60]
        k = f.get("key")
        if k in (None, ""):
            if not label:
                raise ValueError("a new column needs a name")
            k = None
        elif not isinstance(k, str) or not _KEY.fullmatch(k) or k in seen:
            raise ValueError(f"bad or repeated field key: {k!r}")
        if f.get("type") not in FIELD_TYPES:
            raise ValueError(f"{label or k}: type must be one of {sorted(FIELD_TYPES)}")
        clean = {"key": k, "label": label or k, "type": f["type"], "column": bool(f.get("column", True))}
        if f["type"] == "select":
            opts = f.get("options") or []
            if not isinstance(opts, list) or not all(isinstance(o, str) for o in opts):
                raise ValueError(f"{clean['label']}: options must be a list of names")
            names, low = [], set()
            for o in opts[:MAX_OPTIONS]:
                o = o.strip()[:40]
                if o and o.lower() not in low:
                    low.add(o.lower())
                    names.append(o)
            clean["options"] = names
        if k:
            seen.add(k)
        else:
            pending_keys.append(clean)
        out.append(clean)
    used = seen | (taken or set())
    for clean in pending_keys:
        clean["key"] = slug_key(clean["label"], used)
        used.add(clean["key"])
    return out


# ─── Values ───────────────────────────────────────────────────────

def _coerce(t: str, v: Any, options: Optional[list] = None) -> Any:
    """One value as type `t`, or None if it doesn't fit. Shared by writes
    (strictly: None there is an error) and retypes (leniently: None is a
    value that couldn't come across)."""
    if v is None or v == "" or v == []:
        return None
    if t in ("text", "longtext"):
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v)
        elif isinstance(v, bool):
            v = "Yes" if v else ""
        elif isinstance(v, float) and v.is_integer():
            v = str(int(v))
        return str(v).strip()[:MAX_TEXT] or None
    if t == "number":
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            return v if math.isfinite(v) else None
        try:
            n = float(str(v).replace(",", "").strip())
        except ValueError:
            return None
        if not math.isfinite(n):
            return None
        return int(n) if n.is_integer() else n
    if t == "date":
        s = str(v).strip()[:10]
        try:
            date.fromisoformat(s)
        except ValueError:
            return None
        return s
    if t == "checkbox":
        if isinstance(v, bool):
            return True if v else None
        return True if str(v).strip().lower() in ("yes", "true", "1", "x", "y", "✓") else None
    if t == "url":
        s = str(v).strip()
        if not s or " " in s:
            return None
        if not re.match(r"^[a-z][a-z0-9+.-]*://", s, re.I):
            s = "https://" + s
        return s[:2000]
    if t == "select":
        s = (", ".join(map(str, v)) if isinstance(v, list) else str(v)).strip()[:40]
        if not s:
            return None
        if options is not None:
            match = next((o for o in options if o.lower() == s.lower()), None)
            return match
        return s
    if t == "concepts":
        items = v if isinstance(v, list) else str(v).split(",")
        names, seen = [], set()
        for x in items[:MAX_LIST]:
            x = str(x).strip()[:200]
            if x and x.lower() not in seen:
                seen.add(x.lower())
                names.append(x)
        return names or None
    return None  # mentions: computed, never stored


def validate_values(fields: list[dict], values: Any) -> dict:
    """A member page's values from a write: each must fit its column. Keys
    not in the schema are dropped."""
    if not isinstance(values, dict):
        raise ValueError("properties must be an object")
    out = {}
    for f in fields:
        if f["type"] in COMPUTED:
            continue
        v = values.get(f["key"])
        if v is None or v == "" or v == [] or v is False:
            continue
        c = _coerce(f["type"], v, f.get("options"))
        if c is None:
            raise ValueError(f"{f['label']}: {v!r} isn't a valid {f['type']}"
                             + (f" (one of {f['options']})" if f["type"] == "select" else ""))
        out[f["key"]] = c
    return out


def clean_values(fields: list[dict], values: Optional[dict]) -> dict:
    """A member page's values on a read: anything that no longer fits (an
    option since deleted, a field since removed) is left out, never an
    error — one stale page mustn't take down the table."""
    out = {}
    for f in fields:
        if f["type"] in COMPUTED or not values:
            continue
        c = _coerce(f["type"], values.get(f["key"]), f.get("options"))
        if c is not None:
            out[f["key"]] = c
    return out


# ─── Schema changes ───────────────────────────────────────────────

def plan_schema_change(old: list[dict], new: list[dict],
                       option_renames: Optional[dict] = None) -> Callable[[dict], dict]:
    """What a schema edit does to the values already stored, as a function
    from a member's old values to its new ones.

    - A deleted column's values go.
    - A retyped column's values are converted where they fit (text "4" to a
      number, a select to text, "Simon, James" to names); the rest go.
    - A select option renamed via `option_renames[key][old] = new` is
      renamed on every page that has it. A deleted option clears.
    - A select gaining values from a retype gets them as options (the
      router passes the grown schema back to the caller).
    """
    renames = option_renames or {}
    old_by_key = {f["key"]: f for f in old}

    def transform(values: dict) -> dict:
        out = {}
        for f in new:
            k, t = f["key"], f["type"]
            if t in COMPUTED or k not in values:
                continue
            v = values[k]
            prev = old_by_key.get(k)
            if prev and prev["type"] == "select" and t == "select" and isinstance(v, str):
                v = renames.get(k, {}).get(v, v)
            c = _coerce(t, v, f.get("options"))
            if c is not None:
                out[k] = c
        return out
    return transform


def grow_select_options(old: list[dict], new: list[dict], all_values: Iterable[dict]) -> list[dict]:
    """A column retyped *to* a select takes its existing values as options,
    so converting a text column of statuses keeps them instead of clearing
    every row."""
    old_by_key = {f["key"]: f for f in old}
    for f in new:
        prev = old_by_key.get(f["key"])
        if f["type"] != "select" or not prev or prev["type"] == "select":
            continue
        have = {o.lower() for o in f["options"]}
        for vals in all_values:
            c = _coerce("select", vals.get(f["key"]))
            if c and c.lower() not in have and len(f["options"]) < MAX_OPTIONS:
                have.add(c.lower())
                f["options"].append(c)
    return new


def validate_view(payload: dict, old: Optional[dict]) -> dict:
    """The rest of a collection's settings: what a row is called, the title
    column's label, the sort, and the manual order."""
    out = {"view": "collection"}
    item = str(payload.get("item") or (old or {}).get("item") or "item").strip()[:40]
    out["item"] = item
    tl = str(payload.get("title_label") or (old or {}).get("title_label") or item.capitalize()).strip()[:60]
    out["title_label"] = tl
    sort = payload.get("sort", (old or {}).get("sort"))
    if sort is not None:
        if not isinstance(sort, dict) or not isinstance(sort.get("key"), str) or sort.get("dir") not in ("asc", "desc"):
            raise ValueError("sort is {key, dir: asc|desc} or null")
        out["sort"] = {"key": sort["key"][:60], "dir": sort["dir"]}
    else:
        out["sort"] = None
    order = payload.get("order", (old or {}).get("order") or [])
    if not isinstance(order, list) or not all(isinstance(x, str) for x in order):
        raise ValueError("order is a list of row keys")
    out["order"] = [x[:500] for x in order[:2000]]
    return out


# ─── Reading ──────────────────────────────────────────────────────

def mention_stats(link_rows: Iterable[dict], keys_by_member: dict[str, set[str]]) -> dict[str, dict]:
    """Per member: how many daily notes link to it, and the latest one.

    link_rows: source_title, target (lower-cased link target).
    keys_by_member: member key -> every lower-case name that reaches it
    (its title and its aliases), so `[[NHP]]` counts for Notting Hill Prep.
    Only daily notes count: an idea mentioned on its own page or the index
    isn't being returned to."""
    reach = {}
    for m, names in keys_by_member.items():
        for n in names:
            reach.setdefault(n, set()).add(m)
    days: dict[str, set[str]] = {m: set() for m in keys_by_member}
    for r in link_rows:
        if not _DAILY.fullmatch(r["source_title"]):
            continue
        for m in reach.get(r["target"], ()):
            days[m].add(r["source_title"])
    return {m: {"mentions": len(d), "last_mentioned": max(d) if d else None} for m, d in days.items()}


def sort_items(items: list[dict], fields: list[dict]) -> list[dict]:
    """The default order, before any sort the table sets: live ideas first
    in the order an idea moves (spark → testing), then parked, then killed;
    within a status, most recently mentioned first, then most recently
    edited."""
    status = next((f for f in fields if f["type"] == "select"), None)
    order = {o: i for i, o in enumerate(status["options"])} if status else {}

    def k(it):
        s = it["properties"].get(status["key"]) if status else None
        last = it.get("last_mentioned") or ""
        upd = it.get("updated_at") or ""
        # Never-mentioned sorts after mentioned, not first: an empty string
        # is the smallest key there is.
        return (order.get(s, len(order)), not last, _neg(last), not upd, _neg(upd), it["title"].lower())
    return sorted(items, key=k)


def _neg(s: str) -> tuple:
    # Descending on an ISO string inside an ascending sort.
    return tuple(-ord(c) for c in s)
