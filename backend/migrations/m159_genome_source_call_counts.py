"""
Migration 159: call counts on the genome source row (HUD-29 review, P1).

`GET /api/genome/source` counted every one of the person's `variants` rows
on each request (four COUNT FILTERs over ~5M rows for a whole genome).
genome_sources gains `call_counts` JSONB — {rows, variant_calls,
reference_calls, no_calls} — written by `genome_store.load_genome` as it
copies the rows, and read by the endpoint.

Schema only, cheap at startup. Existing primary sources are filled lazily:
the first request for a source whose `call_counts` is NULL counts once and
stores the result (routers/genome.py), so startup never scans `variants`.
Number to be re-checked against the live max.
"""

MIGRATION_VERSION = 159


def migrate(conn) -> None:
    conn.execute("ALTER TABLE IF EXISTS genome_sources ADD COLUMN IF NOT EXISTS call_counts JSONB")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
