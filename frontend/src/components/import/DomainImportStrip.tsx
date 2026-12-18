import { useUploadsOptional } from '../../contexts/UploadContext'
import { DOMAIN_LABEL, type ImportDomain } from '../../lib/importsApi'
import { ACTION_PILL_CLS } from '../common/controls'
import { SECONDARY_PILL_CLS } from '../common/EmptyState'
import { RunningDot } from './ImportProgress'

/**
 * Compact monochrome status strip for destination pages (`/dna`, `/blood`,
 * `/imaging`, `/food`, `/workouts`). Renders nothing when no import for the
 * domain is uploading, queued, running, or awaiting confirmation.
 */
export function DomainImportStrip({ domains }: { domains: ImportDomain | ImportDomain[] }) {
  const ctx = useUploadsOptional()
  if (!ctx) return null
  const { client, server, total } = ctx.activeForDomain(domains)
  if (total === 0) return null

  const firstClient = client[0]
  const firstServer = server[0]
  const awaitingFood = server.find(j => j.status === 'awaiting_confirmation')

  const label = firstClient
    ? `${DOMAIN_LABEL[firstClient.domain]} · Uploading ${firstClient.percent}%`
    : firstServer
      ? [
          DOMAIN_LABEL[firstServer.domain],
          firstServer.stages.find(s => s.status === 'running')?.detail || firstServer.status_line || 'Importing…',
        ].filter(Boolean).join(' · ')
      : 'Importing…'

  const activeStage = firstServer
    ? (firstServer.stages.find(s => s.status === 'running') ?? firstServer.stages.find(s => s.key === firstServer.current_stage))
    : undefined

  const determinatePct = firstClient
    ? firstClient.percent
    : activeStage != null && activeStage.total != null && activeStage.total > 0 && activeStage.current != null && activeStage.current >= 0
      ? Math.min(100, Math.round((activeStage.current / activeStage.total) * 100))
      : null

  return (
    <div
      role="status"
      aria-live="polite"
      className="rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black px-4 py-3 flex flex-wrap items-center justify-between gap-3"
    >
      <div className="min-w-0 flex-1 space-y-1.5">
        <div className="flex items-center gap-2 min-w-0">
          <RunningDot />
          <span className="text-xs font-medium text-neutral-900 dark:text-white truncate tabular-nums">
            {label}
          </span>
          {total > 1 && (
            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 shrink-0 tabular-nums">
              +{total - 1} more
            </span>
          )}
        </div>
        {!awaitingFood && (
          <progress
            className="import-progress-bar"
            max={100}
            value={determinatePct ?? undefined}
            aria-label={label}
          />
        )}
      </div>
      <div className="flex items-center gap-2 shrink-0">
        {awaitingFood ? (
          <button
            type="button"
            onClick={() => ctx.openFoodReview(awaitingFood.id)}
            className={ACTION_PILL_CLS}
          >
            Review &amp; confirm
          </button>
        ) : (
          <button
            type="button"
            onClick={() => ctx.openTray(firstServer?.id ?? firstClient?.id)}
            className={SECONDARY_PILL_CLS}
          >
            Progress
          </button>
        )}
      </div>
    </div>
  )
}
