"""Versions of the rules the pipeline applies, stored beside the data they
were applied to.

A rule change that is only in code leaves every stored row tiered,
scored or generated under the old rule. Each rule set has a version
string; the stored value is compared at startup and, when it differs, the
dependent stage is re-run for every genome (in a thread, after startup
settles) and the affected insights regenerated. The keys:

  tier_rules      backend/services/evidence_tiers.TIER_RULES_VERSION
  prs_config      hash of the PRS panel config + reference artifacts
  prompt_version  dna_insights prompt version
  annotation_set  annotation_runs.annotation_set_hash (annotation_set_format
                  records which recipe made it; a new recipe is adopted, not
                  treated as new annotations)
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

logger = logging.getLogger(__name__)


def get_version(conn, key: str) -> Optional[str]:
    try:
        r = conn.execute("SELECT value FROM pipeline_versions WHERE key = ?", [key]).fetchone()
    except Exception:
        conn.rollback()
        return None
    return r["value"] if r else None


def set_version(conn, key: str, value: str) -> None:
    conn.execute("""
        INSERT INTO pipeline_versions (key, value, updated_at) VALUES (?, ?, now())
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
    """, [key, value])
    conn.commit()


def reconcile(conn, key: str, current: str, apply: Callable[[], None], log=None) -> bool:
    """Run `apply` when the stored version of `key` differs from `current`,
    then record it. Returns whether it ran."""
    log = log or (lambda _m: None)
    stored = get_version(conn, key)
    if stored == current:
        return False
    log(f"{key}: stored {stored!r} != current {current!r}; applying")
    apply()
    set_version(conn, key, current)
    return True


def reconcile_annotation_set(conn, current: str, apply: Callable[[], None], log=None) -> bool:
    """reconcile() for the annotation-set hash, except that a change in how
    the hash is computed (annotation_runs.ANNOTATION_SET_FORMAT) is not a
    change in the annotations: the new value is adopted without running
    `apply`, so a new recipe does not regenerate every genome's insights."""
    from .annotation_runs import ANNOTATION_SET_FORMAT
    log = log or (lambda _m: None)
    if get_version(conn, "annotation_set_format") != ANNOTATION_SET_FORMAT:
        log(f"annotation_set: hash format now {ANNOTATION_SET_FORMAT}; adopting {current!r} without regenerating")
        set_version(conn, "annotation_set", current)
        set_version(conn, "annotation_set_format", ANNOTATION_SET_FORMAT)
        return False
    return reconcile(conn, "annotation_set", current, apply, log=log)


def reconcile_all_in_background(delay_s: float = 90.0) -> threading.Thread:
    """Startup hook: after the app settles, re-tier when the tier rules
    changed and re-run the PRS stage when its config changed, regenerating
    insights for every genome affected."""
    def _run() -> None:
        import time
        time.sleep(delay_s)
        try:
            from ..database import get_db_context
            from .evidence_tiers import TIER_RULES_VERSION, retier_annotations
            affected: set = set()
            # Across every genome and the shared annotation tables: a schema-owner
            # job, not a person's. At (c) the pool hands MAINTENANCE the owner connection.
            from . import db_context
            with db_context.maintenance(), get_db_context() as conn:
                def retier() -> None:
                    retier_annotations(conn, log=logger.info)
                    from .dna_insights import retier_insights
                    affected.update(retier_insights(conn, log=logger.info))
                reconcile(conn, "tier_rules", TIER_RULES_VERSION, retier, log=logger.info)
                try:
                    from .dna_insights import PROMPT_VERSION
                    from .insight_validator import PAYLOAD_VERSION
                    def prompt_changed() -> None:
                        users = [r["user_id"] for r in conn.execute(
                            "SELECT DISTINCT user_id FROM variants WHERE user_id IS NOT NULL").fetchall()]
                        affected.update(users)
                        logger.info("pipeline_versions: prompt/payload version changed; %d genome(s) to regenerate", len(users))
                    reconcile(conn, "prompt_version", f"{PROMPT_VERSION}+{PAYLOAD_VERSION}", prompt_changed, log=logger.info)
                except Exception:
                    logger.exception("pipeline_versions: prompt-version reconcile failed")
                try:
                    from .annotation_runs import annotation_set_hash
                    aset = annotation_set_hash(conn)
                    def annotations_changed() -> None:
                        users = [r["user_id"] for r in conn.execute(
                            "SELECT DISTINCT user_id FROM variants WHERE user_id IS NOT NULL").fetchall()]
                        affected.update(users)
                        logger.info("pipeline_versions: annotation set changed; %d genome(s) to regenerate", len(users))
                    reconcile_annotation_set(conn, aset, annotations_changed, log=logger.info)
                except Exception:
                    logger.exception("pipeline_versions: annotation-set reconcile failed")
                try:
                    from .prs_stage import config_hash, run_prs_stage_for_all
                    def prs() -> None:
                        affected.update(run_prs_stage_for_all(conn, reason="config changed", log=logger.info))
                    reconcile(conn, "prs_config", config_hash(), prs, log=logger.info)
                except Exception:
                    logger.exception("pipeline_versions: PRS reconcile failed")
            if affected:
                from .dna_insights import start_generation
                for uid in sorted(affected):
                    logger.info("pipeline_versions: regenerating insights for user %s", uid)
                    # Each regeneration claims its run as that person (spawn does the rest).
                    with db_context.as_user(int(uid)):
                        start_generation(str(uid))
        except Exception:
            logger.exception("pipeline_versions: reconcile failed")
    from . import db_context
    return db_context.spawn(_run, name="pipeline-versions")
