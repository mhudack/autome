"""Per-user exercise summary cache — same pattern as gene_cache.

Powers the [[exercise:…]] wiki autocomplete + chip subtitle without
re-joining strong_sets ⨝ strong_workouts (and manual_sets) on every
keystroke. Refreshed by handlers that mutate workouts.
"""

from __future__ import annotations

import logging

from ..database import get_db_context

logger = logging.getLogger(__name__)


def refresh_user_exercise_cache(user_id: str) -> int:
    """Rebuild user_exercise_summary for one user. Idempotent — wipes
    the user's rows first so renamed/deleted exercises drop out. Runs
    in a single transaction so concurrent reads see either the
    pre-refresh or post-refresh state."""
    with get_db_context() as conn:
        conn.execute(
            "DELETE FROM user_exercise_summary WHERE user_id = %s",
            (user_id,),
        )
        cursor = conn.execute(
            """
            INSERT INTO user_exercise_summary
                (user_id, exercise_name, workout_count, total_sets,
                 max_weight, total_volume, first_performed, last_performed,
                 refreshed_at)
            SELECT %s,
                   exercise_name,
                   COUNT(DISTINCT workout_id) AS workout_count,
                   COUNT(*) AS total_sets,
                   MAX(weight_kg) AS max_weight,
                   SUM(COALESCE(weight_kg, 0) * COALESCE(reps, 0)) AS total_volume,
                   MIN(date) AS first_performed,
                   MAX(date) AS last_performed,
                   NOW()
            FROM (
                SELECT s.exercise_name, ('s' || w.id) AS workout_id,
                       s.weight_kg, s.reps, w.date::date AS date
                FROM strong_sets s
                JOIN strong_workouts w ON s.workout_id = w.id
                WHERE w.user_id = %s
                  -- The merge copied these into manual_workouts (source
                  -- 'strong'); the manual half below already counts them.
                  AND NOT EXISTS (
                      SELECT 1 FROM manual_workouts mw
                      WHERE mw.user_id = w.user_id AND mw.source = 'strong'
                        AND mw.external_id = w.id)
                  AND s.set_order != 'Rest Timer'
                  AND s.exercise_name IS NOT NULL AND s.exercise_name <> ''
                  AND w.date IS NOT NULL AND w.date <> ''
                UNION ALL
                SELECT ms.exercise_name, ('m' || ms.workout_id) AS workout_id,
                       ms.weight_kg, ms.reps, ms.completed_at::date AS date
                FROM manual_sets ms
                WHERE ms.user_id = %s
                  AND NOT EXISTS (SELECT 1 FROM manual_workouts pw
                                  WHERE pw.id = ms.workout_id AND pw.status = 'planned')
                  AND ms.set_type != 'rest'
                  AND ms.exercise_name IS NOT NULL AND ms.exercise_name <> ''
            ) t
            GROUP BY exercise_name
            RETURNING 1
            """,
            (user_id, user_id, user_id),
        )
        n = sum(1 for _ in cursor.fetchall())
        conn.commit()
    logger.info("exercise cache: refreshed %d names for %s", n, user_id)
    return n
