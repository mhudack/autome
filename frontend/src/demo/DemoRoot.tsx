import { lazy, Suspense, useEffect } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter, Link, Route, Routes, useLocation } from 'react-router-dom'
import { ThemeProvider } from '../contexts/ThemeContext'
import { DemoLayout } from './DemoLayout'
import { useDemoProfile } from './api'
import { demoPageview, demoTrack } from './analytics'
import { Loading } from './kit'
import DemoOverview from './pages/DemoOverview'

// Overview is eager (entry screen); secondary demo tabs load on demand so
// /demo doesn't download safeMarkdown and LabTrendChart before first paint.
const DemoLabs = lazy(() => import('./pages/DemoLabs'))
const DemoGenome = lazy(() => import('./pages/DemoGenome'))
const DemoAnswers = lazy(() => import('./pages/DemoAnswers'))
const DemoTraining = lazy(() => import('./pages/DemoTraining'))
const DemoJournal = lazy(() => import('./pages/DemoJournal'))

/**
 * The public demo's whole app (HUD-30), mounted by main.tsx instead of the
 * real one when the page loads at /demo on the web.
 *
 * Its own QueryClient and router, and none of the real app's providers: no
 * AuthProvider (so no sign-in check and no identify()), no setup checklist,
 * no chat, no widget or HealthKit sync, no push. Nothing here writes browser
 * storage, and analytics keeps its ids in memory on demo pages
 * (lib/analytics demoPersistence). Every request goes through demoFetch's
 * guard.
 */

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: Infinity, retry: 1, refetchOnWindowFocus: false } },
})

function NotInDemo() {
  return (
    <div className="bg-white dark:bg-black rounded-2xl border border-neutral-200 dark:border-neutral-800 p-6">
      <div className="text-sm font-semibold">Not in the demo.</div>
      <Link to="/demo" className="mt-3 inline-block text-xs underline decoration-dotted underline-offset-2 hover:decoration-solid">
        Dashboard
      </Link>
    </div>
  )
}

function Screens() {
  const { pathname } = useLocation()
  const { data: profile } = useDemoProfile()

  useEffect(() => { demoPageview(pathname) }, [pathname])

  return (
    <DemoLayout name={profile?.display_name ?? null} firstName={profile?.first_name ?? null}>
      <Suspense fallback={<Loading />}>
        <Routes>
          <Route path="/demo" element={<DemoOverview />} />
          <Route path="/demo/labs" element={<DemoLabs />} />
          <Route path="/demo/genome" element={<DemoGenome />} />
          <Route path="/demo/answers" element={<DemoAnswers />} />
          <Route path="/demo/training" element={<DemoTraining />} />
          <Route path="/demo/journal" element={<DemoJournal />} />
          <Route path="*" element={<NotInDemo />} />
        </Routes>
      </Suspense>
    </DemoLayout>
  )
}

export default function DemoRoot() {
  useEffect(() => {
    demoTrack('demo_opened')
    const prev = document.title
    document.title = 'Demo · Autome'
    // Sample data isn't a page to index (D-15).
    const meta = document.createElement('meta')
    meta.name = 'robots'
    meta.content = 'noindex'
    document.head.appendChild(meta)
    return () => { document.title = prev; meta.remove() }
  }, [])

  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <ThemeProvider>
          <Screens />
        </ThemeProvider>
      </BrowserRouter>
    </QueryClientProvider>
  )
}
