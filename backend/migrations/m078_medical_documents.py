"""
Migration 078: medical documents — letters, reports and notes with files.

The CTCA episode set the pattern to avoid: a normal coronary angiogram sat
as an unstructured study title while the insights generator recommended the
very scan. Clinical letters are the same shape of data — an eye doctor's
IOP letter carries numbers and conclusions that belong in the analysis
context, not in a drawer. Documents here carry a text body (the note or an
analysis of the attached letter) and optionally a PDF on the volume, and
recent summaries ride into the insights generator's context.
"""

# 77 is the live max; check schema_migrations, not the highest file here.
MIGRATION_VERSION = 78


def migrate(conn) -> None:
    print("  Creating medical_documents...")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS medical_documents (
            id SERIAL PRIMARY KEY,
            user_email TEXT NOT NULL,
            doc_date DATE,
            title TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'note'
                CHECK (category IN ('note', 'letter', 'report', 'referral', 'result')),
            source TEXT,                -- clinician / practice / hospital
            body TEXT,                  -- the note itself, or analysis of the file
            file_path TEXT,             -- optional PDF on the volume
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_medical_documents_user
        ON medical_documents (user_email, doc_date DESC)
    """)
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")
