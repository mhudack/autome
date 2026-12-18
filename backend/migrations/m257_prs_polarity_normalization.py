"""
Migration 257: Normalize inverted-polarity and mislabeled PGS Catalog PRS rows (HUD-519).

Adds `polarity_flipped BOOLEAN NOT NULL DEFAULT FALSE` to `prs_scores` and
idempotently backfills existing `pgs_catalog_scores` and `prs_scores` rows from
`backend.services.prs_polarity`:

  1. Trait / EFO / panel remappings (`TRAIT_OVERRIDES`):
     - `PGS002768`: remapped from `heel bone mineral density` (`EFO_0009270`,
       `screening`) to `osteoporosis` (`MONDO_0005298`, `clinical`), matching
       Mars et al. 2022 (`trait_reported='Osteoporosis'`, `trait_additional='PGS
       for bone mineral density (BMD), with high PRS indicating low BMD'`).
     - `PGS000318` / `PGS000319`: relabeled from `age at death` to
       `all-cause mortality (female)` / `all-cause mortality (male)`.
     - `PGS000139`, `PGS000991`, `PGS001993`, `PGS002210`, `PGS002215`:
       corrected misleading / truncated primary EFO labels.

  2. Mathematical weight-sign inversions (`INVERTED_POLARITY_SCORES`):
     - `PGS000883` (`eGFR_LDpredPRS`), `PGS001801` (`FEV/FVC` `PRS_Ratio`),
       and reverse-coded UKB Prive scores (`PGS001937`/`PGS002155`,
       `PGS001935`/`PGS002153`, `PGS001936`/`PGS002154`, `PGS002218`,
       `PGS001992`/`PGS002209`).
     - Negates `raw_score` and `z`, flips `percentile -> 100 - percentile`,
       flips `percentiles_by_population`, updates `tail_flag`, and marks
       `polarity_flipped = TRUE` so re-running is strictly a no-op.
"""

from __future__ import annotations

import json

MIGRATION_VERSION = 257


def _is_sqlite(conn) -> bool:
    mod = type(conn).__module__
    if "sqlite3" in mod:
        return True
    raw = getattr(conn, "_conn", None)
    return raw is not None and "sqlite3" in type(raw).__module__


def _table_exists(conn, table: str, *, sqlite: bool) -> bool:
    if sqlite:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            [table],
        ).fetchone()
        return row is not None
    row = conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = ?",
        [table],
    ).fetchone()
    return row is not None


def _table_columns(conn, table: str, *, sqlite: bool) -> set[str]:
    if sqlite:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    return {
        r[0]
        for r in conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ?",
            [table],
        ).fetchall()
    }


def migrate(conn) -> None:
    from backend.services import prs_polarity as POL
    from backend.services.pgsc_import import TAIL_FLAG

    sqlite = _is_sqlite(conn)
    if not sqlite:
        conn.execute("SET LOCAL lock_timeout = '10s'")

    # 1. Update pgs_catalog_scores for trait/EFO/panel overrides
    if _table_exists(conn, "pgs_catalog_scores", sqlite=sqlite):
        cat_cols = _table_columns(conn, "pgs_catalog_scores", sqlite=sqlite)
        for pgs_id, ov in POL.TRAIT_OVERRIDES.items():
            sets = ["trait_name = ?"]
            params: list = [ov["trait_name"]]
            if ov.get("trait_efo") and "trait_efo" in cat_cols:
                sets.append("trait_efo = ?")
                params.append(ov["trait_efo"])
            if ov.get("panel") and "panel" in cat_cols:
                sets.append("panel = ?")
                params.append(ov["panel"])
            # Update trait_description if we remapped to a different primary EFO
            # that already has a clean description in pgs_catalog_scores.
            if ov.get("trait_efo") and "trait_description" in cat_cols:
                desc_row = conn.execute(
                    "SELECT trait_description FROM pgs_catalog_scores "
                    "WHERE trait_efo = ? AND trait_description IS NOT NULL AND pgs_id <> ? LIMIT 1",
                    [ov["trait_efo"], pgs_id],
                ).fetchone()
                if desc_row and desc_row[0]:
                    sets.append("trait_description = ?")
                    params.append(desc_row[0])
            params.append(pgs_id)
            conn.execute(
                f"UPDATE pgs_catalog_scores SET {', '.join(sets)} WHERE pgs_id = ?",
                params,
            )

    # 2. Add polarity_flipped to prs_scores and backfill trait overrides + sign flips
    if _table_exists(conn, "prs_scores", sqlite=sqlite):
        prs_cols = _table_columns(conn, "prs_scores", sqlite=sqlite)
        if "polarity_flipped" not in prs_cols:
            if sqlite:
                conn.execute(
                    "ALTER TABLE prs_scores ADD COLUMN polarity_flipped BOOLEAN NOT NULL DEFAULT FALSE"
                )
            else:
                conn.execute(
                    "ALTER TABLE prs_scores ADD COLUMN IF NOT EXISTS polarity_flipped BOOLEAN NOT NULL DEFAULT FALSE"
                )
            # Commit immediately after DDL so Postgres releases ACCESS EXCLUSIVE
            # on prs_scores before running the backfill scans/updates.
            conn.commit()
            if not sqlite:
                conn.execute("SET LOCAL lock_timeout = '10s'")
            prs_cols.add("polarity_flipped")

        # 2a. Apply trait/EFO/panel overrides to existing prs_scores rows
        for pgs_id, ov in POL.TRAIT_OVERRIDES.items():
            sets = ["trait = ?"]
            params = [ov["trait_name"]]
            if ov.get("trait_efo") and "trait_efo" in prs_cols:
                sets.append("trait_efo = ?")
                params.append(ov["trait_efo"])
            if ov.get("panel"):
                if "panel" in prs_cols:
                    sets.append("panel = ?")
                    params.append(ov["panel"])
                if "category" in prs_cols:
                    sets.append("category = ?")
                    params.append(ov["panel"])
            params.append(pgs_id)
            conn.execute(
                f"UPDATE prs_scores SET {', '.join(sets)} WHERE pgs_id = ?",
                params,
            )

        # 2b. Idempotently flip sign-inverted scores not yet flipped
        inv_ids = sorted(POL.INVERTED_POLARITY_SCORES.keys())
        if inv_ids:
            has_apoe = "apoe_excluded" in prs_cols
            has_raw = "raw_score" in prs_cols
            has_z = "z" in prs_cols
            has_pct = "percentile" in prs_cols
            has_pbp = "percentiles_by_population" in prs_cols
            has_tail = "tail_flag" in prs_cols

            sel_cols = ["user_id", "pgs_id"]
            if has_apoe:
                sel_cols.append("apoe_excluded")
            if has_raw:
                sel_cols.append("raw_score")
            if has_z:
                sel_cols.append("z")
            if has_pct:
                sel_cols.append("percentile")
            if has_pbp:
                sel_cols.append("percentiles_by_population")

            marks = ",".join("?" for _ in inv_ids)
            rows = conn.execute(
                f"SELECT {', '.join(sel_cols)} FROM prs_scores "
                f"WHERE pgs_id IN ({marks}) AND NOT COALESCE(polarity_flipped, FALSE)",
                inv_ids,
            ).fetchall()

            for r in rows:
                d = dict(r) if hasattr(r, "keys") else dict(zip(sel_cols, r))
                d["polarity_flipped"] = False
                norm = POL.normalize_score_row(d)
                if not norm.get("polarity_flipped"):
                    continue

                sets = ["polarity_flipped = TRUE"]
                params = []
                if has_raw:
                    sets.append("raw_score = ?")
                    params.append(norm.get("raw_score"))
                if has_z:
                    sets.append("z = ?")
                    params.append(norm.get("z"))
                if has_pct:
                    sets.append("percentile = ?")
                    params.append(norm.get("percentile"))
                if has_pbp:
                    pbp_val = norm.get("percentiles_by_population")
                    if isinstance(pbp_val, dict):
                        pbp_val = json.dumps(pbp_val)
                    sets.append("percentiles_by_population = ?")
                    params.append(pbp_val)
                if has_tail and has_pct:
                    pct_v = norm.get("percentile")
                    sets.append("tail_flag = ?")
                    params.append(TAIL_FLAG if (pct_v is not None and (pct_v > 99 or pct_v < 1)) else None)

                where = ["user_id = ?", "pgs_id = ?", "NOT COALESCE(polarity_flipped, FALSE)"]
                params.extend([d["user_id"], d["pgs_id"]])
                if has_apoe:
                    where.append("COALESCE(apoe_excluded, FALSE) = ?")
                    params.append(bool(d.get("apoe_excluded")))

                conn.execute(
                    f"UPDATE prs_scores SET {', '.join(sets)} WHERE {' AND '.join(where)}",
                    params,
                )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
