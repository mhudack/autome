import { siteLabel, siteMap, SITE_SPOTS, shortDate, type Glp1Dose } from '../../lib/glp1'

/*
 * The injection-site map (HUD-150). Front view; "left" is the person's left,
 * so it sits on the viewer's right. Every taken or late injection with a site
 * is an ink dot that fades with age. Nothing is ranked, counted, or marked
 * "next": where to inject next is the person's and their prescriber's call.
 */

export function SiteMap({ doses, today }: { doses: Pick<Glp1Dose, 'site' | 'local_date' | 'status'>[]; today: string }) {
  const { dots, unmapped } = siteMap(doses, today)
  if (!dots.length && !unmapped.length) {
    return <p className="text-sm text-neutral-500 dark:text-neutral-400">No sites logged.</p>
  }
  const label = dots.length
    ? `Injection sites, front view: ${dots.slice(0, 8).map(d => `${siteLabel(d.site)} ${d.date}`).join('; ')}`
    : 'No injection sites on the map'
  return (
    <div>
      {dots.length > 0 && (
        <svg viewBox="0 0 100 200" role="img" aria-label={label} className="mx-auto block h-64 w-auto">
          <g fill="none" strokeWidth="1" className="stroke-neutral-300 dark:stroke-neutral-700">
            <circle cx="50" cy="18" r="11" />
            <path d="M36 34 Q30 36 28 46 L18 90 M64 34 Q70 36 72 46 L82 90" />
            <path d="M36 34 L36 112 Q36 118 38 122 L36 190 M64 34 L64 112 Q64 118 62 122 L64 190 M36 34 L64 34 M38 122 L62 122 M50 122 L50 190" />
          </g>
          {dots.map((d, i) => {
            const spot = SITE_SPOTS[d.site]
            // Repeats at one site step aside so each injection stays visible.
            const n = dots.slice(0, i).filter(x => x.site === d.site).length
            return (
              <circle
                key={`${d.date}-${d.site}-${i}`}
                cx={spot.x + (n % 3) * 3.5 - 3.5}
                cy={spot.y + Math.floor(n / 3) * 3.5}
                r="2.6"
                className="fill-neutral-900 dark:fill-white"
                opacity={d.opacity}
              >
                <title>{`${siteLabel(d.site)} · ${shortDate(d.date, today)}`}</title>
              </circle>
            )
          })}
        </svg>
      )}
      <p className="mt-2 text-center text-[10px] text-neutral-400 dark:text-neutral-500">
        Front view. Each dot is an injection; older ones are fainter.
      </p>
      {unmapped.length > 0 && (
        <ul className="mt-3 divide-y divide-neutral-100 dark:divide-neutral-800">
          {unmapped.map((x, i) => (
            <li key={`${x.date}-${x.site}-${i}`} className="py-1.5 first:pt-0 last:pb-0 flex items-baseline justify-between gap-3 text-xs">
              <span className="text-neutral-900 dark:text-white">{siteLabel(x.site)}</span>
              <span className="tabular-nums text-neutral-500 dark:text-neutral-400">{shortDate(x.date, today)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
