import { Link } from 'react-router-dom'
import { useNotableFindings } from '../../hooks/useVariants'
import { GenotypeDisplay } from './GenotypeDisplay'
import type { NotableFinding } from '../../types'

/**
 * The top findings across every source, as `/variants/notable` ranks them:
 * ClinVar pathogenic calls, SNPedia magnitude 3+, PharmGKB level 1–2, and
 * genome-wide-significant GWAS hits whose risk allele is carried. It sits
 * above the Important Findings list, which is SNPedia only.
 *
 * ClinVar's `pathogenic_unreviewed` tier — a pathogenic assertion with no
 * assertion criteria — is listed with the others but labeled as such and not
 * in red. The endpoint scores it below an expert-panel call for the same
 * reason.
 */
export function NotableFindings({ limit = 12 }: { limit?: number }) {
  const { data, isError } = useNotableFindings(limit)

  if (isError || !data || data.data.length === 0) return null

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden mb-4">
      <div className="px-4 py-2.5 border-b border-neutral-100 dark:border-neutral-800 flex items-baseline justify-between gap-3 flex-wrap">
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Notable Findings
        </h2>
        <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-500 dark:text-neutral-400">
          top {data.data.length} across ClinVar · SNPedia · PharmGKB · GWAS
        </span>
      </div>
      {data.data.map((f) => (
        <NotableRow key={`${f.source}-${f.id}-${f.significance ?? ''}`} finding={f} />
      ))}
    </div>
  )
}

function NotableRow({ finding: f }: { finding: NotableFinding }) {
  const verdict = verdictFor(f)
  return (
    <Link
      to={`/variant/${f.rsid || f.id}`}
      className="flex items-center gap-3 px-4 py-2 border-b border-neutral-100 dark:border-neutral-800 last:border-b-0 hover:bg-neutral-50 dark:hover:bg-neutral-900/60 transition-colors"
    >
      <div className="flex-1 min-w-0 text-xs leading-snug text-neutral-700 dark:text-neutral-300 truncate" title={f.description || undefined}>
        {f.gene && (
          <>
            <span className="font-medium text-neutral-900 dark:text-white">{f.gene}</span>
            <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
          </>
        )}
        {f.description || <span className="text-neutral-300 dark:text-neutral-700">—</span>}
      </div>
      <div
        className={`w-40 shrink-0 text-[11px] font-medium uppercase tracking-[0.1em] truncate ${verdict.className}`}
        title={verdict.title}
      >
        {verdict.label}
      </div>
      <div className="w-16 shrink-0 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
        {f.source}
      </div>
      <div className="w-36 shrink-0 text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500 truncate text-right">
        {f.rsid || '—'}
        <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
        <GenotypeDisplay genotype={f.genotype} refAllele={f.ref} alt={f.alt} zygosity={f.zygosity} />
      </div>
    </Link>
  )
}

/**
 * What the row's verdict column says and whether it carries color. ClinVar
 * keeps its convention (red pathogenic, amber likely); SNPedia's repute keeps
 * the same green/red the browsers use. Everything else is a label, in ink.
 */
function verdictFor(f: NotableFinding): { label: string; className: string; title?: string } {
  const ink = 'text-neutral-500 dark:text-neutral-400'
  if (f.source === 'ClinVar') {
    const evaluated = f.last_evaluated ? ` · evaluated ${f.last_evaluated}` : ''
    if (f.category === 'pathogenic_unreviewed') {
      return {
        label: `${f.significance ?? 'Pathogenic'} · no assertion criteria`,
        className: ink,
        title: `${f.review_status ?? 'No assertion criteria provided'}${evaluated}`,
      }
    }
    const stars = f.review_stars ? '★'.repeat(f.review_stars) + ' ' : ''
    return {
      label: `${stars}${f.significance ?? f.category}`,
      className:
        f.category === 'pathogenic'
          ? 'text-red-600 dark:text-red-400'
          : 'text-amber-600 dark:text-amber-400',
      title: `${f.review_status ?? ''}${evaluated}`,
    }
  }
  if (f.source === 'SNPedia') {
    return {
      label: `${f.category} · ${f.significance ?? ''}`.trim(),
      className:
        f.category === 'bad'
          ? 'text-red-600 dark:text-red-400'
          : f.category === 'good'
          ? 'text-green-600 dark:text-green-400'
          : ink,
      title: `SNPedia repute ${f.category}`,
    }
  }
  return { label: f.significance ?? f.category, className: ink }
}
