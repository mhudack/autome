"""
Migration 235: name the gated score a stored insight's PRS source rests on (HUD-388).

The APOE text gate hides an insight whose text or sources name a gated score
id. A stored PRS source entry recorded only the trait, so a sentence written
while APOE was shown ("your ApoB genetic score is at the 97th percentile")
stayed visible to someone who now hides APOE. New insights record `pgs_id` on
each PRS source entry (dna_insights._source_entry). This backfills the stored
ones, without regenerating anything and without touching their text:

  * Only rows generated under "show" or of unknown provenance (NULL). Text
    generated while APOE was hidden had no APOE input.
  * Only PRS entries with no `pgs_id` yet, matched on trait to that person's
    own full (not APOE-excluded) scores in prs_scores. A trait shared by a
    gated and an ungated score gets the gated id: hiding too much fails closed.
  * Only gated ids are added (disclosure.APOE_PGS_IDS), and only in
    `sources`, which the gate already reads in Python and in the SQL tool.

Not covered: a trait that no longer matches a current score, and pgsc_calc
scores (withheld by source, not id); the migration prints how many rows that
leaves. Actions derived from these insights are HUD-388's follow-up.

Rerun-safe: an entry that has a `pgs_id` is skipped. HUD-388 claimed m235.
"""

import json

MIGRATION_VERSION = 235


def _norm(trait) -> str:
    return " ".join(str(trait or "").lower().split())[:160]


def backfill_sources(sources_json, gated_by_trait: dict):
    """The sources JSON with a gated `pgs_id` added to each PRS entry that
    lacks one and whose trait matches a gated score; None when unchanged."""
    try:
        sources = json.loads(sources_json or "[]")
    except (TypeError, ValueError):
        return None
    if not isinstance(sources, list):
        return None
    changed = False
    for entry in sources:
        if not isinstance(entry, dict) or entry.get("pgs_id") or str(entry.get("source") or "") != "PRS":
            continue
        ids = gated_by_trait.get(_norm(entry.get("detail")))
        if ids:
            entry["pgs_id"] = sorted(ids)[0]
            changed = True
    return json.dumps(sources) if changed else None


def unnamed_prs(sources_json) -> bool:
    try:
        sources = json.loads(sources_json or "[]")
    except (TypeError, ValueError):
        return False
    return isinstance(sources, list) and any(
        isinstance(e, dict) and e.get("source") == "PRS" and not e.get("pgs_id") for e in sources)


def migrate(conn) -> None:
    from backend.services.disclosure import APOE_PGS_IDS, GENERATED_HIDDEN

    conn.execute("SET LOCAL lock_timeout = '10s'")
    rows = conn.execute("""
        SELECT id, user_id, sources FROM dna_insights
        WHERE (apoe_disclosure_at_generation IS NULL OR apoe_disclosure_at_generation NOT IN (?, ?))
          AND sources LIKE '%"PRS"%'
    """, list(GENERATED_HIDDEN)).fetchall()
    scores: dict = {}
    updated = unmatched = 0
    for r in rows:
        uid = r["user_id"]
        if uid not in scores:
            by_trait: dict = {}
            for s in conn.execute(
                    "SELECT pgs_id, trait FROM prs_scores WHERE user_id = ? AND NOT COALESCE(apoe_excluded, false)",
                    [uid]).fetchall():
                if s["pgs_id"] in APOE_PGS_IDS:
                    by_trait.setdefault(_norm(s["trait"]), set()).add(s["pgs_id"])
            scores[uid] = by_trait
        new = backfill_sources(r["sources"], scores[uid])
        if new is not None:
            # Only if the row is as it was read: a regeneration that landed
            # in between already carries the ids.
            conn.execute("UPDATE dna_insights SET sources = ? WHERE id = ? AND sources = ?",
                         [new, r["id"], r["sources"]])
            updated += 1
        elif unnamed_prs(r["sources"]):
            unmatched += 1
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION}: named a gated score in {updated} stored insight(s); "
          f"{unmatched} show-era insight(s) with a PRS source matched no gated score")
