"""Refresh of the materialized views derived from `variants`.

These exist because joining a 5M-row variant table against the annotation
tables per request is measured in seconds, not milliseconds:

  * `variant_density_1mb`    — the Genome karyotype's density shading
  * `user_clinvar_variants`  — the variant/ClinVar intersection behind the
                               Genome highlight pins, the DNA page's ClinVar
                               counts, and Notable Variants (m069–m071)

They are snapshots, so they are wrong the moment a genome is imported and stay
wrong until something rebuilds them. That "something" used to be a human
remembering to POST /api/genome/refresh, which is not a plan — an import would
finish, the page would look fine, and it would be showing the *previous*
genome's findings with no error anywhere.

Every path that writes to `variants` calls `refresh_genome_views()` when it
finishes: the web upload, the CLI importer, and the endpoint (which is now just
a manual trigger for the same function rather than a second implementation).

Deliberately non-fatal. A completed import with stale views is recoverable by
running the refresh again; an import marked failed because a derived view
couldn't rebuild is not.
"""

import logging
import time

logger = logging.getLogger(__name__)

# Order matters only for readability; they're independent.
GENOME_VIEWS = ("variant_density_1mb", "user_clinvar_variants", "genome_clinvar_hits")


def _own(matview: str) -> str:
    """What a person's read names instead of the matview: its security-barrier
    view (m245), aliased to the matview's name so the rest of the query reads
    the same. hh_app has no grant on the matview itself."""
    from . import db_context
    return f"{matview}_own AS {matview}" if db_context.current_mode() == "bound" else matview


def own_clinvar() -> str:
    return _own("user_clinvar_variants")


def own_density() -> str:
    return _own("variant_density_1mb")


def refresh_genome_views(log=None) -> dict:
    """Rebuild every view derived from `variants`.

    `log` is an optional callable for progress, so the VCF importer can thread
    its own logger through.

    Returns {view_name: seconds | None}, where None means that view failed.

    Through hh_admin.refresh_genome_views() (m244, upgraded to CONCURRENTLY in
    m259): REFRESH needs the table owner, and from HUD-438 (c) the app's
    request and job paths don't run as it. The function takes no name and
    refreshes its own fixed list concurrently (non-blocking for readers) in
    per-view subtransactions; a failure of the call itself fails every view
    (None), never reads as success.
    """
    from ..database import get_db_context

    def _say(msg: str) -> None:
        logger.info(msg)
        if log:
            log(msg)

    results: dict[str, float | None] = {v: None for v in GENOME_VIEWS}
    try:
        with get_db_context() as conn:
            conn.execute("SET LOCAL statement_timeout = '10min'")
            rows = conn.execute("SELECT view_name, refreshed, seconds, error "
                                "FROM hh_admin.refresh_genome_views()").fetchall()
            conn.commit()
    except Exception as e:  # noqa: BLE001
        _say(f"Refresh of the genome views failed (non-fatal here): {type(e).__name__}")
        return results
    # A view the function didn't report stays None: a failure, never a
    # success. A row for a view not on the list is ignored.
    for r in rows:
        name = r["view_name"]
        if name not in results:
            continue
        if r["refreshed"]:
            results[name] = round(float(r["seconds"] or 0), 1)
            _say(f"Refreshed {name} in {results[name]:.1f}s")
        else:
            results[name] = None
            _say(f"Refresh of {name} failed (non-fatal): {r['error']}")
    return results
