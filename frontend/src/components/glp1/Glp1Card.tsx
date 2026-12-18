import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ComposedChart, Line, ReferenceLine, ResponsiveContainer, Scatter, Tooltip, YAxis } from 'recharts'
import { Band, PanelTooltip, REFERENCE, panelAxis, usePanelChrome } from '../charts/panelKit'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { CardAddButton } from '../common/CardAddButton'
import { useToday, localDay, shiftDay } from '../../hooks/useToday'
import { GLP1_PATH, useGlp1Catalog, useGlp1Enabled, useGlp1Levels, useGlp1Series, useGlp1State, type Glp1Series } from '../../hooks/useGlp1'
import {
  cardCurve,
  cardHeadline,
  cardSubline,
  cardWeightBand,
  glp1View,
  markerLabels,
  nextDoseFrame,
  placeMarkers,
  type Glp1Drug,
  type Glp1Levels,
  type Glp1Regimen,
  type Glp1ViewInput,
  type WeightBandRow,
} from '../../lib/glp1'
import { DoseForm } from './Glp1Forms'
import { LevelCurveBand, LevelStripBand } from './Glp1Levels'
import { useUnits } from '../../hooks/useUnits'
import { chartBodyWeight, chartBodyWeightToKg, formatBodyWeight } from '../../lib/units'

const CARD = 'bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-3 sm:p-4'

/** The card's data and its state, shared with the page. */
export function useGlp1Overview() {
  const enabled = useGlp1Enabled()
  const state = useGlp1State(enabled)
  const catalog = useGlp1Catalog(enabled)
  const { data: todayInfo } = useToday()
  // The server's day for this person first: "Today" is its schedule.
  const today = state.data?.today ?? todayInfo?.date ?? localDay()
  const status: Glp1ViewInput['status'] =
    state.isPending ? 'pending'
    : state.isError ? 'error'
    : state.data === null ? 'not_found'
    : 'success'
  const view = glp1View({
    enabled,
    status,
    regimens: state.data?.regimens,
    nextDoses: state.data?.next_doses,
    drugs: catalog.data?.drugs,
    today,
  })
  return { enabled, state, catalog, today, view }
}

/** The page's default range, so the card and the page share one query. */
export const CARD_SERIES_DAYS = 90

/** The card's one band (HUD-145): the page's 7-day mean weight, with the
 *  dose rules. Nothing at all with no weigh-in in range; a lone point is a
 *  dot, since a line needs two. */
function WeightBand({ series, regimens, drugs }: { series: Glp1Series; regimens: Glp1Regimen[]; drugs: Glp1Drug[] | undefined }) {
  const { axisStroke, cursorFill, ink } = usePanelChrome()
  const wu = useUnits().body_weight
  // Plotted in the person's unit (pounds for stone), formatted back for the tooltip.
  const band = useMemo(() => {
    const b = cardWeightBand(series.days)
    const m = (v: number | null) => (v == null ? null : chartBodyWeight(v, wu))
    return { ...b, rows: b.rows.map(r => ({ ...r, weight: m(r.weight), lone: m(r.lone) })) }
  }, [series.days, wu])
  const markers = useMemo(
    () => placeMarkers(markerLabels(series.markers, regimens, drugs), series.days.map(d => d.date)),
    [series.markers, series.days, regimens, drugs])
  const markerOn = useMemo(() => new Map(markers.map(m => [m.date, m.label])), [markers])
  if (band.state === 'none') return null
  return (
    <div className="mt-3">
      <Band title="Weight" to="/scales" meta={`${wu}, 7-day mean`} height="h-[4.5rem]">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={band.rows} margin={{ top: 4, right: 6, left: 6, bottom: 0 }}>
            {panelAxis(axisStroke, 16)}
            <YAxis hide domain={[`dataMin - ${chartBodyWeight(0.6, wu)}`, `dataMax + ${chartBodyWeight(0.6, wu)}`]} />
            {/* The rules carry no label at this height; the tooltip names them. */}
            <Tooltip cursor={{ fill: cursorFill }} content={<PanelTooltip rows={(r: WeightBandRow) => (
              <>
                {r.weight == null
                  ? <div className="text-neutral-400">No weigh-in in the prior 7 days</div>
                  : <div className="text-neutral-700 dark:text-neutral-200">{formatBodyWeight(chartBodyWeightToKg(r.weight, wu), wu)}</div>}
                {markerOn.has(r.date) && <div className="text-neutral-500 dark:text-neutral-400">{markerOn.get(r.date)}</div>}
              </>
            )} />} />
            {markers.map(m => (
              <ReferenceLine key={`${m.date}-${m.label}`} x={m.date} stroke={REFERENCE} strokeDasharray="3 3" />
            ))}
            <Line type="monotone" dataKey="weight" stroke={ink} strokeWidth={1.5} dot={false} activeDot={{ r: 3 }} connectNulls={false} isAnimationActive={false} />
            {band.rows.some(r => r.lone != null) && (
              <Scatter dataKey="lone" fill={ink} isAnimationActive={false} legendType="none"
                shape={(p: { cx?: number; cy?: number }) => (p.cx == null || p.cy == null ? <g /> : <circle cx={p.cx} cy={p.cy} r={2.5} fill={ink} />)} />
            )}
          </ComposedChart>
        </ResponsiveContainer>
      </Band>
    </div>
  )
}

/** The card's modeled level (HUD-147): the latest drug's curve, or its phase
 *  strip when the label gives no half-life. Nothing without a dose. */
function CardLevel({ levels }: { levels: Glp1Levels }) {
  const curve = cardCurve(levels.curves)
  if (curve) return <div className="mt-3"><LevelCurveBand curve={curve} compact /></div>
  const strip = levels.strips[0]
  return strip ? <div className="mt-3"><LevelStripBand strip={strip} /></div> : null
}

/**
 * The dashboard's GLP-1 card (THEME.md, Dashboard cards): one headline
 * figure, "Next dose · Mon, Oct 12" ("Due · Thu, Oct 8" once it has
 * passed), one muted line under it, the medicine and its last dose, and
 * under that one short weight band, the page's 7-day mean with the dose
 * rules (HUD-145). The header "+" logs a dose inline, as food's adds food.
 * Nothing at all while tracking is off, and never a prompt (those are on
 * /glp1 only).
 */
export function Glp1Card() {
  const { enabled, state, catalog, today, view } = useGlp1Overview()
  const [logging, setLogging] = useState(false)
  // Only once there's a medicine: an empty or failed card draws no band.
  const series = useGlp1Series(view.kind === 'active' ? enabled : false,
    shiftDay(today, -(CARD_SERIES_DAYS - 1)), today)
  const levels = useGlp1Levels(view.kind === 'active' ? enabled : false,
    shiftDay(today, -(CARD_SERIES_DAYS - 1)), today)
  const navigate = useNavigate()

  if (view.kind === 'hidden') return null

  // With no medicine, "+" goes to where one is added; otherwise it logs a dose.
  const add = view.kind === 'empty'
    ? <CardAddButton label="Set up GLP-1" onClick={() => navigate(GLP1_PATH, { state: { add: true } })} />
    : <CardAddButton label="Log dose" onClick={() => setLogging(true)} />

  const header = (
    <div className="flex items-center justify-between gap-3 mb-3">
      <Link to={GLP1_PATH} className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white hover:opacity-60 transition-opacity">
        GLP-1
      </Link>
      {!logging && add}
    </div>
  )

  if (logging && (view.kind === 'active' || view.kind === 'loading')) {
    return (
      <div className={CARD}>
        {header}
        {view.kind === 'loading'
          ? <div className="flex justify-center py-3"><LoadingSpinner size="sm" /></div>
          : <DoseForm regimens={state.data?.regimens ?? []} drugs={catalog.data?.drugs}
              onDone={() => setLogging(false)} onCancel={() => setLogging(false)} />}
      </div>
    )
  }

  if (view.kind === 'loading') {
    // The loaded card's height, so nothing below it jumps.
    return <div className={CARD}>{header}<div className="h-12 sm:h-[52px] flex items-center justify-center"><LoadingSpinner size="sm" /></div></div>
  }
  if (view.kind === 'error') {
    return (
      <div className={CARD}>
        {header}
        <p className="text-sm text-neutral-500 dark:text-neutral-400">
          Couldn't load GLP-1 doses.{' '}
          <button type="button" onClick={() => void state.refetch()}
            className="underline decoration-dotted underline-offset-2 hover:decoration-solid text-neutral-900 dark:text-white">
            Retry
          </button>
        </p>
      </div>
    )
  }
  if (view.kind === 'empty') {
    return <div className={CARD}>{header}<p className="text-sm text-neutral-500 dark:text-neutral-400">No medicine added.</p></div>
  }

  const h = cardHeadline(view.rows)
  if (!h) return null
  return (
    <div className={CARD}>
      {header}
      <div className="flex items-baseline gap-2 min-w-0">
        <span className="text-sm text-neutral-500 dark:text-neutral-400 shrink-0">{nextDoseFrame(h.row.nextDate, today)}</span>
        <span className="text-xl sm:text-2xl font-bold tabular-nums text-neutral-900 dark:text-white truncate">
          {h.row.figure ?? '--'}
        </span>
      </div>
      <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400 tabular-nums truncate">{cardSubline(h, today)}</p>
      {/* The band's height while it loads, so the card doesn't jump. */}
      {series.isPending && <div className="mt-3 h-[5.75rem]" aria-hidden="true" />}
      {levels.data && <CardLevel levels={levels.data} />}
      {series.data && <WeightBand series={series.data} regimens={state.data?.regimens ?? []} drugs={catalog.data?.drugs} />}
    </div>
  )
}
