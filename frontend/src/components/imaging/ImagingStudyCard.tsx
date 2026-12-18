import { useState } from 'react'
import {
  type ImagingStudy,
  type StudyType,
  formatBytes,
  getReportPdfUrl,
} from '../../hooks/useImaging'
import { ACTION_PILL_CLS, togglePillCls } from '../common/controls'
import { formatDay } from '../../lib/datetime'

interface ImagingStudyCardProps {
  study: ImagingStudy
  onView: (study: ImagingStudy) => void
  onDelete: (studyId: number) => Promise<void>
}

export const STUDY_TYPE_LABELS: Record<StudyType, string> = {
  ct: 'CT Scan',
  mri: 'MRI',
  xray: 'X-Ray',
}

export function ImagingStudyCard({ study, onView, onDelete }: ImagingStudyCardProps) {
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [isDeleting, setIsDeleting] = useState(false)
  const [showDetails, setShowDetails] = useState(false)

  const handleConfirmDelete = async (e: React.MouseEvent) => {
    e.stopPropagation()
    setIsDeleting(true)
    try {
      await onDelete(study.id)
    } finally {
      setIsDeleting(false)
      setConfirmDelete(false)
    }
  }

  // The row records what was uploaded; files_present/report_present record
  // what is still there on disk. The study record and findings survive either way.
  const filesGone = study.files_present === false && study.instance_count > 0
  const reportGone = study.report_present === false && !!study.pdf_report_path
  const hasImages = study.instance_count > 0 && study.files_present !== false
  const hasReport = !!study.pdf_report_path && study.report_present !== false
  const hasStructuredReport = Boolean(
    study.report_summary || study.report_impression || study.report_findings,
  )

  const title = study.body_part || STUDY_TYPE_LABELS[study.study_type] || 'Imaging study'
  const preview =
    study.report_impression || study.report_summary || study.description || study.report_findings

  const metaParts: string[] = []
  if (hasImages) {
    metaParts.push(`${study.instance_count.toLocaleString()} images`)
    if (study.series_count > 0) metaParts.push(`${study.series_count} series`)
  } else if (filesGone) {
    metaParts.push('Images off disk')
  }
  if (study.storage_size_bytes && study.storage_size_bytes > 0) {
    metaParts.push(formatBytes(study.storage_size_bytes))
  }
  if (hasReport) metaParts.push('PDF report')
  else if (reportGone) metaParts.push('PDF off disk')

  const handleCardClick = (e: React.MouseEvent<HTMLElement>) => {
    const target = e.target as HTMLElement | null
    if (target?.closest('button, a')) return
    onView(study)
  }

  return (
    <article
      onClick={handleCardClick}
      className="group h-full flex flex-col bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 hover:border-neutral-400 dark:hover:border-neutral-600 transition-colors cursor-pointer"
    >
      <div className="p-4 sm:p-5 flex-1 flex flex-col">
        {/* Top meta line: modality · date · chevron */}
        <div className="flex items-baseline justify-between gap-3">
          <div className="flex items-baseline gap-2 flex-wrap min-w-0">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
              {STUDY_TYPE_LABELS[study.study_type]}
            </span>
            <span aria-hidden="true" className="text-neutral-300 dark:text-neutral-700">·</span>
            <span className="text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
              {study.study_date
                ? formatDay(study.study_date, {
                    day: 'numeric',
                    month: 'short',
                    year: 'numeric',
                  })
                : 'Unknown date'}
            </span>
          </div>
          <span
            aria-hidden="true"
            className="shrink-0 text-neutral-300 dark:text-neutral-700 group-hover:text-neutral-900 dark:group-hover:text-white transition-colors"
          >
            ›
          </span>
        </div>

        {/* Clickable headline button for keyboard + screen readers */}
        <button
          type="button"
          onClick={() => onView(study)}
          className="mt-1.5 text-left group/title focus-visible:outline-none"
        >
          <h3 className="text-base font-semibold text-neutral-900 dark:text-white group-hover/title:underline decoration-dotted underline-offset-4">
            {title}
          </h3>
        </button>

        {study.facility_name && (
          <p className="mt-0.5 text-xs text-neutral-500 dark:text-neutral-400">
            {study.facility_name}
          </p>
        )}

        {/* Impression / summary preview */}
        {preview && !showDetails && (
          <p
            className="mt-2.5 prose-body !max-w-none text-[13px] text-neutral-600 dark:text-neutral-400"
            style={{
              display: '-webkit-box',
              WebkitBoxOrient: 'vertical',
              WebkitLineClamp: 3,
              lineClamp: 3,
              overflow: 'clip',
            }}
          >
            {preview}
          </p>
        )}

        {/* Metadata line */}
        {metaParts.length > 0 && (
          <p className="mt-3 text-[11px] tabular-nums text-neutral-400 dark:text-neutral-500">
            {metaParts.join(' · ')}
          </p>
        )}

        {/* Missing-files notice, stated plainly */}
        {(filesGone || reportGone) && (
          <p className="mt-2 text-[11px] leading-relaxed text-neutral-400 dark:text-neutral-500">
            {filesGone && reportGone
              ? `Images (${formatBytes(study.storage_size_bytes ?? 0)}) and PDF are no longer on disk. `
              : filesGone
                ? `DICOM files (${formatBytes(study.storage_size_bytes ?? 0)}) are no longer on disk. `
                : 'PDF report is no longer on disk. '}
            The study record and findings remain intact.
          </p>
        )}

        {/* Actions */}
        <div className="mt-auto pt-3.5 border-t border-neutral-100 dark:border-neutral-800/80 flex items-center justify-between gap-2 flex-wrap">
          <div className="flex items-center gap-1.5 flex-wrap">
            <button
              type="button"
              onClick={() => onView(study)}
              className={ACTION_PILL_CLS}
            >
              {hasImages ? 'View images' : 'Open study'}
            </button>

            {hasReport && (
              <a
                href={getReportPdfUrl(study.id)}
                target="_blank"
                rel="noopener noreferrer"
                className={togglePillCls(false)}
              >
                PDF
              </a>
            )}

            {hasStructuredReport && (
              <button
                type="button"
                onClick={() => setShowDetails((v) => !v)}
                aria-expanded={showDetails}
                className={togglePillCls(showDetails)}
              >
                {showDetails ? 'Hide notes' : 'Quick preview'}
              </button>
            )}
          </div>

          {confirmDelete ? (
            <div className="flex items-center gap-2 text-[10px] uppercase tracking-[0.12em]">
              <button
                type="button"
                onClick={() => setConfirmDelete(false)}
                disabled={isDeleting}
                className="text-neutral-500 hover:text-neutral-900 dark:text-neutral-400 dark:hover:text-white"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleConfirmDelete}
                disabled={isDeleting}
                className="font-semibold text-red-600 dark:text-red-400 hover:opacity-80 disabled:opacity-50"
              >
                {isDeleting ? 'Deleting…' : 'Confirm delete'}
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => setConfirmDelete(true)}
              className="text-[10px] uppercase tracking-[0.12em] text-neutral-400 hover:text-red-600 dark:text-neutral-500 dark:hover:text-red-400 transition-colors"
            >
              Delete
            </button>
          )}
        </div>
      </div>

      {/* Inline quick preview of summary, impression, and findings */}
      {showDetails && hasStructuredReport && (
        <div className="px-4 sm:px-5 pb-4 pt-3.5 border-t border-neutral-100 dark:border-neutral-800 space-y-3.5">
          {study.report_summary && !study.report_impression && !study.report_findings && (
            <div>
              <h4 className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1">
                Summary
              </h4>
              <p className="prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300 whitespace-pre-wrap">
                {study.report_summary}
              </p>
            </div>
          )}
          {study.report_impression && (
            <div>
              <h4 className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1">
                Impression
              </h4>
              <p className="prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300 whitespace-pre-wrap">
                {study.report_impression}
              </p>
            </div>
          )}
          {study.report_findings && (
            <div>
              <h4 className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1">
                Findings
              </h4>
              <p className="prose-body !max-w-none text-[15px] text-neutral-600 dark:text-neutral-400 whitespace-pre-wrap">
                {study.report_findings}
              </p>
            </div>
          )}
        </div>
      )}
    </article>
  )
}
