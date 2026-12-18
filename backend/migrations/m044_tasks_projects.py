"""
Migration 044: Todoist-style tasks & projects.

Adds a small task manager on top of the existing `users` table. The
shape mirrors Todoist minus teams:

  * task_projects        — a named, colourable list owned by one user.
  * task_project_members — who a project is shared with (incl. the owner).
                           Membership is the single source of truth for
                           "can this user see/edit the project and its
                           tasks". Sharing == inserting a member row.
  * tasks                — a task. project_id NULL means it lives in the
                           creator's private Inbox. assignee_email is the
                           person responsible (must be a project member).
                           Completion is derived from completed_at.
  * task_labels          — per-user labels (@home, @work). Labels are
                           private to their owner even on shared tasks.
  * task_label_links     — many-to-many task <-> label.
  * task_comments        — per-task activity thread, visible to every
                           member of the task's project.

Everything keys off user_email (TEXT) like the rest of the app. Foreign
keys cascade so deleting a project removes its members/tasks, and
deleting a task removes its label links and comments.
"""

MIGRATION_VERSION = 44


def migrate(conn) -> None:
    print("  Creating task_projects")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_projects (
            id          SERIAL PRIMARY KEY,
            owner_email TEXT NOT NULL,
            name        TEXT NOT NULL,
            color       TEXT,
            position    INTEGER NOT NULL DEFAULT 0,
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            archived_at TIMESTAMP
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_projects_owner ON task_projects(owner_email)"
    )

    print("  Creating task_project_members")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_project_members (
            id          SERIAL PRIMARY KEY,
            project_id  INTEGER NOT NULL REFERENCES task_projects(id) ON DELETE CASCADE,
            user_email  TEXT NOT NULL,
            role        TEXT NOT NULL DEFAULT 'member',
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (project_id, user_email)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_project_members_user ON task_project_members(user_email)"
    )

    print("  Creating tasks")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id             SERIAL PRIMARY KEY,
            project_id     INTEGER REFERENCES task_projects(id) ON DELETE CASCADE,
            creator_email  TEXT NOT NULL,
            assignee_email TEXT,
            title          TEXT NOT NULL,
            description    TEXT,
            priority       SMALLINT NOT NULL DEFAULT 0,
            due_date       DATE,
            completed_at   TIMESTAMP,
            position       INTEGER NOT NULL DEFAULT 0,
            created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_assignee ON tasks(assignee_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_creator ON tasks(creator_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due_date)")

    print("  Creating task_labels")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_labels (
            id          SERIAL PRIMARY KEY,
            owner_email TEXT NOT NULL,
            name        TEXT NOT NULL,
            color       TEXT,
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (owner_email, name)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_labels_owner ON task_labels(owner_email)"
    )

    print("  Creating task_label_links")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_label_links (
            task_id  INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            label_id INTEGER NOT NULL REFERENCES task_labels(id) ON DELETE CASCADE,
            PRIMARY KEY (task_id, label_id)
        )
    """)

    print("  Creating task_comments")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_comments (
            id           SERIAL PRIMARY KEY,
            task_id      INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            author_email TEXT NOT NULL,
            body         TEXT NOT NULL,
            created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_comments_task ON task_comments(task_id)"
    )

    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
