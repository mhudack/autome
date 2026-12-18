#!/usr/bin/env python3
"""Retired revisions must never inspect or modify an installation's data."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.migrations import (
    m089_dumbbell_units, m216_strong_last_manual_copy, m218_exercise_names_anchor_gate,
    m223_bare_exercise_names, m230_halve_doubled_dumbbell_weights,
)


def test_reserved_revisions():
    for revision in (m089_dumbbell_units, m216_strong_last_manual_copy, m218_exercise_names_anchor_gate,
                     m223_bare_exercise_names, m230_halve_doubled_dumbbell_weights):
        revision.migrate(None)


if __name__ == "__main__":
    test_reserved_revisions()
