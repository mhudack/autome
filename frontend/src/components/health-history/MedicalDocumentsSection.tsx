import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { EmptyState } from '../common/EmptyState'
import { formatDay } from '../../lib/datetime'
import { Module, ROW_LIST_CLS, ROW_CLS, TYPE_TAG_CLS } from './shared'

interface MedicalDocument {
  id: number
  doc_date: string | null
  title: string
  category: string
  source: string | null
  body: string | null
  has_pdf: boolean
  created_at: string
}

const DOC_CATEGORY_LABELS: Record<string, string> = {
  note: 'Note',
  letter: 'Letter',
  report: 'Report',
  referral: 'Referral',
  result: 'Result',
}


export function MedicalDocumentsSection() {
  const queryClient = useQueryClient()
  const [expandedId, setExpandedId] = useState<number | null>(null)

  const { data, isLoading } = useQuery({
    queryKey: ['medical-documents'],
    queryFn: async (): Promise<{ documents: MedicalDocument[] }> => {
      const r = await fetch('/api/medical-documents', { credentials: 'include' })
      if (!r.ok) throw new Error(`documents ${r.status}`)
      return r.json()
    },
  })

  const deleteDoc = useMutation({
    mutationFn: async (id: number) => {
      const r = await fetch(`/api/medical-documents/${id}`, {
        method: 'DELETE',
        credentials: 'include',
      })
      if (!r.ok) throw new Error(`delete ${r.status}`)
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['medical-documents'] }),
  })

  const docs = data?.documents ?? []

  return (
    <Module
      title="Documents"
      description="Clinical letters, reports and notes. Add them by asking Claude — a letter handed over in a conversation is transcribed, analyzed against your data, and stored here."
    >

      {deleteDoc.isError && (
        <p className="mb-2 text-xs text-red-600 dark:text-red-400">
          Delete failed: {(deleteDoc.error as Error).message}
        </p>
      )}
      {isLoading ? (
        <p className="text-neutral-500">Loading...</p>
      ) : docs.length === 0 ? (
        <EmptyState bare title="No documents yet" />
      ) : (
        <div className={ROW_LIST_CLS}>
          {docs.map((doc) => {
            const expanded = expandedId === doc.id
            return (
              <div key={doc.id} className={ROW_CLS}>
                <div className="flex items-start justify-between gap-2 w-full">
                  <button
                    onClick={() => setExpandedId(expanded ? null : doc.id)}
                    className="flex-1 min-w-0 text-left"
                  >
                    <div className="flex items-center gap-2 mb-1 flex-wrap">
                      <span className={TYPE_TAG_CLS}>
                        {DOC_CATEGORY_LABELS[doc.category] ?? doc.category}
                      </span>
                      {doc.doc_date && (
                        <span className="text-[10px] tabular-nums text-neutral-400 dark:text-neutral-500">
                          {formatDay(doc.doc_date)}
                        </span>
                      )}
                      {doc.has_pdf && (
                        <span className={TYPE_TAG_CLS}>PDF</span>
                      )}
                    </div>
                    <h4 className="font-medium text-neutral-900 dark:text-white">{doc.title}</h4>
                    {doc.source && (
                      <p className="text-xs text-neutral-500 dark:text-neutral-400 mt-0.5">{doc.source}</p>
                    )}
                    {doc.body && (
                      <p
                        className={`prose-body text-[15px] text-neutral-600 dark:text-neutral-400 whitespace-pre-wrap mt-2 ${
                          expanded ? '' : 'line-clamp-3'
                        }`}
                      >
                        {doc.body}
                      </p>
                    )}
                    {doc.body && doc.body.length > 200 && (
                      <span className="text-xs text-neutral-400 underline decoration-dotted underline-offset-2">
                        {expanded ? 'Show less' : 'Show more'}
                      </span>
                    )}
                  </button>
                  <div className="flex flex-col items-end gap-2 shrink-0">
                    {doc.has_pdf && (
                      <a
                        href={`/api/medical-documents/${doc.id}/file`}
                        target="_blank"
                        rel="noreferrer"
                        className="text-xs text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white underline underline-offset-2"
                      >
                        Open PDF
                      </a>
                    )}
                    <button
                      onClick={() => {
                        if (window.confirm(`Delete "${doc.title}"?`)) deleteDoc.mutate(doc.id)
                      }}
                      className="p-1 text-neutral-400 hover:text-red-500 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity"
                      title="Delete document"
                    >
                      <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                      </svg>
                    </button>
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}
    </Module>
  )
}
