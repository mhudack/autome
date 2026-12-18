import { useState, useEffect, useRef, useCallback, useId } from 'react'
import dicomParser from 'dicom-parser'
import {
  useImagingStudy,
  useSeriesInstances,
  getDicomFileUrl,
  getReportPdfUrl,
  formatBytes,
  type ImagingStudy,
  type ImagingSeries,
} from '../../hooks/useImaging'
import { LoadingSpinner } from '../common/LoadingSpinner'
import { formatDay } from '../../lib/datetime'
import { STUDY_TYPE_LABELS } from './ImagingStudyCard'

interface DicomViewerProps {
  study: ImagingStudy
  onClose: () => void
}

type WindowPresetKey = 'auto' | 'soft' | 'lung' | 'bone' | 'brain'

const WINDOW_PRESETS: { key: WindowPresetKey; label: string; wc?: number; ww?: number }[] = [
  { key: 'auto', label: 'Auto' },
  { key: 'soft', label: 'Soft', wc: 40, ww: 400 },
  { key: 'lung', label: 'Lung', wc: -600, ww: 1500 },
  { key: 'bone', label: 'Bone', wc: 400, ww: 1800 },
  { key: 'brain', label: 'Brain', wc: 40, ww: 80 },
]

// Render DICOM pixel data to canvas with optional window/level override & invert
function renderDicomToCanvas(
  canvas: HTMLCanvasElement,
  dataSet: dicomParser.DataSet,
  pixelData: Uint8Array | Uint16Array | Int16Array,
  opts: { preset: WindowPresetKey; invert: boolean },
) {
  const rows = dataSet.uint16('x00280010') || 0
  const cols = dataSet.uint16('x00280011') || 0
  const bitsAllocated = dataSet.uint16('x00280100') || 8
  const pixelRepresentation = dataSet.uint16('x00280103') || 0 // 0 = unsigned, 1 = signed
  const windowCenter = dataSet.floatString('x00281050')
  const windowWidth = dataSet.floatString('x00281051')
  const rescaleIntercept = dataSet.floatString('x00281052') || 0
  const rescaleSlope = dataSet.floatString('x00281053') || 1
  const photometricInterpretation = dataSet.string('x00280004') || 'MONOCHROME2'
  const samplesPerPixel = dataSet.uint16('x00280002') || 1

  if (rows === 0 || cols === 0) {
    throw new Error('Invalid image dimensions')
  }

  canvas.width = cols
  canvas.height = rows
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('Could not get canvas context')

  const imageData = ctx.createImageData(cols, rows)

  // Handle RGB images
  if (samplesPerPixel === 3 && photometricInterpretation === 'RGB') {
    for (let i = 0; i < rows * cols; i++) {
      const r = pixelData[i * 3] as number
      const g = pixelData[i * 3 + 1] as number
      const b = pixelData[i * 3 + 2] as number
      imageData.data[i * 4] = opts.invert ? 255 - r : r
      imageData.data[i * 4 + 1] = opts.invert ? 255 - g : g
      imageData.data[i * 4 + 2] = opts.invert ? 255 - b : b
      imageData.data[i * 4 + 3] = 255
    }
    ctx.putImageData(imageData, 0, 0)
    return
  }

  // Handle grayscale images
  let minVal = Infinity
  let maxVal = -Infinity
  const pixelCount = rows * cols
  const values = new Float32Array(pixelCount)

  for (let i = 0; i < pixelCount; i++) {
    let rawValue = pixelData[i] as number
    if (pixelRepresentation === 1 && bitsAllocated === 16 && rawValue > 32767) {
      rawValue -= 65536
    }
    const value = rawValue * rescaleSlope + rescaleIntercept
    values[i] = value
    if (value < minVal) minVal = value
    if (value > maxVal) maxVal = value
  }

  const presetDef = WINDOW_PRESETS.find((p) => p.key === opts.preset)
  let wc =
    presetDef?.wc !== undefined
      ? presetDef.wc
      : windowCenter !== undefined && !Number.isNaN(windowCenter)
        ? windowCenter
        : (minVal + maxVal) / 2
  let ww =
    presetDef?.ww !== undefined
      ? presetDef.ww
      : windowWidth !== undefined && !Number.isNaN(windowWidth)
        ? windowWidth
        : maxVal - minVal

  if (ww < 1) ww = 1

  const invert = (photometricInterpretation === 'MONOCHROME1') !== opts.invert

  for (let i = 0; i < pixelCount; i++) {
    let normalized = (values[i] - (wc - ww / 2)) / ww
    normalized = Math.max(0, Math.min(1, normalized))
    if (invert) normalized = 1 - normalized
    const gray = Math.round(normalized * 255)
    imageData.data[i * 4] = gray
    imageData.data[i * 4 + 1] = gray
    imageData.data[i * 4 + 2] = gray
    imageData.data[i * 4 + 3] = 255
  }

  ctx.putImageData(imageData, 0, 0)
}

export function DicomViewer({ study: initialStudy, onClose }: DicomViewerProps) {
  const titleId = useId()
  const dialogRef = useRef<HTMLDialogElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const decodedRef = useRef<{
    dataSet: dicomParser.DataSet
    pixelData: Uint8Array | Uint16Array | Int16Array
  } | null>(null)

  const { data: studyDetail, isLoading } = useImagingStudy(initialStudy.id)
  const study = studyDetail?.study ?? initialStudy

  const hasImages = study.instance_count > 0 && study.files_present !== false
  const hasReport = !!study.pdf_report_path && study.report_present !== false
  const filesGone = study.files_present === false && study.instance_count > 0
  const hasReportText = Boolean(
    study.report_summary || study.report_impression || study.report_findings,
  )

  const [selectedSeries, setSelectedSeries] = useState<ImagingSeries | null>(null)
  const [currentInstanceIndex, setCurrentInstanceIndex] = useState(0)
  const [windowPreset, setWindowPreset] = useState<WindowPresetKey>('auto')
  const [invert, setInvert] = useState(false)
  const [mobilePane, setMobilePane] = useState<'images' | 'report'>(hasImages ? 'images' : 'report')
  const [showPdfInline, setShowPdfInline] = useState(false)
  const [imageLoading, setImageLoading] = useState(false)
  const [imageError, setImageError] = useState<string | null>(null)

  // Open as native modal <dialog>, handle close event, and attach Safari light-dismiss fallback.
  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (!dialog.open) dialog.showModal()

    const handleClose = () => {
      dialog.returnValue = ''
      onClose()
    }
    dialog.addEventListener('close', handleClose)

    // Progressive fallback where <dialog closedby="any"> isn't supported (Safari).
    let cleanupOutside: (() => void) | undefined
    if (!('closedBy' in HTMLDialogElement.prototype)) {
      const outside = (e: PointerEvent) => {
        const r = dialog.getBoundingClientRect()
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
      }
      let pressedOutside = false
      const onDown = (e: PointerEvent) => { pressedOutside = outside(e) }
      const onUp = (e: PointerEvent) => { if (pressedOutside && outside(e)) dialog.close() }
      dialog.addEventListener('pointerdown', onDown)
      dialog.addEventListener('pointerup', onUp)
      cleanupOutside = () => {
        dialog.removeEventListener('pointerdown', onDown)
        dialog.removeEventListener('pointerup', onUp)
      }
    }

    return () => {
      dialog.removeEventListener('close', handleClose)
      cleanupOutside?.()
      if (dialog.open) dialog.close()
    }
  }, [onClose])

  // Select first series by default when images exist
  useEffect(() => {
    if (hasImages && studyDetail?.series && studyDetail.series.length > 0 && !selectedSeries) {
      setSelectedSeries(studyDetail.series[0])
      setCurrentInstanceIndex(0)
    }
  }, [hasImages, studyDetail, selectedSeries])

  const { data: instancesData, isLoading: instancesLoading } = useSeriesInstances(
    hasImages ? study.id : 0,
    hasImages ? selectedSeries?.id || 0 : 0,
  )

  const instances = instancesData?.instances || []
  const currentInstance = instances[currentInstanceIndex]

  // Load and decode DICOM slice
  useEffect(() => {
    if (!hasImages || !currentInstance || !selectedSeries || !canvasRef.current) return

    let cancelled = false
    decodedRef.current = null

    async function loadImage() {
      setImageLoading(true)
      setImageError(null)

      try {
        const imageUrl = getDicomFileUrl(study.id, selectedSeries!.id, currentInstance.filename)
        const response = await fetch(imageUrl, { credentials: 'include' })
        if (!response.ok) {
          throw new Error(`Failed to fetch slice (${response.status})`)
        }

        const arrayBuffer = await response.arrayBuffer()
        if (cancelled) return

        const byteArray = new Uint8Array(arrayBuffer)
        const dataSet = dicomParser.parseDicom(byteArray)

        const pixelDataElement = dataSet.elements.x7fe00010
        if (!pixelDataElement) {
          throw new Error('No pixel data found in DICOM file')
        }

        const bitsAllocated = dataSet.uint16('x00280100') || 8
        let pixelData: Uint8Array | Uint16Array | Int16Array

        if (bitsAllocated === 8) {
          pixelData = new Uint8Array(arrayBuffer, pixelDataElement.dataOffset, pixelDataElement.length)
        } else if (bitsAllocated === 16) {
          const pixelRepresentation = dataSet.uint16('x00280103') || 0
          pixelData =
            pixelRepresentation === 0
              ? new Uint16Array(arrayBuffer, pixelDataElement.dataOffset, pixelDataElement.length / 2)
              : new Int16Array(arrayBuffer, pixelDataElement.dataOffset, pixelDataElement.length / 2)
        } else {
          throw new Error(`Unsupported bits allocated: ${bitsAllocated}`)
        }

        if (cancelled || !canvasRef.current) return
        decodedRef.current = { dataSet, pixelData }
        renderDicomToCanvas(canvasRef.current, dataSet, pixelData, {
          preset: windowPreset,
          invert,
        })
      } catch (error) {
        if (!cancelled) {
          setImageError(error instanceof Error ? error.message : 'Failed to load image')
        }
      } finally {
        if (!cancelled) {
          setImageLoading(false)
        }
      }
    }

    loadImage()
    return () => { cancelled = true }
  }, [hasImages, currentInstance, selectedSeries, study.id, windowPreset, invert])

  // Re-render current slice immediately when preset/invert changes without refetching
  useEffect(() => {
    if (!decodedRef.current || !canvasRef.current) return
    try {
      renderDicomToCanvas(canvasRef.current, decodedRef.current.dataSet, decodedRef.current.pixelData, {
        preset: windowPreset,
        invert,
      })
    } catch {
      // ignore re-render errors
    }
  }, [windowPreset, invert])

  // Arrow-key slice navigation (Esc is handled natively by <dialog>)
  useEffect(() => {
    if (!hasImages || instances.length <= 1) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') {
        e.preventDefault()
        setCurrentInstanceIndex((prev) => Math.max(0, prev - 1))
      } else if (e.key === 'ArrowDown' || e.key === 'ArrowRight') {
        e.preventDefault()
        setCurrentInstanceIndex((prev) => Math.min(instances.length - 1, prev + 1))
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [hasImages, instances.length])

  const handleWheel = useCallback(
    (e: React.WheelEvent) => {
      if (instances.length <= 1) return
      e.preventDefault()
      if (e.deltaY > 0) {
        setCurrentInstanceIndex((prev) => Math.min(instances.length - 1, prev + 1))
      } else {
        setCurrentInstanceIndex((prev) => Math.max(0, prev - 1))
      }
    },
    [instances.length],
  )

  const studyTitle =
    study.body_part || STUDY_TYPE_LABELS[study.study_type] || 'Imaging study'
  const dateLabel = study.study_date
    ? formatDay(study.study_date, { day: 'numeric', month: 'short', year: 'numeric' })
    : 'Unknown date'

  const seriesList = studyDetail?.series ?? []

  // Report-only / archived study view uses a crisp readable dialog; DICOM study uses full-bleed dark viewport.
  const isImageViewer = hasImages

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      {...({ closedby: 'any' } as Record<string, string>)}
      className={
        isImageViewer
          ? 'm-auto p-0 bg-black text-white w-[min(100dvw,100%)] h-[min(100dvh,100%)] max-w-none max-h-none border-0 [&[open]]:flex flex-col backdrop:bg-black/80'
          : 'm-auto p-0 bg-white dark:bg-black text-neutral-900 dark:text-white w-[min(94dvw,48rem)] max-h-[88dvh] rounded-2xl border border-neutral-200 dark:border-neutral-800 [&[open]]:flex flex-col overflow-hidden backdrop:bg-black/60'
      }
    >
      {/* Header */}
      <div
        className={`shrink-0 flex items-center justify-between gap-3 px-4 sm:px-5 py-3.5 border-b ${
          isImageViewer
            ? 'bg-neutral-950 border-neutral-800'
            : 'bg-white dark:bg-black border-neutral-200 dark:border-neutral-800'
        }`}
      >
        <div className="min-w-0">
          <div className="flex items-baseline gap-2 flex-wrap">
            <span
              className={`text-[10px] font-semibold uppercase tracking-[0.14em] ${
                isImageViewer ? 'text-neutral-400' : 'text-neutral-500 dark:text-neutral-400'
              }`}
            >
              {STUDY_TYPE_LABELS[study.study_type]}
            </span>
            <span aria-hidden="true" className={isImageViewer ? 'text-neutral-700' : 'text-neutral-300 dark:text-neutral-700'}>·</span>
            <span
              className={`text-xs tabular-nums ${
                isImageViewer ? 'text-neutral-400' : 'text-neutral-500 dark:text-neutral-400'
              }`}
            >
              {dateLabel}
            </span>
            {study.facility_name && (
              <>
                <span aria-hidden="true" className={isImageViewer ? 'text-neutral-700' : 'text-neutral-300 dark:text-neutral-700'}>·</span>
                <span
                  className={`text-xs truncate ${
                    isImageViewer ? 'text-neutral-400' : 'text-neutral-500 dark:text-neutral-400'
                  }`}
                >
                  {study.facility_name}
                </span>
              </>
            )}
          </div>
          <h2
            id={titleId}
            className={`mt-0.5 text-base font-semibold truncate ${
              isImageViewer ? 'text-white' : 'text-neutral-900 dark:text-white'
            }`}
          >
            {studyTitle}
          </h2>
        </div>

        <div className="shrink-0 flex items-center gap-2">
          {hasReport && (
            <a
              href={getReportPdfUrl(study.id)}
              target="_blank"
              rel="noopener noreferrer"
              className={`px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.14em] border transition-colors ${
                isImageViewer
                  ? 'border-neutral-700 text-neutral-200 hover:border-white hover:text-white'
                  : 'border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white'
              }`}
            >
              Open PDF
            </a>
          )}
          <button
            type="button"
            autoFocus
            onClick={() => dialogRef.current?.close()}
            aria-label="Close study viewer"
            className={`px-3 py-1.5 rounded-full text-[10px] uppercase tracking-[0.14em] border transition-colors ${
              isImageViewer
                ? 'border-neutral-700 text-neutral-300 hover:border-white hover:text-white'
                : 'border-neutral-200 dark:border-neutral-800 text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white'
            }`}
          >
            Close
          </button>
        </div>
      </div>

      {/* Body */}
      {isImageViewer ? (
        <>
          {/* Mobile pane toggle when both images and report exist */}
          {(hasReportText || hasReport) && (
            <div className="lg:hidden shrink-0 flex gap-1.5 px-4 py-2 bg-neutral-950 border-b border-neutral-800">
              {(['images', 'report'] as const).map((pane) => (
                <button
                  key={pane}
                  type="button"
                  onClick={() => setMobilePane(pane)}
                  className={`px-3 py-1 rounded-full text-[10px] uppercase tracking-[0.14em] border transition-colors ${
                    mobilePane === pane
                      ? 'bg-white text-black border-white font-semibold'
                      : 'border-neutral-700 text-neutral-400 hover:text-white'
                  }`}
                >
                  {pane === 'images' ? 'Images' : 'Report'}
                </button>
              ))}
            </div>
          )}

          {/* Mobile horizontal series strip */}
          {seriesList.length > 1 && mobilePane === 'images' && (
            <div className="lg:hidden shrink-0 flex gap-1.5 overflow-x-auto px-4 py-2 bg-neutral-950 border-b border-neutral-800">
              {seriesList.map((series) => (
                <button
                  key={series.id}
                  type="button"
                  onClick={() => {
                    setSelectedSeries(series)
                    setCurrentInstanceIndex(0)
                  }}
                  className={`shrink-0 px-2.5 py-1 rounded-full text-[10px] uppercase tracking-[0.12em] border transition-colors ${
                    selectedSeries?.id === series.id
                      ? 'bg-white text-black border-white font-semibold'
                      : 'border-neutral-700 text-neutral-400 hover:text-white'
                  }`}
                >
                  {series.series_description || `Series ${series.series_number || series.id}`} · {series.instance_count}
                </button>
              ))}
            </div>
          )}

          <div className="flex-1 min-h-0 flex overflow-hidden">
            {/* Desktop series sidebar */}
            {seriesList.length > 1 && (
              <div className="hidden lg:block w-56 shrink-0 bg-neutral-950 border-r border-neutral-800 overflow-y-auto p-3">
                <h3 className="text-[10px] font-semibold text-neutral-500 uppercase tracking-[0.16em] mb-2 px-2">
                  Series ({seriesList.length})
                </h3>
                <div className="space-y-1">
                  {seriesList.map((series) => (
                    <button
                      key={series.id}
                      type="button"
                      onClick={() => {
                        setSelectedSeries(series)
                        setCurrentInstanceIndex(0)
                      }}
                      className={`w-full text-left px-2.5 py-2 rounded-lg border transition-colors ${
                        selectedSeries?.id === series.id
                          ? 'bg-white text-black border-white'
                          : 'border-transparent text-neutral-300 hover:bg-neutral-900 hover:border-neutral-800'
                      }`}
                    >
                      <div className="font-medium text-xs truncate">
                        {series.series_description || `Series ${series.series_number || series.id}`}
                      </div>
                      <div className="text-[10px] tabular-nums opacity-70">
                        {series.instance_count} slices{series.modality ? ` · ${series.modality}` : ''}
                      </div>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* Main DICOM canvas pane */}
            <div
              className={`flex-1 min-w-0 min-h-0 flex-col bg-black ${
                mobilePane === 'images' ? 'flex' : 'hidden lg:flex'
              }`}
            >
              {/* Window/level toolbar */}
              <div className="shrink-0 flex items-center justify-between gap-2 flex-wrap px-4 py-2 bg-neutral-950/90 border-b border-neutral-800">
                <div className="flex items-center gap-1 flex-wrap">
                  <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 mr-1">
                    Window
                  </span>
                  {WINDOW_PRESETS.map((p) => (
                    <button
                      key={p.key}
                      type="button"
                      onClick={() => setWindowPreset(p.key)}
                      className={`px-2 py-0.5 rounded-full text-[10px] uppercase tracking-[0.12em] border transition-colors ${
                        windowPreset === p.key
                          ? 'bg-white text-black border-white font-semibold'
                          : 'border-neutral-800 text-neutral-400 hover:border-neutral-600 hover:text-white'
                      }`}
                    >
                      {p.label}
                    </button>
                  ))}
                </div>
                <button
                  type="button"
                  onClick={() => setInvert((v) => !v)}
                  aria-pressed={invert}
                  className={`px-2.5 py-0.5 rounded-full text-[10px] uppercase tracking-[0.12em] border transition-colors ${
                    invert
                      ? 'bg-white text-black border-white font-semibold'
                      : 'border-neutral-800 text-neutral-400 hover:border-neutral-600 hover:text-white'
                  }`}
                >
                  Invert
                </button>
              </div>

              {/* Canvas viewport */}
              <div
                className="flex-1 min-h-0 flex items-center justify-center overflow-hidden relative p-2"
                onWheel={handleWheel}
              >
                {isLoading || instancesLoading || !selectedSeries ? (
                  <LoadingSpinner size="lg" />
                ) : instances.length === 0 ? (
                  <div className="text-neutral-400 text-center text-sm px-4">
                    No DICOM slices available in this series.
                  </div>
                ) : (
                  <>
                    <canvas
                      ref={canvasRef}
                      className="block max-w-full max-h-full object-contain"
                      style={{ imageRendering: 'pixelated' }}
                    />

                    {imageLoading && (
                      <div className="absolute inset-0 flex items-center justify-center bg-black/50">
                        <LoadingSpinner size="lg" />
                      </div>
                    )}

                    {imageError && (
                      <div className="absolute inset-0 flex items-center justify-center bg-black/85">
                        <div className="text-center p-6 max-w-sm">
                          <p className="text-sm text-red-400 mb-3">{imageError}</p>
                          {currentInstance && (
                            <a
                              href={getDicomFileUrl(study.id, selectedSeries.id, currentInstance.filename)}
                              download
                              className="inline-block px-3 py-1.5 rounded-full border border-neutral-600 text-xs text-neutral-200 hover:border-white hover:text-white"
                            >
                              Download DICOM file
                            </a>
                          )}
                        </div>
                      </div>
                    )}

                    <div className="absolute bottom-3 left-1/2 -translate-x-1/2 bg-black/80 border border-neutral-800 text-white px-3 py-1 rounded-full text-xs tabular-nums">
                      {currentInstanceIndex + 1} / {instances.length}
                    </div>
                  </>
                )}
              </div>

              {/* Slice scrubber */}
              {instances.length > 1 && (
                <div className="shrink-0 px-4 py-2.5 bg-neutral-950 border-t border-neutral-800 flex items-center gap-3">
                  <button
                    type="button"
                    onClick={() => setCurrentInstanceIndex((p) => Math.max(0, p - 1))}
                    disabled={currentInstanceIndex === 0}
                    className="px-2.5 py-1 rounded-full border border-neutral-700 text-[10px] uppercase tracking-[0.12em] text-neutral-200 hover:border-white disabled:opacity-30"
                  >
                    Prev
                  </button>
                  <input
                    type="range"
                    aria-label="Slice index"
                    min={0}
                    max={instances.length - 1}
                    value={currentInstanceIndex}
                    onChange={(e) => setCurrentInstanceIndex(parseInt(e.target.value, 10))}
                    className="flex-1 h-1.5 accent-white cursor-pointer"
                  />
                  <button
                    type="button"
                    onClick={() => setCurrentInstanceIndex((p) => Math.min(instances.length - 1, p + 1))}
                    disabled={currentInstanceIndex === instances.length - 1}
                    className="px-2.5 py-1 rounded-full border border-neutral-700 text-[10px] uppercase tracking-[0.12em] text-neutral-200 hover:border-white disabled:opacity-30"
                  >
                    Next
                  </button>
                </div>
              )}
            </div>

            {/* Report panel (desktop sidebar or mobile Report tab) */}
            {(hasReportText || hasReport) && (
              <div
                className={`w-full lg:w-96 shrink-0 bg-neutral-950 lg:border-l border-neutral-800 overflow-y-auto p-4 sm:p-5 space-y-5 ${
                  mobilePane === 'report' ? 'block' : 'hidden lg:block'
                }`}
              >
                <div className="flex items-baseline justify-between gap-2">
                  <h3 className="text-[10px] font-semibold uppercase tracking-[0.18em] text-neutral-400">
                    Radiology Report
                  </h3>
                </div>

                {study.report_summary && !study.report_impression && !study.report_findings && (
                  <div>
                    <h4 className="text-[10px] font-semibold text-neutral-500 uppercase tracking-[0.14em] mb-1.5">
                      Summary
                    </h4>
                    <p className="prose-body !max-w-none text-neutral-200 text-[15px] whitespace-pre-wrap">
                      {study.report_summary}
                    </p>
                  </div>
                )}

                {study.report_impression && (
                  <div>
                    <h4 className="text-[10px] font-semibold text-neutral-500 uppercase tracking-[0.14em] mb-1.5">
                      Impression
                    </h4>
                    <p className="prose-body !max-w-none text-neutral-100 text-[15px] whitespace-pre-wrap">
                      {study.report_impression}
                    </p>
                  </div>
                )}

                {study.report_findings && (
                  <div>
                    <h4 className="text-[10px] font-semibold text-neutral-500 uppercase tracking-[0.14em] mb-1.5">
                      Findings
                    </h4>
                    <p className="prose-body !max-w-none text-neutral-300 text-[15px] whitespace-pre-wrap">
                      {study.report_findings}
                    </p>
                  </div>
                )}

                {!hasReportText && hasReport && (
                  <p className="text-xs text-neutral-400">
                    Structured text wasn&rsquo;t extracted from this report. Use Open PDF above to view the original document.
                  </p>
                )}
              </div>
            )}
          </div>

          {/* Footer shortcuts */}
          <div className="hidden sm:flex shrink-0 px-4 py-2 bg-neutral-950 border-t border-neutral-800 text-[10px] uppercase tracking-[0.12em] text-neutral-500 gap-5">
            <span>Esc · Close</span>
            <span>↑ / ↓ or Scroll · Navigate slices</span>
          </div>
        </>
      ) : (
        /* Report-only or archived-images study view */
        <div className="flex-1 min-h-0 overflow-y-auto p-4 sm:p-6 space-y-5">
          {filesGone && (
            <div className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 px-3.5 py-2.5 text-xs text-neutral-600 dark:text-neutral-400">
              The raw DICOM files ({formatBytes(study.storage_size_bytes ?? 0)} across{' '}
              {study.instance_count.toLocaleString()} slices) are no longer stored on disk.
              The study metadata and radiology report remain on file.
            </div>
          )}

          {study.description && (
            <div>
              <h3 className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1">
                Study description
              </h3>
              <p className="prose-body !max-w-none text-[15px] text-neutral-800 dark:text-neutral-200">
                {study.description}
              </p>
            </div>
          )}

          {study.report_impression && (
            <div>
              <h3 className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1.5">
                Impression
              </h3>
              <p className="prose-body !max-w-none text-[15px] text-neutral-900 dark:text-neutral-100 whitespace-pre-wrap">
                {study.report_impression}
              </p>
            </div>
          )}

          {study.report_findings && (
            <div>
              <h3 className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1.5">
                Findings
              </h3>
              <p className="prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300 whitespace-pre-wrap">
                {study.report_findings}
              </p>
            </div>
          )}

          {study.report_summary && !study.report_impression && !study.report_findings && (
            <div>
              <h3 className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-1.5">
                Summary
              </h3>
              <p className="prose-body !max-w-none text-[15px] text-neutral-700 dark:text-neutral-300 whitespace-pre-wrap">
                {study.report_summary}
              </p>
            </div>
          )}

          {hasReport && (
            <div className="pt-2 border-t border-neutral-100 dark:border-neutral-800 space-y-3">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500">
                  Original PDF report
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setShowPdfInline((v) => !v)}
                    className="px-3 py-1 rounded-full border border-neutral-200 dark:border-neutral-800 text-[10px] uppercase tracking-[0.12em] text-neutral-600 dark:text-neutral-300 hover:border-neutral-900 dark:hover:border-white"
                  >
                    {showPdfInline ? 'Hide PDF preview' : 'Preview PDF inline'}
                  </button>
                  <a
                    href={getReportPdfUrl(study.id)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="px-3 py-1 rounded-full bg-neutral-900 dark:bg-white text-white dark:text-black text-[10px] uppercase tracking-[0.12em] font-semibold hover:opacity-80"
                  >
                    Open in new tab
                  </a>
                </div>
              </div>
              {showPdfInline && (
                <iframe
                  src={getReportPdfUrl(study.id)}
                  title={`${studyTitle} PDF report`}
                  className="block w-full h-[60dvh] rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950"
                />
              )}
            </div>
          )}

          {seriesList.length > 0 && (
            <div className="pt-2 border-t border-neutral-100 dark:border-neutral-800">
              <h3 className="text-[10px] font-semibold uppercase tracking-[0.14em] text-neutral-400 dark:text-neutral-500 mb-2">
                Recorded series ({seriesList.length})
              </h3>
              <ul className="divide-y divide-neutral-100 dark:divide-neutral-800 text-xs">
                {seriesList.map((s) => (
                  <li key={s.id} className="py-1.5 flex items-baseline justify-between gap-3">
                    <span className="text-neutral-700 dark:text-neutral-300">
                      {s.series_description || `Series ${s.series_number || s.id}`}
                    </span>
                    <span className="tabular-nums text-neutral-400 dark:text-neutral-500 shrink-0">
                      {s.instance_count} slices{s.modality ? ` · ${s.modality}` : ''}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {!hasReportText && !hasReport && !study.description && seriesList.length === 0 && !isLoading && (
            <p className="text-sm text-neutral-500 dark:text-neutral-400">
              No report text or DICOM images are attached to this study record.
            </p>
          )}
        </div>
      )}
    </dialog>
  )
}
