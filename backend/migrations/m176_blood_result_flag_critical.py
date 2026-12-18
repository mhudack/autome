"""
Migration 176: the lab's critical marker on a blood result (HUD-95).

blood_test_results.flag stores the direction (H, L, or A for none), so a
result the lab printed as "HH", "Critical Low" or "Panic High" was stored as
plain H or L and the critical part was lost. flag_critical keeps it: TRUE
when the lab marked the result critical or panic, whatever its direction.
Set at upload from the parser's flag words and the AI read's "critical"
field; a critical result raises the "talk to your doctor" health action
(services/blood_flag_actions.py), as a directionless 'A' does since HUD-81.

Schema only, no backfill. Nothing stored before this keeps the flag as the
lab printed it: the parser reduced it to H/L/A before the insert, and the
PDFs are not kept. So an existing row can't be told critical from merely
high, and every existing row reads FALSE. Re-uploading a report sets it.

Nullable with no default, so the ALTER is a catalog change, not a rewrite;
readers treat NULL as FALSE.
"""

# HUD-95 claims m176 (Oct 10), after HUD-81's m175.
MIGRATION_VERSION = 176


def migrate(conn) -> None:
    conn.execute("ALTER TABLE IF EXISTS blood_test_results ADD COLUMN IF NOT EXISTS flag_critical BOOLEAN")
    conn.commit()
