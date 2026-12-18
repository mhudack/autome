import { useState, useRef } from 'react'
import { type StudyType, formatBytes } from '../../hooks/useImaging'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { ACTION_PILL_CLS, togglePillCls } from '../common/controls'
import { useMutation, useQueryClient } from '@tanstack/react-query'

interface ImagingUploadProps {
  onUploadComplete?: () => void
}

interface ImagingUploadResult {
  study_id: number
  study_type: string
  study_date: string | null
  body_part: string | null
  series_count: number
  instance_count: number
  has_report: boolean
}

const STUDY_TYPES: { id: StudyType | ''; label: string }[] = [
  { id: '', label: 'Auto-detect' },
  { id: 'ct', label: 'CT Scan' },
  { id: 'mri', label: 'MRI' },
  { id: 'xray', label: 'X-Ray' },
]

export function ImagingUpload({ onUploadComplete }: ImagingUploadProps) {
  const [dicomFile, setDicomFile] = useState<File | null>(null)
  const [reportFile, setReportFile] = useState<File | null>(null)
  const [studyType, setStudyType] = useState<StudyType | ''>('')
  const [uploadProgress, setUploadProgress] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const [uploadSuccess, setUploadSuccess] = useState<ImagingUploadResult | null>(null)
  const dicomInputRef = useRef<HTMLInputElement>(null)
  const reportInputRef = useRef<HTMLInputElement>(null)
  const queryClient = useQueryClient()

  const uploadMutation = useMutation({
    mutationFn: async ({
      dicomFile,
      reportFile,
      studyType,
      onProgress,
    }: {
      dicomFile: File | null
      reportFile: File | null
      studyType?: StudyType
      onProgress?: (progress: number) => void
    }) => {
      const formData = new FormData()
      if (dicomFile) formData.append('dicom_file', dicomFile)
      if (reportFile) formData.append('report_file', reportFile)

      let url = '/api/upload/imaging'
      if (studyType) url += `?study_type=${studyType}`

      return new Promise<ImagingUploadResult>((resolve, reject) => {
        const xhr = new XMLHttpRequest()
        xhr.withCredentials = true

        xhr.upload.addEventListener('progress', (e) => {
          if (e.lengthComputable && onProgress) {
            onProgress(Math.round((e.loaded / e.total) * 100))
          }
        })

        xhr.addEventListener('load', () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            try {
              resolve(JSON.parse(xhr.responseText))
            } catch {
              reject(new Error('Invalid response'))
            }
          } else {
            try {
              const err = JSON.parse(xhr.responseText)
              reject(new Error(err.detail || `Upload failed: ${xhr.status}`))
            } catch {
              reject(new Error(`Upload failed: ${xhr.status}`))
            }
          }
        })

        xhr.addEventListener('error', () => reject(new Error('Network error')))
        xhr.open('POST', url)
        xhr.send(formData)
      })
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['imaging-studies'] })
      queryClient.invalidateQueries({ queryKey: ['imaging-summary'] })
    },
  })

  const acceptDicom = (file: File | undefined) => {
    if (!file) return
    if (!file.name.toLowerCase().endsWith('.zip')) {
      setError('DICOM archive must be a .zip file.')
      return
    }
    setDicomFile(file)
    setError(null)
  }

  const acceptReport = (file: File | undefined) => {
    if (!file) return
    if (!file.name.toLowerCase().endsWith('.pdf')) {
      setError('Radiology report must be a .pdf file.')
      return
    }
    setReportFile(file)
    setError(null)
  }

  const handleDrop = (e: React.DragEvent, type: 'dicom' | 'report') => {
    e.preventDefault()
    const file = e.dataTransfer.files?.[0]
    if (type === 'dicom') acceptDicom(file)
    else acceptReport(file)
  }

  const handleUpload = async () => {
    if (!dicomFile && !reportFile) return
    setError(null)
    setUploadSuccess(null)
    setUploadProgress(0)
    try {
      const result = await uploadMutation.mutateAsync({
        dicomFile,
        reportFile,
        studyType: studyType || undefined,
        onProgress: setUploadProgress,
      })
      setDicomFile(null)
      setReportFile(null)
      setStudyType('')
      setUploadProgress(0)
      if (dicomInputRef.current) dicomInputRef.current.value = ''
      if (reportInputRef.current) reportInputRef.current.value = ''
      setUploadSuccess(result)
      onUploadComplete?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Upload failed')
    }
  }

  const isUploading = uploadMutation.isPending
  const hasFiles = Boolean(dicomFile || reportFile)

  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 sm:p-6 space-y-5">
      <div>
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-neutral-900 dark:text-white">
          Upload imaging study
        </h2>
        <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">
          Attach a DICOM ZIP archive, a radiology report PDF, or both together to link them in one study.
        </p>
      </div>

      {/* Two drop zones */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {/* DICOM ZIP */}
        <div
          onDrop={(e) => handleDrop(e, 'dicom')}
          onDragOver={(e) => e.preventDefault()}
          className={`rounded-xl border border-dashed p-5 text-center transition-colors ${
            dicomFile
              ? 'border-neutral-900 dark:border-white bg-neutral-50 dark:bg-neutral-950'
              : 'border-neutral-300 dark:border-neutral-700 hover:border-neutral-900 dark:hover:border-white'
          }`}
        >
          <input
            ref={dicomInputRef}
            type="file"
            accept=".zip"
            onChange={(e) => acceptDicom(e.target.files?.[0])}
            className="hidden"
            id="dicom-upload"
          />

          <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-neutral-400 dark:text-neutral-500">
            DICOM images · ZIP
          </p>

          {dicomFile ? (
            <div className="mt-3 space-y-2">
              <div className="text-sm font-medium text-neutral-900 dark:text-white truncate">
                {dicomFile.name}
              </div>
              <div className="text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                {formatBytes(dicomFile.size)}
              </div>
              <button
                type="button"
                onClick={() => {
                  setDicomFile(null)
                  if (dicomInputRef.current) dicomInputRef.current.value = ''
                }}
                className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 hover:text-red-600 dark:hover:text-red-400"
              >
                Remove
              </button>
            </div>
          ) : (
            <div className="mt-3 space-y-2">
              <label
                htmlFor="dicom-upload"
                className={`${togglePillCls(false)} inline-block cursor-pointer`}
              >
                Choose ZIP file
              </label>
              <p className="text-[11px] text-neutral-400 dark:text-neutral-500">
                or drag and drop here
              </p>
            </div>
          )}
        </div>

        {/* Report PDF */}
        <div
          onDrop={(e) => handleDrop(e, 'report')}
          onDragOver={(e) => e.preventDefault()}
          className={`rounded-xl border border-dashed p-5 text-center transition-colors ${
            reportFile
              ? 'border-neutral-900 dark:border-white bg-neutral-50 dark:bg-neutral-950'
              : 'border-neutral-300 dark:border-neutral-700 hover:border-neutral-900 dark:hover:border-white'
          }`}
        >
          <input
            ref={reportInputRef}
            type="file"
            accept=".pdf"
            onChange={(e) => acceptReport(e.target.files?.[0])}
            className="hidden"
            id="report-upload"
          />

          <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-neutral-400 dark:text-neutral-500">
            Radiology report · PDF
          </p>

          {reportFile ? (
            <div className="mt-3 space-y-2">
              <div className="text-sm font-medium text-neutral-900 dark:text-white truncate">
                {reportFile.name}
              </div>
              <div className="text-xs tabular-nums text-neutral-500 dark:text-neutral-400">
                {formatBytes(reportFile.size)}
              </div>
              <button
                type="button"
                onClick={() => {
                  setReportFile(null)
                  if (reportInputRef.current) reportInputRef.current.value = ''
                }}
                className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 hover:text-red-600 dark:hover:text-red-400"
              >
                Remove
              </button>
            </div>
          ) : (
            <div className="mt-3 space-y-2">
              <label
                htmlFor="report-upload"
                className={`${togglePillCls(false)} inline-block cursor-pointer`}
              >
                Choose PDF file
              </label>
              <p className="text-[11px] text-neutral-400 dark:text-neutral-500">
                or drag and drop here
              </p>
            </div>
          )}
        </div>
      </div>

      {dicomFile && reportFile && (
        <p className="text-xs text-neutral-600 dark:text-neutral-400">
          Both files will be saved together as one linked study.
        </p>
      )}

      {/* Modality selector */}
      <div className="flex items-center justify-between gap-3 flex-wrap pt-1">
        <div className="flex items-center gap-1.5 flex-wrap">
          <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mr-1">
            Modality
          </span>
          {STUDY_TYPES.map((type) => (
            <button
              key={type.id}
              type="button"
              onClick={() => setStudyType(type.id)}
              className={togglePillCls(studyType === type.id)}
            >
              {type.label}
            </button>
          ))}
        </div>

        <button
          type="button"
          onClick={handleUpload}
          disabled={!hasFiles || isUploading}
          className={`${ACTION_PILL_CLS} disabled:opacity-35 inline-flex items-center gap-2`}
        >
          {isUploading ? (
            <>
              <LoadingSpinner size="sm" />
              Uploading {uploadProgress}%
            </>
          ) : (
            'Upload study'
          )}
        </button>
      </div>

      {isUploading && (
        <div className="h-1.5 bg-neutral-100 dark:bg-neutral-900 rounded-full overflow-hidden">
          <div
            className="h-full bg-neutral-900 dark:bg-white transition-all duration-200"
            style={{ width: `${uploadProgress}%` }}
          />
        </div>
      )}

      {error && (
        <p className="text-xs text-red-600 dark:text-red-400" role="alert">
          {error}
        </p>
      )}

      {uploadSuccess && (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-emerald-200 dark:border-emerald-900 bg-emerald-50/60 dark:bg-emerald-950/30 px-3.5 py-2.5 text-xs text-emerald-800 dark:text-emerald-300">
          <span>
            Uploaded {uploadSuccess.study_type?.toUpperCase() || 'study'}
            {uploadSuccess.instance_count > 0
              ? ` (${uploadSuccess.series_count} series, ${uploadSuccess.instance_count} slices)`
              : ''}
            {uploadSuccess.has_report ? ' with report' : ''}.
          </span>
          <button
            type="button"
            onClick={() => setUploadSuccess(null)}
            className="text-[10px] uppercase tracking-[0.12em] opacity-70 hover:opacity-100"
          >
            Dismiss
          </button>
        </div>
      )}
    </div>
  )
}
