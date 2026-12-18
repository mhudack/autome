import { useState } from 'react'
import {
  useImagingStudies,
  useImagingSummary,
  useDeleteImagingStudy,
  type ImagingStudy,
} from '../hooks/useImaging'
import { ImagingStudyCard } from '../components/imaging/ImagingStudyCard'
import { ImagingUpload } from '../components/imaging/ImagingUpload'
import { DomainImportStrip } from '../components/import/DomainImportStrip'
import { DicomViewer } from '../components/imaging/DicomViewer'
import { LoadingSpinner } from '../components/common/LoadingSpinner'
import { Metric, MetricSlab } from '../components/common/Metric'
import { ACTION_PILL_CLS, SECONDARY_PILL_CLS } from '../components/common/controls'
import { EmptyState } from '../components/common/EmptyState'
import { formatDay } from '../lib/datetime'

function SummaryCards() {
  const { data: summary, isLoading } = useImagingSummary()

  if (isLoading) {
    return (
      <div className="flex justify-center py-4">
        <LoadingSpinner size="sm" />
      </div>
    )
  }

  if (!summary || summary.total_studies === 0) {
    return null
  }

  const lastDate = summary.last_study_date
    ? formatDay(summary.last_study_date, { day: 'numeric', month: 'short', year: 'numeric' })
    : undefined

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-1">
      <MetricSlab className="grid-cols-2 sm:grid-cols-4">
        <Metric
          label="Studies"
          value={summary.total_studies}
          sub={lastDate ? `latest ${lastDate}` : undefined}
        />
        <Metric label="CT" value={summary.ct_count} />
        <Metric label="MRI" value={summary.mri_count} />
        <Metric label="X-Ray" value={summary.xray_count} />
      </MetricSlab>
    </div>
  )
}

export function Imaging() {
  const [showUpload, setShowUpload] = useState(false)

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <h1 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Imaging
        </h1>
        <button
          type="button"
          onClick={() => setShowUpload((v) => !v)}
          className={showUpload ? SECONDARY_PILL_CLS : ACTION_PILL_CLS}
        >
          {showUpload ? 'Close upload' : 'Upload study'}
        </button>
      </div>

      <DomainImportStrip domains="imaging" />

      <ImagingPanel showUpload={showUpload} onToggleUpload={setShowUpload} />
    </div>
  )
}

export function ImagingPanel({
  showUpload: controlledUpload,
  onToggleUpload,
}: {
  showUpload?: boolean
  onToggleUpload?: (open: boolean) => void
} = {}) {
  const [internalUpload, setInternalUpload] = useState(false)
  const showUpload = controlledUpload ?? internalUpload
  const setShowUpload = onToggleUpload ?? setInternalUpload

  const [viewingStudy, setViewingStudy] = useState<ImagingStudy | null>(null)

  const { data, isLoading, refetch } = useImagingStudies()
  const deleteMutation = useDeleteImagingStudy()

  const studies = data?.studies ?? []

  const handleDelete = async (studyId: number) => {
    await deleteMutation.mutateAsync(studyId)
    if (viewingStudy?.id === studyId) setViewingStudy(null)
  }

  const handleUploadComplete = () => {
    setShowUpload(false)
    refetch()
  }

  return (
    <div className="space-y-5">
      <SummaryCards />

      {showUpload && <ImagingUpload onUploadComplete={handleUploadComplete} />}

      {isLoading ? (
        <div className="flex justify-center py-12">
          <LoadingSpinner size="lg" />
        </div>
      ) : studies.length === 0 ? (
        !showUpload && (
          <EmptyState
            title="No imaging studies yet"
            body="Upload a DICOM ZIP from a CT, MRI or X-ray, or a radiology report PDF, to view the scans and keep the findings here."
            actions={[{ label: 'Upload a study', onClick: () => setShowUpload(true) }]}
          />
        )
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {studies.map((study) => (
            <ImagingStudyCard
              key={study.id}
              study={study}
              onView={setViewingStudy}
              onDelete={handleDelete}
            />
          ))}
        </div>
      )}

      {/* Study & DICOM Viewer Modal */}
      {viewingStudy && (
        <DicomViewer study={viewingStudy} onClose={() => setViewingStudy(null)} />
      )}
    </div>
  )
}
