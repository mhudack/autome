"""What counts as a pathogenic ClinVar classification, in one place.

ClinVar's aggregate classification is a string that is often compound:
"Pathogenic/Likely pathogenic", "Pathogenic; risk factor",
"Pathogenic/Pathogenic, low penetrance; risk factor" (HFE C282Y). Two
callers each kept a list of three exact values and so missed every
compound one — a heterozygous C282Y carrier had no red pin and no
insight. The rule is a prefix: it starts with Pathogenic or Likely
pathogenic and is not a conflict.
"""

# For SQL, against a column named clinical_significance (alias as needed).
PATHOGENIC_SQL = (
    "((clinical_significance LIKE 'Pathogenic%' OR clinical_significance LIKE 'Likely pathogenic%')"
    " AND clinical_significance NOT LIKE '%Conflicting%')"
)


def pathogenic_sql(column: str = "clinical_significance") -> str:
    return PATHOGENIC_SQL.replace("clinical_significance", column)


def is_pathogenic(significance: str | None) -> bool:
    if not significance:
        return False
    s = significance.strip()
    return (s.startswith("Pathogenic") or s.startswith("Likely pathogenic")) and "Conflicting" not in s


# ------------------------------------------------- array frequency gate --
#
# Genotyping chips are unreliable at rare variants: heterozygous chip calls at
# variants under 0.001% frequency had a positive predictive value of about 16%
# (Weedon et al., BMJ 2021). So a P/LP call from an array is a finding only if
# it also passes the star gate and ClinVar's own highest population frequency
# (AF_EXAC / AF_TGP / AF_ESP) is at least ARRAY_MIN_AF. Everything else is an
# "unconfirmed chip call": listed, never used by insights, actions or
# summaries. Spec §4.6. The matviews compute the same rule as `confirmation`
# (m156): 'sequenced', 'array', or 'array_unconfirmed'.

ARRAY_MIN_AF = 0.001
CONFIRMATION_SEQUENCED = "sequenced"
CONFIRMATION_ARRAY = "array"
CONFIRMATION_ARRAY_UNCONFIRMED = "array_unconfirmed"

# ------------------------------------------------- call-quality gate --
#
# A sequenced call at DP < 10 or GQ < 20, one the bundle rates low
# confidence, or an imputed one never drives a flag, a finding or an
# insight (HUD-322; backend/services/call_quality.py has the whole policy).
# The matviews don't carry depth, so the gate looks the row up by
# variant_id. A field that is NULL doesn't count against the call.

def low_quality_sql(alias: str) -> str:
    """True for a `variants` row (aliased) too weak to report."""
    a = alias
    return (f"({a}.assay IS DISTINCT FROM 'array' AND ({a}.depth < 10 OR {a}.genotype_quality < 20 "
            f"OR {a}.call_confidence = 'low' OR {a}.call_origin = 'imputed'))")


def quality_ok_sql(variant_id_col: str = "variant_id") -> str:
    """The gate, as m225's variant_call_low_quality(): the same predicate
    as low_quality_sql, a primary-key lookup per matview row. Not written
    inline: Postgres flattened NOT EXISTS into a sequential scan of every
    person's variants, and a correlated scalar subquery's cost estimate
    tipped the stats query into JIT compilation (about 4 s a request)."""
    return f"NOT variant_call_low_quality({variant_id_col})"


# For SQL against user_clinvar_variants: rows that may be reported as
# findings (the star gate is applied separately, as before): not an
# unconfirmed chip call, and not a low-quality sequenced call.
REPORTABLE_SQL = f"({quality_ok_sql()} AND confirmation IS DISTINCT FROM 'array_unconfirmed')"

ARRAY_ROW_LABEL = "Array genotype · not clinically confirmed"
UNCONFIRMED_HEADER = ("Unconfirmed chip calls. Rare-variant calls from genotyping chips "
                      "require confirmation by sequencing.")


def reportable_sql(alias: str = "") -> str:
    col = f"{alias}.confirmation" if alias else "confirmation"
    vid = f"{alias}.variant_id" if alias else "variant_id"
    return f"({quality_ok_sql(vid)} AND {col} IS DISTINCT FROM 'array_unconfirmed')"


def confirmation_of(assay: str | None, af_values) -> str:
    """The matview's `confirmation`, in Python: for a WGS call 'sequenced';
    for an array call 'array' when max(AF) >= ARRAY_MIN_AF, else
    'array_unconfirmed' (no frequency on record is unconfirmed)."""
    if (assay or "wgs") != "array":
        return CONFIRMATION_SEQUENCED
    afs = [float(a) for a in (af_values or []) if a is not None]
    if afs and max(afs) >= ARRAY_MIN_AF:
        return CONFIRMATION_ARRAY
    return CONFIRMATION_ARRAY_UNCONFIRMED
