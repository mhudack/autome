import { lazy, Suspense } from 'react'
import { usePageProperties } from '../../hooks/useWiki'

// Defer the ~47 KB Collection table/ledger module until a page actually belongs
// to a collection or defines one, keeping ordinary pages and daily notes lean.
const LazyPageFields = lazy(() =>
  import('./Collection').then((m) => ({ default: m.PageFields })),
)
const LazyPageCollection = lazy(() =>
  import('./Collection').then((m) => ({ default: m.PageCollection })),
)

export function PageFields({ title }: { title: string }) {
  const { data } = usePageProperties(title)
  if (!data?.collection) return null
  return (
    <Suspense fallback={null}>
      <LazyPageFields title={title} />
    </Suspense>
  )
}

export function PageCollection({ title }: { title: string }) {
  const { data } = usePageProperties(title)
  if (data?.properties?.view !== 'collection') return null
  return (
    <Suspense fallback={null}>
      <LazyPageCollection title={title} />
    </Suspense>
  )
}
