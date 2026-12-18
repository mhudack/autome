import { useQuery } from '@tanstack/react-query'
import type { ApoeResponse } from '../../types'
import { ApoeHidden } from './ApoeChoice'
import { CoverageLabel, NotTested } from './CoverageLabel'
import { NO_CALL_CHIP } from '../../hooks/useGenomeSource'
import { useApoePreference } from '../../hooks/useApoePreference'

export const APOE_QUERY_KEY = ['genome', 'apoe'] as const

const CARD_CLS = 'rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-4'
const TITLE_CLS = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'

/**
 * APOE as a stored call: both sites, genotypes and read depths, or why it is
 * not determined. An absent variant is reference only with depth. On /dna
 * (HUD-367) as its own card.
 *
 * A result is drawn only when both the person's saved choice is "show" and
 * the server sent one (HUD-66, HUD-109): otherwise `hidden_by_preference`
 * with no result fields. Chosen not to see it: the ApoeHidden line. Not
 * chosen yet: nothing here, because the page's ApoeChoice card above is
 * where that choice is made.
 *
 * It sits under the Brain & Nervous System filter and after that domain's
 * card under "All", never under Medications: APOE is not a drug-response
 * gene.
 */
export function ApoeResultCard() {
  const { data, isError } = useQuery<ApoeResponse>({
    queryKey: APOE_QUERY_KEY,
    queryFn: async () => {
      const r = await fetch('/api/genome/apoe', { credentials: 'include' })
      if (!r.ok) throw new Error(`apoe ${r.status}`)
      return r.json()
    },
  })
  // The preference is checked before anything from the cache is drawn: a
  // result fetched under "show" must not outlive the person hiding it while
  // the refetch is in flight, or after one that fails (HUD-367 review). It
  // only narrows what is drawn; a result shows only when the server sent one.
  const { value: preference } = useApoePreference()
  // No genome: nothing to show or hide, under any choice.
  if (data?.status === 'no_genome') return null
  if (preference === 'hide') return <HiddenCard />
  // Not chosen yet (the choice is the page's ApoeChoice card) or still loading.
  if (preference !== 'show') return null
  if (isError && !data) {
    return (
      <section className={CARD_CLS} data-module="apoe">
        <h2 className={TITLE_CLS}>APOE</h2>
        <p className="mt-2 text-xs text-neutral-500 dark:text-neutral-400">APOE didn't load.</p>
      </section>
    )
  }
  if (!data) return null
  if (data.status === 'hidden_by_preference') {
    // The server's answer wins over the cached preference: not chosen yet,
    // nothing; chosen not to see it, one line.
    if (data.disclosure === 'ask') return null
    return <HiddenCard />
  }
  const sites = Object.entries(data.sites ?? {})
  const chip = data.genome?.source === 'array'
  // On a chip: which defining SNPs the chip read (spec §4.9).
  const missing = sites.filter(([, s]) => s.status === 'not_assayed').map(([r]) => r)
  const chipLine = !chip ? null
    : data.state === 'called' ? 'rs429358 and rs7412 assayed'
    : missing.length ? `${missing.join(' and ')} not assayed; APOE not determined`
    : null
  return (
    <section className={CARD_CLS} data-module="apoe">
      <div className="flex items-baseline justify-between">
        <h2 className={TITLE_CLS}>APOE</h2>
        <span className={`text-sm tabular-nums ${data.status === 'called' ? 'font-semibold text-neutral-900 dark:text-white' : 'text-neutral-500 dark:text-neutral-400'}`}>
          {data.diplotype ?? 'not determined'}
        </span>
      </div>
      <div className="mt-2 grid grid-cols-1 sm:grid-cols-2 gap-3 text-[11px] tabular-nums text-neutral-600 dark:text-neutral-400">
        {sites.map(([rsid, s]) => {
          // A chip call whose per-site genotypes the server withholds
          // (Ancestry's "no ε4" path) renders no genotype at all.
          const slot = chip && s.status === 'not_assayed' ? <NotTested />
            : s.genotype != null ? s.genotype
            : chip && s.status !== 'no_call' ? null
            : 'no call'
          return (
          <div key={rsid} title={s.basis}>
            <span className="text-neutral-900 dark:text-white">{rsid}</span>
            <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
            {s.chrom}:{s.pos?.toLocaleString('en-US')}
            {slot != null && (
              <>
                <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
                {slot}
              </>
            )}
            {!chip && (
              <>
                <span className="mx-1 text-neutral-300 dark:text-neutral-700">·</span>
                {s.depth != null ? `${s.depth}×` : 'depth unknown'}
              </>
            )}
            {chip && s.status === 'no_call' && (
              <span className="block text-neutral-500 dark:text-neutral-400">{NO_CALL_CHIP}</span>
            )}
          </div>
          )
        })}
      </div>
      {chipLine && <CoverageLabel className="mt-2">{chipLine}</CoverageLabel>}
      {data.note && !chipLine && (
        <p className="mt-2 text-[11px] text-neutral-500 dark:text-neutral-400">{data.note}</p>
      )}
    </section>
  )
}

function HiddenCard() {
  return (
    <section className={CARD_CLS} data-module="apoe">
      <h2 className={TITLE_CLS}>APOE</h2>
      <ApoeHidden className="mt-2" />
    </section>
  )
}
