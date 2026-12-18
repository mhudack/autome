/**
 * The evidence tier of a finding, assigned by rule (backend
 * evidence_tiers.py). Weight, not hue: T1 is ink, T2 is mid, T3 is faint —
 * the same rule as confidence and magnitude.
 *
 * `variant="label"` renders the plain-language reliability signifier
 * ("Strong evidence", "Moderate evidence", "Weak evidence") shared by
 * Insights and All scores; `variant="code"` keeps the compact two-character
 * badge for tight table columns (e.g. Clinical Findings).
 */
export type EvidenceTier = 'T1' | 'T2' | 'T3'

export const TIER_LABEL: Record<EvidenceTier, string> = {
  T1: 'Strong evidence',
  T2: 'Moderate evidence',
  T3: 'Weak evidence',
}

export const TIER_TITLE: Record<EvidenceTier, string> = {
  T1: 'Strong evidence (T1) — guideline or expert-panel grade: validated large-cohort PRS, ≥2-star ClinVar P/LP in an ACMG SF gene, PharmGKB 1A/1B, CPIC diplotype',
  T2: 'Moderate evidence (T2) — replicated or reviewed: a typed effect with its interval from ≥10k, 1-star ClinVar P/LP, PharmGKB 2A/2B',
  T3: 'Weak evidence (T3) — magnitude-only, unreviewed or aggregate evidence: SNPedia, zero-star ClinVar, GWAS aggregates, PharmGKB 3/4.',
}

export function normalizeTier(tier?: string | null): EvidenceTier {
  return tier === 'T1' || tier === 'T2' ? tier : 'T3'
}

export const TIER_LABEL_CLS: Record<EvidenceTier, string> = {
  T1: 'text-neutral-900 dark:text-white font-semibold',
  T2: 'text-neutral-600 dark:text-neutral-300',
  T3: 'text-neutral-400 dark:text-neutral-500',
}

const CODE_CLS: Record<EvidenceTier, string> = {
  T1: 'text-neutral-900 dark:text-white font-semibold border-neutral-900 dark:border-white',
  T2: 'text-neutral-600 dark:text-neutral-300 font-medium border-neutral-400 dark:border-neutral-500',
  T3: 'text-neutral-400 dark:text-neutral-500 border-neutral-200 dark:border-neutral-800',
}

export function TierBadge({
  tier,
  rule,
  variant = 'code',
  className = '',
}: {
  tier?: string | null
  rule?: string | null
  variant?: 'code' | 'label'
  className?: string
}) {
  const t = normalizeTier(tier)
  const title = rule ? `${TIER_TITLE[t]}\nRule: ${rule}` : TIER_TITLE[t]
  if (variant === 'label') {
    return (
      <span
        className={`shrink-0 whitespace-nowrap text-[10px] uppercase tracking-[0.12em] ${TIER_LABEL_CLS[t]} ${className}`}
        title={title}
      >
        {TIER_LABEL[t]}
      </span>
    )
  }
  return (
    <span
      className={`inline-block shrink-0 rounded px-1 border text-[9px] leading-4 uppercase tracking-[0.12em] ${CODE_CLS[t]} ${className}`}
      title={title}
    >
      {t}
    </span>
  )
}
