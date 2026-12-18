"""Lab report dedup (HUD-78 Phase 0a).

A lab report already imported is answered "already imported", not stored a
second time. Two matches, both scoped to the person:

* the same file: blood_test_reports.file_sha256 (m171), checked before any
  parser or AI read sees the bytes;
* the same lab, collection date and markers from a different file: a
  re-download of the same report (the user's decision 4, refined so a different
  panel isn't lost; docs/plans/upload-redesign.md §4), checked after the
  parse. Lab + date + every marker already on the earlier report with equal
  values: a lipid panel and a blood count drawn the same morning are two
  reports, and so are a preliminary report and its final one (the final
  adds results), and an amended one (a value, a "<" or a "Negative" that
  changed). A marker is its canonical id, or the printed name for a row kept
  as printed. Equal (marker_equal) means the same comparator, and numbers
  within 1% relative (both zero is equal), or, for a result with no number,
  the same text, case- and space-blind; two blanks are not equal. The
  earlier side comes from the report's marker_fingerprint (m171, written at
  import, with comparators and text) or, for a report from before it, from
  its stored rows, which keep no text, so a text result there never matches
  and the new report is stored. Only when the date was read from the
  report: a report whose date is the upload date (date_source 'upload')
  says nothing about when it was collected, on either side of the match.
  Lab names match case-, space- and punctuation-blind ("LabCorp" =
  "Labcorp" = "lab corp"); a report with no lab name never matches by lab
  and date.

Blocking database work: callers run it off the event loop. Nothing here
logs a lab name, a date or a filename.
"""

from __future__ import annotations

import json
import re
from typing import Iterable, Optional

_NON_ALNUM = re.compile(r"[^0-9a-z]+")

def marker_key(canonical_id, name) -> Optional[str]:
    """What a marker is matched on: its canonical id, else (a row stored as
    printed) its name, lowercased."""
    if canonical_id:
        return f"id:{canonical_id}"
    if name:
        return "name:" + " ".join(str(name).casefold().split())
    return None


def norm_text(text) -> Optional[str]:
    """A result's text as compared: case- and space-blind, None when blank."""
    if text is None:
        return None
    t = " ".join(str(text).casefold().split())
    return t or None


def values_equal(a, b) -> bool:
    """Two numbers equal within rounding: at most 1% apart relative to the
    larger, or both zero. No absolute tolerance: 0.03 and 0.04 ng/mL of
    troponin are different results. A missing number is never equal here."""
    if a is None or b is None:
        return False
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    if a == b:
        return True
    return abs(a - b) <= 0.01 * max(abs(a), abs(b))


def marker_equal(new: tuple, old: tuple) -> bool:
    """(value, comparator, text) against (value, comparator, text): the same
    comparator ("<0.5" is not "0.5"), then the numbers, or with no number on
    either side the text."""
    nv, nc, nt = new
    ov, oc, ot = old
    if (nc or None) != (oc or None):
        return False
    if nv is not None or ov is not None:
        return values_equal(nv, ov)
    a, b = norm_text(nt), norm_text(ot)
    return a is not None and a == b


def same_report(new: Iterable[tuple], earlier: Iterable[tuple]) -> bool:
    """Whether every marker on the new report, (key, value, comparator,
    text), is already on the earlier report with an equal result. A marker
    printed twice matches if any of its results do."""
    old: dict = {}
    for k, *rest in earlier:
        if k:
            old.setdefault(k, []).append(_triple(rest))
    seen = False
    for k, *rest in new:
        if not k:
            continue
        seen = True
        if not any(marker_equal(_triple(rest), o) for o in old.get(k, ())):
            return False
    return seen


def _triple(rest) -> tuple:
    rest = list(rest) + [None, None, None]
    return rest[0], rest[1], rest[2]


def lab_key(name) -> Optional[str]:
    """The lab name as dedup compares it, or None when there is none."""
    if not name:
        return None
    key = _NON_ALNUM.sub("", str(name).casefold())
    return key or None


def report_by_sha(conn, user_id, sha256: Optional[str]) -> Optional[int]:
    """The id of this person's report imported from a file with this hash."""
    if not sha256:
        return None
    row = conn.execute(
        "SELECT id FROM blood_test_reports WHERE user_id = %s AND file_sha256 = %s "
        "ORDER BY id LIMIT 1", (user_id, sha256)).fetchone()
    return _id(row)


def reports_by_lab_and_date(conn, user_id, lab_name, test_date) -> list[int]:
    """The ids of this person's reports from the same lab on the same
    collection date (from the report, not the upload), oldest first."""
    key = lab_key(lab_name)
    if key is None or not test_date:
        return []
    rows = conn.execute(
        "SELECT id, lab_name FROM blood_test_reports "
        "WHERE user_id = %s AND LEFT(CAST(test_date AS TEXT), 10) = %s "
        "AND (date_source IS NULL OR date_source <> 'upload') ORDER BY id",
        (user_id, str(test_date)[:10])).fetchall()
    return [_id(r) for r in rows or [] if lab_key(_get(r, "lab_name", 1)) == key]


def earlier_markers(conn, user_id, report_id: int) -> list[tuple]:
    """(marker_key, value, comparator, text) for each marker of the person's
    report: its marker_fingerprint when it has one, else its stored rows
    (which keep no text)."""
    rep = conn.execute("SELECT marker_fingerprint FROM blood_test_reports WHERE id = %s AND user_id = %s",
                       (report_id, user_id)).fetchone()
    fp = _get(rep, "marker_fingerprint", 0)
    if isinstance(fp, str):
        try:
            fp = json.loads(fp)
        except ValueError:
            fp = None
    if isinstance(fp, list):
        return [tuple(m) for m in fp if isinstance(m, (list, tuple)) and m]
    rows = conn.execute(
        "SELECT r.canonical_id, r.biomarker_name, r.value, r.value_comparator FROM blood_test_results r "
        "JOIN blood_test_reports p ON p.id = r.report_id "
        "WHERE r.report_id = %s AND p.user_id = %s", (report_id, user_id)).fetchall()
    out = []
    for r in rows or []:
        out.append((marker_key(_get(r, "canonical_id", 0), _get(r, "biomarker_name", 1)),
                    _get(r, "value", 2), _get(r, "value_comparator", 3), None))
    return out


def remember(conn, user_id, report_id: int, sha256: Optional[str], markers: Optional[list]) -> None:
    """Record the file's hash and the marker fingerprint on the report just
    stored. Both only serve dedup and are never sent to a client."""
    if report_id is None or (not sha256 and markers is None):
        return
    conn.execute("UPDATE blood_test_reports SET file_sha256 = COALESCE(%s, file_sha256), "
                 "marker_fingerprint = %s WHERE id = %s AND user_id = %s",
                 (sha256, json.dumps([list(m) for m in markers]) if markers is not None else None,
                  report_id, user_id))
    conn.commit()


def earlier_report(conn, user_id, report_id: int) -> Optional[dict]:
    """The earlier report as the upload response shows it: its metadata and
    its stored rows. Scoped to the person; None when it isn't theirs."""
    rep = conn.execute(
        "SELECT id, test_date, lab_name, parser, date_source, unread_count "
        "FROM blood_test_reports WHERE id = %s AND user_id = %s", (report_id, user_id)).fetchone()
    if not rep:
        return None
    rows = conn.execute(
        "SELECT r.biomarker_name, r.biomarker_category, r.value, r.unit, r.reference_low, "
        "r.reference_high, r.flag, r.value_comparator, r.unresolved "
        "FROM blood_test_results r JOIN blood_test_reports p ON p.id = r.report_id "
        "WHERE r.report_id = %s AND p.user_id = %s", (report_id, user_id)).fetchall()
    return {
        "report_id": _id(rep),
        "test_date": _get(rep, "test_date", 1),
        "lab_name": _get(rep, "lab_name", 2),
        "parser": _get(rep, "parser", 3),
        "date_source": _get(rep, "date_source", 4),
        "unread_count": _get(rep, "unread_count", 5),
        "rows": [dict(r) if not isinstance(r, (tuple, list)) else dict(zip(
            ("biomarker_name", "biomarker_category", "value", "unit", "reference_low",
             "reference_high", "flag", "value_comparator", "unresolved"), r)) for r in rows or []],
    }


def _get(row, key, idx):
    if row is None:
        return None
    if isinstance(row, (tuple, list)):
        return row[idx] if len(row) > idx else None
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return None


def _id(row) -> Optional[int]:
    v = _get(row, "id", 0)
    return int(v) if v is not None else None
