import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'

const API_BASE = '/api/progress-photos'

export interface ProgressPhoto {
  id: number
  photo_date: string
  estimated_bf_pct: number | null
  claude_analysis: string | null
  created_at: string
}

interface TrendPoint {
  date: string
  value: number
}

interface TrendData {
  data: TrendPoint[]
}

export function useProgressPhotos() {
  return useQuery({
    queryKey: ['progress-photos'],
    queryFn: () => api.get<ProgressPhoto[]>(API_BASE),
  })
}

export function useProgressPhotoTrend() {
  return useQuery({
    queryKey: ['progress-photos', 'trend'],
    queryFn: () => api.get<TrendData>(`${API_BASE}/trend`),
  })
}

export function useUploadProgressPhoto() {
  const queryClient = useQueryClient()
  return useMutation({
    meta: { event: 'progress_photo_uploaded' },
    mutationFn: async ({ file, photoDate }: { file: File; photoDate: string }) => {
      const formData = new FormData()
      formData.append('file', file)
      formData.append('photo_date', photoDate)
      return api.post<ProgressPhoto>(API_BASE + '/upload', formData)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['progress-photos'] })
    },
  })
}

export function useDeleteProgressPhoto() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => api.delete(`${API_BASE}/${id}`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['progress-photos'] })
    },
  })
}
