"""Cleaning text that came from outside before it is stored or shown (N-T1).

One regex for every importer and prompt builder: C0/C1 controls, zero-width
characters, line/paragraph separators, bidi embeddings, overrides and
isolates, word joiners and the BOM are removed; whitespace is collapsed; the
length is capped. Moved here from `services/dna_insights` (HUD-27) so food
names and genetic annotations go through the same filter, not two.
"""

from __future__ import annotations

import re
from typing import Any, Optional

CONTROL_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]"
)


def clean_text(text: Any, cap: int) -> tuple[Optional[str], bool]:
    """Strip control characters, collapse whitespace, cap the length.
    Returns (text, truncated); text is None for an empty input."""
    if text is None:
        return None, False
    s = CONTROL_RE.sub("", str(text))
    s = " ".join(s.split())
    if not s:
        return None, False
    if len(s) > cap:
        return s[:cap].rstrip() + "…", True
    return s, False


def clean_label(text: Any, cap: int = 200) -> Optional[str]:
    """A name-sized string (a food, a meal label): cleaned and cut at `cap`
    characters, nothing appended (N-T1)."""
    s, _ = clean_text(text, 10 ** 9)
    if s is not None and len(s) > cap:
        s = s[:cap].rstrip()
    return s
