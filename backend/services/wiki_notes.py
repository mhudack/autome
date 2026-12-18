"""AI notes on wiki pages: the second section of a page, written by Claude.

Pure functions shared by the web API (backend/routers/wiki.py) and the MCP
tools (mcp_server/dna_server.py), so a note appended over MCP and one edited
in the app are the same shape. See migration m144 for the model.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Optional

AUTHORS = {"ai"}
MAX_NOTES = 100_000   # characters in one page's AI section
# One appended note. Deliberately short: a memory is a fact, a sentence or
# two. The first notes Claude kept were session logs — "the user asked to…",
# a recap of a list already on the page — and a cap is a better teacher
# than a paragraph of advice.
MAX_ENTRY = 300

# A date the caller wrote at the front of a note; the tool stamps its own.
_LEADING_DATE = re.compile(
    r"^\s*(?:\*\*)?(?:"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}"
    r"|\d{4}-\d{2}-\d{2}"
    r")(?:\*\*)?\s*[:—–-]\s*",
    re.IGNORECASE,
)

# How each section is introduced to a reader of the MCP response, so a model
# never mistakes its own earlier notes for something the human wrote.
SECTION_LABELS = {
    "human": "Human notes — written by the user. Their own words; treat as their account.",
    "ai": "AI notes — written by Claude (an AI) as memory and working notes. "
          "Not the user's words; may be out of date or wrong, and he can correct them.",
}


def format_day(d: date) -> str:
    """Oct 8, 2026 — US style, per the house rule."""
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def make_entry(note: str, today: date) -> str:
    """One dated entry, validated: `**Oct 8, 2026** — the fact`."""
    note = _LEADING_DATE.sub("", (note or "").strip(), count=1).strip()
    if not note:
        raise ValueError("note is empty")
    if len(note) > MAX_ENTRY:
        raise ValueError(
            f"note is {len(note)} characters; the limit is {MAX_ENTRY}. A note is one durable fact in a "
            "sentence or two — not a summary of the conversation, and not anything already on the page. "
            "Split it into separate facts, or cut what can be found elsewhere.")
    return f"**{format_day(today)}** — {note}"


def append_entry(existing: str, note: str, today: date) -> str:
    """The section with one dated entry added at the end. Entries are
    separate paragraphs headed by their date, so the section reads as a log
    and each entry says when it was true."""
    entry = make_entry(note, today)
    body = (existing or "").rstrip()
    out = f"{body}\n\n{entry}" if body else entry
    if len(out) > MAX_NOTES:
        raise ValueError(f"AI notes on one page are capped at {MAX_NOTES} characters; "
                         "rewrite the section with set_wiki_ai_notes to consolidate")
    return out


def check_section(content: Optional[str]) -> str:
    """A whole section as written by set_wiki_ai_notes or the app's editor."""
    content = (content or "").strip()
    if len(content) > MAX_NOTES:
        raise ValueError(f"AI notes on one page are capped at {MAX_NOTES} characters")
    return content


def check_title(title: str) -> str:
    t = (title or "").strip()
    if not t:
        raise ValueError("title required")
    if len(t) > 500:
        raise ValueError("title is longer than 500 characters")
    if t.startswith("__"):
        raise ValueError("titles starting with __ are internal pages")
    return t


# ── One row per note (m211) ──────────────────────────────────────────────
# A page's AI notes are rows, one per note, each with its own timestamps. The
# text a reader sees is still the notes joined by a blank line, as the single
# section used to be, so these are the pure halves of that round trip.

NOTE_SEPARATOR = "\n\n"

_BOLD_DATE = re.compile(
    r"^\s*\*\*(?:((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*)\.?\s+(\d{1,2}),?\s+(\d{4})"
    r"|(\d{4})-(\d{2})-(\d{2}))\*\*",
    re.IGNORECASE,
)
_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def split_notes_exact(content: Optional[str]) -> list[str]:
    """A section's text cut into its notes, losing nothing: the pieces
    concatenate back to `content` exactly, each piece carrying the blank
    lines that followed it (the first also any leading whitespace).

    The rule: paragraphs are separated by blank lines. If any paragraph
    opens with a bold date (`**Oct 15, 2026** — …`), each dated paragraph
    starts a note that runs to the next dated one, so a note of several
    paragraphs stays whole, and paragraphs before the first dated one are
    a note of their own. If none is dated, every paragraph is a note.
    Blank or empty text has no notes."""
    content = content or ""
    paras: list[tuple[int, str]] = []
    start = 0
    for m in list(re.finditer(r"\n\s*\n", content)) + [None]:
        end = m.start() if m else len(content)
        if content[start:end].strip():
            paras.append((start, content[start:end]))
        if m:
            start = m.end()
    if not paras:
        return []
    dated = any(_BOLD_DATE.match(t) for _, t in paras)
    starts = [0] + [s for i, (s, t) in enumerate(paras) if i and (not dated or _BOLD_DATE.match(t))]
    starts.append(len(content))
    return [content[a:b] for a, b in zip(starts, starts[1:])]


def split_notes(content: Optional[str]) -> list[str]:
    """split_notes_exact(), each note trimmed."""
    return [n.strip() for n in split_notes_exact(content)]


def join_notes(notes: list[str]) -> str:
    return NOTE_SEPARATOR.join(notes)


def join_rows(contents: list[str]) -> str:
    """The text of a page's stored notes. Notes that carry their own
    trailing blank lines (migrated verbatim from the old single section)
    are concatenated as they are; one without gets a blank line, so the
    migrated text reads back exactly as it was stored."""
    parts = [c for c in contents if (c or "").strip()]
    out = ""
    for i, c in enumerate(parts):
        out += c
        if i < len(parts) - 1 and not c[-1].isspace():
            out += NOTE_SEPARATOR
    return out


def note_date(text: str) -> Optional[date]:
    """The date a note states at its front (`**Oct 15, 2026** — …`), or None
    when it has none or it isn't a real date."""
    m = _BOLD_DATE.match(text or "")
    if not m:
        return None
    try:
        if m.group(1):
            return date(int(m.group(3)), _MONTHS[m.group(1)[:3].lower()], int(m.group(2)))
        return date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
    except ValueError:
        return None


def plan_rewrite(old: list[tuple], new_notes: list[str]) -> tuple[int, list[tuple]]:
    """How to turn a page's stored notes into `new_notes` while keeping what
    didn't change. `old` is [(id, content, created_at, updated_at)] in order.

    Returns (keep, inserts): the first `keep` stored rows stay as they are
    (same id, same times); every other stored row is deleted; `inserts` is
    [(content, created_at, updated_at)] to add in order, where a note whose
    text matches a deleted row's keeps that row's times and any other gets
    None (the caller stamps the rewrite time)."""
    keep = 0
    while keep < len(old) and keep < len(new_notes) and old[keep][1].strip() == new_notes[keep]:
        keep += 1
    pool: dict[str, list[tuple]] = {}
    for _id, content, created, updated in old[keep:]:
        pool.setdefault(content.strip(), []).append((created, updated))
    inserts = []
    for text in new_notes[keep:]:
        times = pool[text].pop(0) if pool.get(text) else (None, None)
        inserts.append((text, times[0], times[1]))
    return keep, inserts
