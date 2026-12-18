import { useMemo } from 'react'
import { Line, LineChart, ResponsiveContainer, Tooltip, YAxis } from 'recharts'
import { Band, PanelTooltip, movingAverage, panelAxis, usePanelChrome } from '../../components/charts/panelKit'
import { useDemoDaily, useDemoJournal } from '../api'
import { Card, Failed, Loading, PageHead, day } from '../kit'

/** Mood over the year and the journal pages written along the way. */
export default function DemoJournal() {
  const journal = useDemoJournal()
  const daily = useDemoDaily(365)
  const { ink, axisStroke } = usePanelChrome()

  const rows = daily.data?.rows ?? []
  const mood = useMemo(() => {
    // Not drawn until 7 of the 14 days have a mood: before that the
    // "average" is the first day or two alone, and the line opened on a
    // spike that was only the window warming up.
    const avg = movingAverage(rows, r => r.mood, 14, 7)
    return rows.map((r, i) => ({ date: r.date, mood: r.mood, avg: avg[i] }))
  }, [rows])

  if (journal.isLoading || daily.isLoading) return <Loading />
  if (journal.isError || daily.isError || !journal.data) return <Failed />
  const pages = journal.data.pages

  return (
    <div className="space-y-4 sm:space-y-6">
      <PageHead title="Wiki" state={`${pages.length} diary pages · mood logged daily, 1 to 5`} />

      <Card title="Mood">
        <div className="p-3 sm:p-4">
          <Band title="" meta="14-day average">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={mood} margin={{ top: 4, right: 4, left: 4, bottom: 0 }}>
                {panelAxis(axisStroke)}
                <YAxis hide domain={[1, 5]} />
                <Tooltip cursor={{ stroke: axisStroke }} content={<PanelTooltip rows={(d: any) => (
                  <div className="tabular-nums">Mood {d.mood} · 14-day {d.avg ?? '--'}</div>
                )} />} />
                <Line type="monotone" dataKey="avg" stroke={ink} strokeWidth={2} dot={false} activeDot={{ r: 3 }} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </Band>
        </div>
      </Card>

      <Card title="Pages" meta="Newest first">
        <ul className="divide-y divide-neutral-100 dark:divide-neutral-800">
          {pages.map(p => (
            <li key={p.date + p.title} className="px-4 py-4">
              <div className="flex items-baseline justify-between gap-3">
                <h3 className="text-sm sm:text-base font-semibold">{p.title}</h3>
                <span className="text-[10px] uppercase tracking-[0.14em] tabular-nums text-neutral-400 dark:text-neutral-500 shrink-0">
                  {day(p.date)} · mood {p.mood}
                </span>
              </div>
              <p className="prose-body mt-2 text-[15px] text-neutral-700 dark:text-neutral-300">{p.body}</p>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  )
}
