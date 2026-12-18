import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from 'react'
import { ModuleSkeleton } from '../common/ModuleSkeleton'
import type { BriefSection } from '../../lib/insightsNav'
import { scrollIntoViewSettled } from '../../lib/scrollSettled'

/**
 * The Training and Genome & Labs sections of the Daily Brief (HUD-548).
 *
 * They were separate Insights tabs. Each keeps its own stored brief, its own
 * staleness check and its own on-demand Regenerate; this only puts them on the
 * same page as the daily narrative. Neither is fetched until it scrolls near
 * the viewport, so the narrative stays the first thing that loads, unless a
 * link points at one (`#training`, `#genome-labs`, legacy `?tab=fitness` /
 * `?tab=brief`), which mounts it at once and scrolls to it.
 */

const FitnessBriefCard = /*#__PURE__*/ lazy(
  () => import('../workouts/FitnessBriefCard'),
)
const GenomeLabsBriefCard = /*#__PURE__*/ lazy(() =>
  import('../dna/GenomeLabsBriefCard').then((m) => ({
    default: m.GenomeLabsBriefCard,
  })),
)

function NearViewport({
  id,
  eager,
  scrollTo,
  scrollKey,
  title,
  children,
}: {
  id: BriefSection
  eager: boolean
  scrollTo: boolean
  /** Changes on every navigation, so following the same link again re-scrolls. */
  scrollKey: string
  title: string
  children: ReactNode
}) {
  const ref = useRef<HTMLDivElement | null>(null)
  const [visible, setVisible] = useState(eager)
  useEffect(() => {
    if (eager) setVisible(true)
  }, [eager])

  useEffect(() => {
    if (visible) return
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') {
      setVisible(true)
      return
    }
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setVisible(true)
          io.disconnect()
        }
      },
      { rootMargin: '400px 0px' },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [visible])

  useEffect(() => {
    if (!scrollTo) return
    const el = ref.current
    if (!el) return
    // Re-aimed while the section above (and this one) load.
    return scrollIntoViewSettled(el)
  }, [scrollTo, scrollKey])

  const skeleton = (
    <ModuleSkeleton title={title} minHeightClass="min-h-[220px]" lines={4} />
  )

  return (
    <div id={id} ref={ref} className="scroll-mt-4">
      {visible ? <Suspense fallback={skeleton}>{children}</Suspense> : skeleton}
    </div>
  )
}

export function DailyBriefSections({
  section,
  scrollKey = '',
}: {
  section: BriefSection | null
  scrollKey?: string
}) {
  return (
    <>
      <NearViewport
        id="training"
        title="Fitness Brief"
        eager={section === 'training'}
        scrollTo={section === 'training'}
        scrollKey={scrollKey}
      >
        <FitnessBriefCard />
      </NearViewport>
      <NearViewport
        id="genome-labs"
        title="Genome & Labs Brief"
        eager={section === 'genome-labs'}
        scrollTo={section === 'genome-labs'}
        scrollKey={scrollKey}
      >
        <GenomeLabsBriefCard defaultExpanded={section === 'genome-labs'} />
      </NearViewport>
    </>
  )
}

export default DailyBriefSections
