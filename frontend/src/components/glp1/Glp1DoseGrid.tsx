import { gridDayLabel, gridIntakeOpacity, gridSeverityOpacity, gridSymptomRows, type DoseGrid, type DoseGridCell } from '../../lib/glp1'

/*
 * Symptoms, calories and protein by day since the last dose (HUD-452).
 * Day 0 is the dose day. Each cell is a mean in ink opacity with its n
 * beneath; a cell with fewer entries than the server's minimum is empty and
 * shows only its n. Means only: no coefficients, no comparison, no verdict.
 */

const TITLE = 'text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white'
const CARD = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4'

function Cell({ cell, opacity, text, label }: { cell: DoseGridCell; opacity: number; text?: string; label: string }) {
  const empty = cell.value == null
  return (
    <div
      role="img"
      aria-label={empty ? `${label}: ${cell.n} entries, too few to show` : `${label}: ${text ?? cell.value}, ${cell.n} entries`}
      className="flex flex-col items-center gap-0.5"
    >
      <div
        className={`h-6 w-full rounded ${empty ? 'border border-dashed border-neutral-200 dark:border-neutral-800' : 'bg-neutral-900 dark:bg-white'}`}
        style={empty ? undefined : { opacity: Math.max(opacity, 0.04) }}
        title={empty ? undefined : text}
      />
      <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">{cell.n}</span>
    </div>
  )
}

function Row({ label, cells, opacity, fmt }: {
  label: string
  cells: DoseGridCell[]
  opacity: (v: number | null) => number
  fmt?: (v: number) => string
}) {
  return (
    <div className="grid items-start gap-1" style={{ gridTemplateColumns: `6.5rem repeat(${cells.length}, minmax(0, 1fr))` }}>
      <div className="truncate pt-1 text-xs text-neutral-900 dark:text-white">{label}</div>
      {cells.map((c, i) => (
        <Cell key={i} cell={c} opacity={opacity(c.value)} label={`${label}, day ${i}`}
          text={c.value == null ? undefined : fmt ? fmt(c.value) : String(c.value)} />
      ))}
    </div>
  )
}

export function Glp1DoseGrid({ grid }: { grid: DoseGrid }) {
  const rows = gridSymptomRows(grid)
  const has = (cs: DoseGridCell[]) => cs.some(c => c.n > 0)
  const showCal = has(grid.calories)
  const showPro = has(grid.protein)
  if (!rows.length && !showCal && !showPro) return null
  const max = (cs: DoseGridCell[]) => Math.max(0, ...cs.map(c => c.value ?? 0))
  const calMax = max(grid.calories)
  const proMax = max(grid.protein)
  const n = grid.days
  return (
    <section className={`${CARD} space-y-3`} aria-label="By day since dose">
      <div className="flex items-baseline justify-between gap-3">
        <div className={TITLE}>By day since dose</div>
        <div className="text-[10px] text-neutral-400 dark:text-neutral-500">Mean per day · n under each cell</div>
      </div>
      <div className="grid gap-1" style={{ gridTemplateColumns: `6.5rem repeat(${n}, minmax(0, 1fr))` }}>
        <div className="text-[10px] text-neutral-400 dark:text-neutral-500">Day</div>
        {Array.from({ length: n }, (_, i) => (
          <div key={i} className="text-center text-[10px] tabular-nums text-neutral-500 dark:text-neutral-400">{gridDayLabel(i)}</div>
        ))}
      </div>
      {rows.length > 0 && (
        <div className="space-y-1.5">
          {rows.map(r => (
            <Row key={r.id} label={r.label} cells={r.cells} opacity={gridSeverityOpacity}
              fmt={v => `${v.toFixed(1)} of 3`} />
          ))}
        </div>
      )}
      {(showCal || showPro) && (
        <div className="space-y-1.5 border-t border-neutral-100 pt-3 dark:border-neutral-800">
          {showCal && <Row label="Calories" cells={grid.calories} opacity={v => gridIntakeOpacity(v, calMax)} fmt={v => `${v} kcal`} />}
          {showPro && <Row label="Protein" cells={grid.protein} opacity={v => gridIntakeOpacity(v, proMax)} fmt={v => `${v} g`} />}
        </div>
      )}
      <p className="text-[10px] text-neutral-400 dark:text-neutral-500">
        Day 0 is the dose day, for weekly medicines. Symptoms are the mean severity over days with an entry. Intake is the mean of daily totals over days with at least {grid.min_kcal ?? 500} kcal logged, today excluded. Cells with fewer than {grid.min_n} days are left empty.
      </p>
    </section>
  )
}
