"""
Migration 200: Lp(a) gets its own analyte, and apo(a) stops resolving to
ApoA1 (HUD-122).

"Apolipoprotein (a)" normalized to "apolipoprotein a", which is Alderley's
spelling of ApoA1, so an apo(a) result was filed as ApoA1 and converted as
one (mg/dL x0.01 -> g/L); "Lp(a)" and "Lipoprotein(a)" resolved to nothing.
The registry now has lipoprotein_a (nmol/L) and lipoprotein_a_mass (mg/dL),
never converted into each other.

This seeds the new aliases, then re-files what the old mapping got wrong,
for every person, judged by the name and unit the lab printed:

  * alias rows, of any match type (manual included), that point an apo(a)
    or Lp(a) name at ApoA1;
  * results filed as ApoA1 whose printed name or unit says Lp(a): the
    lab's own value and unit come back (in the mass family, mg/L and g/L
    become mg/dL), and the reference range with them;
  * results never resolved whose printed name says Lp(a), with a unit;
  * pending review-queue entries the registry now covers.

Rows stored as printed (m161 `unresolved`) and rows whose unit was inferred
(m162) are not touched: their stored unit doesn't say what scale they are
on. Alderley's "Apolipoprotein A" in g/L is ApoA1 and stays. Idempotent.
"""

MIGRATION_VERSION = 200


def migrate(conn) -> None:
    from backend.services import biomarker_registry as breg

    lpa = breg.LIPOPROTEIN_A_IDS
    breg.seed(conn)

    aliases = 0
    for a in conn.execute("SELECT raw_name, canonical_id FROM biomarker_aliases "
                          "WHERE canonical_id = 'apolipoprotein_a1'").fetchall():
        cid = breg.canonical_of(a["raw_name"])
        if cid in lpa:
            conn.execute("UPDATE biomarker_aliases SET canonical_id = ? WHERE raw_name = ?", (cid, a["raw_name"]))
            aliases += 1

    resolved_only = " AND unresolved IS NULL" if breg.has_unresolved_column(conn) else ""
    inferred_col = ("COALESCE(unit_inferred, FALSE) AS unit_inferred"
                    if breg.has_unit_inferred_column(conn) else "FALSE AS unit_inferred")
    rows = conn.execute(
        "SELECT id, biomarker_name, value, unit, reference_low, reference_high, canonical_id, "
        f"original_name, original_unit, original_value, {inferred_col} FROM blood_test_results "
        f"WHERE (canonical_id = 'apolipoprotein_a1' OR canonical_id IS NULL){resolved_only}").fetchall()
    refiled = skipped_inferred = 0
    for r in rows:
        orig_name = r["original_name"] or r["biomarker_name"]
        orig_unit = r["original_unit"] if r["original_unit"] is not None else r["unit"]
        orig_value = r["original_value"] if r["original_value"] is not None else r["value"]
        cid = breg.canonical_of(orig_name, orig_unit)
        if cid not in lpa:
            continue
        if r["canonical_id"] is None and not orig_unit:
            continue  # Lp(a) with no unit says nothing about which series
        if r["unit_inferred"]:
            skipped_inferred += 1
            continue
        old = r["canonical_id"]
        if old:
            low, high, known = breg._printed_bounds(r, old, orig_unit, orig_value, orig_name)
        else:
            low, high, known = r["reference_low"], r["reference_high"], True
        value, unit = breg.to_canonical_units(cid, orig_value, orig_unit)
        if known:
            low, _ = breg.to_canonical_units(cid, low, orig_unit)
            high, _ = breg.to_canonical_units(cid, high, orig_unit)
        else:
            low = high = None  # a range on the wrong scale is worse than none
        disp, _, _, cat = breg.REGISTRY[cid]
        conn.execute(
            "UPDATE blood_test_results SET canonical_id = ?, biomarker_name = ?, biomarker_category = ?, "
            "value = ?, unit = ?, reference_low = ?, reference_high = ?, original_name = ?, "
            "original_unit = ?, original_value = ? WHERE id = ?",
            (cid, disp, cat, value, unit, low, high, orig_name, orig_unit, orig_value, r["id"]))
        refiled += 1

    queue = 0
    for q in conn.execute("SELECT raw_name FROM biomarker_review_queue WHERE status = 'pending'").fetchall():
        cid = breg.canonical_of(q["raw_name"])
        if cid in lpa:
            conn.execute("UPDATE biomarker_review_queue SET status = 'approved', suggested_canonical_id = ? "
                         "WHERE raw_name = ?", (cid, q["raw_name"]))
            queue += 1
    conn.commit()
    print(f"  Lp(a): {aliases} aliases, {refiled} results re-filed, {skipped_inferred} inferred-unit rows "
          f"left alone, {queue} review-queue entries cleared")
    print(f"  Migration {MIGRATION_VERSION} complete")
