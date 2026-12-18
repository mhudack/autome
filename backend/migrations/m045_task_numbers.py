"""
Migration 045: Linear-style task numbers.

Every task gets a human-friendly identifier like "HOM-3":
  * task_projects.key — a short uppercase code per project (e.g. HOM for
    "Home Reno"), globally unique so a reference is unambiguous.
  * tasks.number — sequential *within* the task's project, or within the
    creator's Inbox for project-less tasks. The display ref is then
    "<KEY>-<number>" for project tasks and "INB-<number>" for Inbox tasks.

Backfill: derive a key for every existing project (first three letters of
the name, suffixed to dedupe), then number existing tasks per project /
per-user-inbox in id order.
"""

import re

MIGRATION_VERSION = 45


def _derive_key(name: str) -> str:
    letters = re.sub(r"[^A-Za-z]", "", name or "").upper()
    base = letters[:3]
    if len(base) < 2:
        base = (base + "PRJ")[:3]
    return base


def migrate(conn) -> None:
    print("  Adding task_projects.key and tasks.number")
    conn.execute("ALTER TABLE task_projects ADD COLUMN IF NOT EXISTS key TEXT")
    conn.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS number INTEGER")

    print("  Backfilling project keys")
    used: set = set()
    # Seed with any keys already present (re-run safety).
    for r in conn.execute("SELECT key FROM task_projects WHERE key IS NOT NULL").fetchall():
        used.add(r["key"])
    rows = conn.execute(
        "SELECT id, name FROM task_projects WHERE key IS NULL ORDER BY id"
    ).fetchall()
    for r in rows:
        base = _derive_key(r["name"])
        candidate = base
        n = 1
        while candidate in used:
            n += 1
            candidate = f"{base}{n}"
        used.add(candidate)
        conn.execute("UPDATE task_projects SET key = %s WHERE id = %s", (candidate, r["id"]))

    print("  Enforcing unique project keys")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_task_projects_key ON task_projects(key)"
    )

    print("  Numbering existing tasks per project / inbox")
    conn.execute(
        """
        WITH numbered AS (
            SELECT id,
                   ROW_NUMBER() OVER (
                       PARTITION BY project_id,
                                    (CASE WHEN project_id IS NULL THEN creator_email ELSE NULL END)
                       ORDER BY id
                   ) AS rn
            FROM tasks
        )
        UPDATE tasks t SET number = numbered.rn
        FROM numbered
        WHERE numbered.id = t.id AND t.number IS NULL
        """
    )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
