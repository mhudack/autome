import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'

const API_BASE = '/api'

async function fetchJson<T>(url: string): Promise<T> {
  const response = await fetch(url, { credentials: 'include' })
  if (!response.ok) {
    throw new Error(`API error: ${response.status}`)
  }
  return response.json()
}

export type StudyType = 'ct' | 'mri' | 'xray'

export interface ImagingStudy {
  id: number
  study_type: StudyType
  study_date: string | null
  body_part: string | null
  facility_name: string | null
  description: string | null
  series_count: number
  instance_count: number
  storage_path: string | null
  storage_size_bytes: number | null
  pdf_report_path: string | null
  report_summary: string | null
  report_findings: string | null
  report_impression: string | null
  created_at: string | null
  /** Whether the bytes are still on disk. The row outlives the files. */
  files_present?: boolean
  report_present?: boolean
}

export interface ImagingSeries {
  id: number
  study_id: number
  series_uid: string | null
  series_number: number | null
  series_description: string | null
  modality: string | null
  instance_count: number
  storage_path: string | null
}

export interface ImagingInstance {
  filename: string
  size_bytes: number
}

export interface ImagingSummary {
  total_studies: number
  ct_count: number
  mri_count: number
  xray_count: number
  total_size_bytes: number
  last_study_date: string | null
}

export interface ImagingUploadResult {
  study_id: number
  study_type: string
  study_date: string | null
  body_part: string | null
  series_count: number
  instance_count: number
  has_report: boolean
}

export function useImagingStudies(studyType?: StudyType) {
  return useQuery({
    queryKey: ['imaging-studies', studyType],
    queryFn: () => {
      const url = studyType
        ? `${API_BASE}/imaging/studies?study_type=${studyType}`
        : `${API_BASE}/imaging/studies`
      return fetchJson<{ studies: ImagingStudy[]; total: number }>(url)
    },
  })
}

export function useImagingStudy(studyId: number | null) {
  return useQuery({
    queryKey: ['imaging-study', studyId],
    queryFn: () =>
      fetchJson<{ study: ImagingStudy; series: ImagingSeries[] }>(
        `${API_BASE}/imaging/studies/${studyId}`
      ),
    enabled: studyId !== null,
  })
}

export function useImagingSummary() {
  return useQuery({
    queryKey: ['imaging-summary'],
    queryFn: () => fetchJson<ImagingSummary>(`${API_BASE}/imaging/summary`),
  })
}

export function useSeriesInstances(studyId: number, seriesId: number) {
  return useQuery({
    queryKey: ['imaging-instances', studyId, seriesId],
    queryFn: () =>
      fetchJson<{ instances: ImagingInstance[]; total: number }>(
        `${API_BASE}/imaging/studies/${studyId}/series/${seriesId}/instances`
      ),
    enabled: studyId > 0 && seriesId > 0,
  })
}

export function useDeleteImagingStudy() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (studyId: number) => {
      const response = await fetch(`${API_BASE}/imaging/studies/${studyId}`, {
        method: 'DELETE',
        credentials: 'include',
      })
      if (!response.ok) {
        throw new Error(`API error: ${response.status}`)
      }
      return response.json()
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['imaging-studies'] })
      queryClient.invalidateQueries({ queryKey: ['imaging-summary'] })
    },
  })
}

export function useUploadImaging() {
  const queryClient = useQueryClient()

  return useMutation({
    meta: { event: 'imaging_uploaded' },
    mutationFn: async ({
      file,
      studyType,
      onProgress,
    }: {
      file: File
      studyType?: StudyType
      onProgress?: (progress: number) => void
    }) => {
      const formData = new FormData()
      formData.append('file', file)

      let url = `${API_BASE}/upload/imaging`
      if (studyType) {
        url += `?study_type=${studyType}`
      }

      // Use XMLHttpRequest for progress tracking
      return new Promise<ImagingUploadResult>((resolve, reject) => {
        const xhr = new XMLHttpRequest()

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
              const error = JSON.parse(xhr.responseText)
              reject(new Error(error.detail || `Upload failed: ${xhr.status}`))
            } catch {
              reject(new Error(`Upload failed: ${xhr.status}`))
            }
          }
        })

        xhr.addEventListener('error', () => {
          reject(new Error('Network error'))
        })

        xhr.open('POST', url)
        xhr.send(formData)
      })
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['imaging-studies'] })
      queryClient.invalidateQueries({ queryKey: ['imaging-summary'] })
    },
  })
}

// Helper to get DICOM file URL
export function getDicomFileUrl(studyId: number, seriesId: number, filename: string): string {
  return `${API_BASE}/imaging/studies/${studyId}/dicom/${seriesId}/${filename}`
}

// Helper to get report PDF URL
export function getReportPdfUrl(studyId: number): string {
  return `${API_BASE}/imaging/studies/${studyId}/report`
}

// Format bytes to human-readable string
export function formatBytes(bytes: number): string {
  if (bytes === 0) return '0 B'
  const k = 1024
  const sizes = ['B', 'KB', 'MB', 'GB']
  const i = Math.floor(Math.log(bytes) / Math.log(k))
  return `${parseFloat((bytes / Math.pow(k, i)).toFixed(1))} ${sizes[i]}`
}
