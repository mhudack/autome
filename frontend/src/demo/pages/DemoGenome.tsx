import { useDemoPgx } from '../api'
import { Card, Failed, Loading, PageHead } from '../kit'

/** A phenotype that changes guidance is set in semibold, as on the real
 *  Pharmacogenomics page; normal results stay regular weight. Weight, not hue. */
function isNormal(phenotype: string): boolean {
  return phenotype === 'Normal metabolizer' || phenotype === 'Normal function'
}

/** Pharmacogenomics from the synthetic genome: each gene's diplotype, the
 *  phenotype CPIC assigns it and CPIC's guidance to prescribers; then the
 *  statins, several of which CPIC keys on two genes at once. */
export default function DemoGenome() {
  const pgx = useDemoPgx()
  if (pgx.isLoading) return <Loading />
  if (pgx.isError || !pgx.data) return <Failed />
  const { genes, statins, source } = pgx.data
  const entries = genes.reduce((n, g) => n + g.guidance.length, 0) + statins.length

  return (
    <div className="space-y-4 sm:space-y-6">
      <PageHead title="DNA" state="Medication genetics · CPIC" />
      <Card title="Medication genetics" meta={`${genes.length} genes · ${entries} guidance entries · ${source}`}>
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {genes.map(g => (
            <li key={g.gene} className="px-4 py-3">
              <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                <span className="w-20 shrink-0 text-xs font-semibold">{g.gene}</span>
                <span className="w-40 shrink-0 text-xs tabular-nums text-neutral-700 dark:text-neutral-300">{g.diplotype}</span>
                <span className={`text-xs ${isNormal(g.phenotype) ? '' : 'font-semibold'}`}>
                  {g.phenotype}
                  {g.activity_score != null && (
                    <span className="ml-2 font-normal text-[10px] uppercase tracking-[0.12em] tabular-nums text-neutral-400 dark:text-neutral-500">
                      activity score {g.activity_score}
                    </span>
                  )}
                </span>
              </div>
              <ul className="mt-2 space-y-1 sm:pl-[calc(5rem+0.75rem)]">
                {g.guidance.length === 0 && (
                  <li className="text-[11px] text-neutral-500 dark:text-neutral-400">Statins: see the next card.</li>
                )}
                {g.guidance.map(x => (
                  <li key={x.drugs} className="text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400">
                    <span className="text-neutral-800 dark:text-neutral-200">{x.drugs}</span>: {x.text}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      </Card>

      <Card title="Statins (CPIC)" meta={`${statins.length} statins`}>
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {statins.map(s => (
            <li key={s.drugs} className="px-4 py-2.5 flex flex-col sm:flex-row sm:items-baseline gap-x-3 gap-y-0.5">
              <span className="sm:w-28 shrink-0 text-xs font-semibold">{s.drugs}</span>
              <span className="sm:w-36 shrink-0 text-[10px] uppercase tracking-[0.12em] text-neutral-400 dark:text-neutral-500">
                {s.genes.join(' + ')}
              </span>
              <span className="text-[11px] leading-relaxed text-neutral-600 dark:text-neutral-300">{s.text}</span>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  )
}
