"""
Migration 137: the insight contract's storage — plain-language summary and
technical detail, reproducibility fields, a rejection log, a glossary.

dna_insights gains summary (one or two plain-language sentences),
technical_detail (rsIDs, genotypes, depths, effect sizes, model versions;
collapsed in the UI), what_would_change (the missing measurement that
would most sharpen the finding), and the fields that make an insight
reproducible: prompt_version, model, temperature, payload_hash (with
annotation_set from m134). insight_rejections logs every validator
rejection with its reasons. glossary holds the shared explanations the
generator links to instead of redefining terms.

Schema only, cheap at startup.
"""

MIGRATION_VERSION = 137

GLOSSARY = [
    ("polygenic score", "A score that adds up many small genetic effects into one number, then compares it with other people."),
    ("percentile", "Where you sit compared with other people: the 80th percentile means higher than about 8 in 10."),
    ("diplotype", "The pair of gene versions you carry, one from each parent."),
    ("star allele", "A named version of a drug-processing gene, such as CYP2C19*2."),
    ("heterozygous", "One copy of a variant, from one parent."),
    ("homozygous", "Two copies of a variant, one from each parent."),
    ("carrier", "One copy of a recessive variant: usually no condition, but it can be passed on."),
    ("genotype", "The pair of DNA letters you carry at one site."),
    ("allele", "One version of a DNA letter or gene."),
    ("pathogenic", "Classified as disease-causing by ClinVar's submitters."),
    ("variant of uncertain significance", "A change whose effect on health is not yet known."),
    ("metabolizer", "How fast your body processes a drug: poor, intermediate, normal, rapid or ultrarapid."),
    ("penetrance", "How often people who carry a variant actually develop the condition."),
    ("read depth", "How many times the sequencer read a position; 20 or more is enough to trust a call."),
    ("evidence tier", "T1 is guideline-grade, T2 is replicated or reviewed, T3 is magnitude-only or unreviewed."),
    ("ancestry-adjusted", "Compared against people with similar genetic ancestry, so the comparison is fair."),
    ("odds ratio", "How much more or less likely something is: 1.5 means one and a half times as likely."),
    ("absolute risk", "The chance of something happening to you over a set time, such as ten years."),
    ("APOE", "A gene that affects how the body handles cholesterol and is the strongest common genetic factor in Alzheimer's disease."),
    ("hom_ref", "No variant at a site, confirmed by enough sequencing reads to trust it."),
]


def migrate(conn) -> None:
    for col, typ in (("summary", "TEXT"), ("technical_detail", "TEXT"), ("what_would_change", "TEXT"),
                     ("prompt_version", "TEXT"), ("model", "TEXT"), ("temperature", "REAL"),
                     ("payload_hash", "TEXT"), ("payload_version", "TEXT")):
        conn.execute(f"ALTER TABLE IF EXISTS dna_insights ADD COLUMN IF NOT EXISTS {col} {typ}")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS insight_rejections (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            run_id TEXT,
            title TEXT,
            attempt INTEGER,
            reasons JSONB,
            suppressed BOOLEAN NOT NULL DEFAULT FALSE,
            raw JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS glossary (
            term TEXT PRIMARY KEY,
            definition TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    for term, definition in GLOSSARY:
        conn.execute("INSERT INTO glossary (term, definition) VALUES (?, ?) ON CONFLICT (term) DO NOTHING",
                     [term, definition])
    conn.commit()
    print("  insight summary/technical_detail/reproducibility, insight_rejections, glossary ready")
    print(f"  Migration {MIGRATION_VERSION} complete")
