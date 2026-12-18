/**
 * Every route except the landing page, loaded on demand.
 *
 * The signed-out home (pages/Login) is the only route in the entry bundle:
 * it used to wait on one 2.7 MB script holding every page and every charting,
 * editor, map and genome library, before showing a word. This module — and,
 * inside it, each page — is its own chunk, so the landing page loads what it
 * needs and a page loads what it needs.
 *
 * Pages suspend inside Layout's content area (see Layout), so the header
 * stays put while a page's chunk arrives.
 */
import { lazy, type ReactNode } from 'react'
import { AppQueryProvider } from './components/AppQueryProvider'
import { UploadProvider } from './contexts/UploadContext'
import { FeatureGate } from './hooks/useFeatures'
import { Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { Layout } from './components/layout/Layout'
import { useHabitsEnabled } from './hooks/useHabitsEnabled'
import { ProtectedRoute } from './components/auth/ProtectedRoute'
import { buildCorrelationsRedirect, buildNarrativeRedirect } from './lib/insightsNav'

const Location = lazy(() => import('./pages/Location').then(m => ({ default: m.Location })))
const Dashboard = lazy(() => import('./pages/Dashboard').then(m => ({ default: m.Dashboard })))
const ClaudeSetup = lazy(() => import('./pages/ClaudeSetup'))
const DNA = lazy(() => import('./pages/DNA').then(m => ({ default: m.DNA })))
const BiologicalAge = lazy(() => import('./pages/BiologicalAge').then(m => ({ default: m.BiologicalAge })))
const VariantDetail = lazy(() => import('./pages/VariantDetail').then(m => ({ default: m.VariantDetail })))
const Search = lazy(() => import('./pages/Search'))
const Oura = lazy(() => import('./pages/Oura').then(m => ({ default: m.Oura })))
const Withings = lazy(() => import('./pages/Withings').then(m => ({ default: m.Withings })))
const AddData = lazy(() => import('./pages/AddData').then(m => ({ default: m.AddData })))
const Settings = lazy(() => import('./pages/Settings').then(m => ({ default: m.Settings })))
const HealthHistory = lazy(() => import('./pages/HealthHistory'))
const Insights = lazy(() => import('./pages/Insights'))
/** /habits while Habits is off in Settings (HUD-435): back to the dashboard. */
function HabitsGate({ children }: { children: ReactNode }) {
  const on = useHabitsEnabled()
  if (on === undefined) return null
  return on ? <>{children}</> : <Navigate to="/" replace />
}

const Habits = lazy(() => import('./pages/Habits'))
const HabitDetail = lazy(() => import('./pages/HabitDetail'))
const Mood = lazy(() => import('./pages/Mood'))
const Workouts = lazy(() => import('./pages/Workouts').then(m => ({ default: m.Workouts })))
const WorkoutLog = lazy(() => import('./pages/WorkoutLog').then(m => ({ default: m.WorkoutLog })))
const Supplements = lazy(() => import('./pages/Supplements'))
const SupplementDetail = lazy(() => import('./pages/SupplementDetail'))
const ClinGen = lazy(() => import('./pages/ClinGen'))
const GeneDetail = lazy(() => import('./pages/GeneDetail'))
const ExerciseDetail = lazy(() => import('./pages/ExerciseDetail'))
const WorkoutDetail = lazy(() => import('./pages/WorkoutDetail'))
const BloodTests = lazy(() => import('./pages/BloodTests').then(m => ({ default: m.BloodTests })))
const Imaging = lazy(() => import('./pages/ImagingPanel').then(m => ({ default: m.Imaging })))
const Food = lazy(() => import('./pages/Food'))
// HUD-140. Off by default; the page redirects home while it's off.
const Glp1 = lazy(() => import('./pages/Glp1'))
const Gratitude = lazy(() => import('./pages/Gratitude'))
const Recommendations = lazy(() => import('./pages/Recommendations'))
// HUD-416. Unlinked: a browser new-tab page, full screen, no Layout.
const NewTab = lazy(() => import('./pages/NewTab'))
const Books = lazy(() => import('./pages/Books'))
const Wallets = lazy(() => import('./pages/Wallets'))
const Jobs = lazy(() => import('./pages/Jobs'))
const BookmarkletAdd = lazy(() => import('./pages/Links').then(m => ({ default: m.BookmarkletAdd })))
const Wiki = lazy(() => import('./pages/Wiki'))
const GenomeConnectReturn = lazy(() => import('./components/genome/GenomeOrder').then(m => ({ default: m.GenomeConnectReturn })))
const WikiToday = lazy(() => import('./pages/Wiki').then(m => ({ default: m.WikiToday })))
const WikiGraph = lazy(() => import('./pages/WikiGraph'))
const WaitlistAdmin = import.meta.env.VITE_NATIVE_BUILD === '1'
  ? null
  : lazy(() => import('./pages/WaitlistAdmin'))
const CostAdmin = lazy(() => import('./pages/CostAdmin'))
const SupportList = lazy(() => import('./pages/Support').then(m => ({ default: m.SupportList })))
const SupportThread = lazy(() => import('./pages/Support').then(m => ({ default: m.SupportThread })))
const SupportDraftPage = lazy(() => import('./pages/Support').then(m => ({ default: m.SupportDraftPage })))
const SupportInbox = lazy(() => import('./pages/SupportInbox').then(m => ({ default: m.SupportInbox })))
const SupportInboxThread = lazy(() => import('./pages/SupportInbox').then(m => ({ default: m.SupportInboxThread })))
const Actions = lazy(() => import('./pages/Actions').then(m => ({ default: m.Actions })))
const DoctorSummary = lazy(() => import('./pages/DoctorSummary').then(m => ({ default: m.DoctorSummary })))

export default function AppRoutes() {
  return (
    <AppQueryProvider>
    <UploadProvider>
    <Routes>
      {/* Protected routes (public /login, /waitlist, /privacy, /terms live in App.tsx) */}
      <Route element={<ProtectedRoute />}>
        <Route
          path="/"
          element={
            <Layout>
              <Dashboard />
            </Layout>
          }
        />
        <Route
          path="/habits"
          element={
            <Layout>
              <HabitsGate><Habits /></HabitsGate>
            </Layout>
          }
        />
        <Route
          path="/habits/:id"
          element={
            <Layout>
              <HabitsGate><HabitDetail /></HabitsGate>
            </Layout>
          }
        />
        <Route
          path="/mood"
          element={
            <Layout>
              <Mood />
            </Layout>
          }
        />
        <Route
          path="/workouts"
          element={
            <Layout>
              <Workouts />
            </Layout>
          }
        />
        <Route
          path="/workouts/log"
          element={
            <Layout>
              <WorkoutLog />
            </Layout>
          }
        />
        <Route
          path="/workouts/log/:id"
          element={
            <Layout>
              <WorkoutLog />
            </Layout>
          }
        />
        <Route
          path="/supplements"
          element={
            <Layout>
              <Supplements />
            </Layout>
          }
        />
        <Route
          path="/supplements/:id"
          element={
            <Layout>
              <SupplementDetail />
            </Layout>
          }
        />
        <Route
          path="/location"
          element={
            <Layout>
              <FeatureGate flag="mike_only"><Location /></FeatureGate>
            </Layout>
          }
        />
        {/* Screen Time was removed (HUD-231). */}
        <Route path="/screen-time" element={<Navigate to="/" replace />} />
        {/* Legacy route redirect */}
        <Route path="/daily" element={<Navigate to="/habits" replace />} />
        {/* The in-app chat was removed (HUD-136). */}
        <Route path="/chat" element={<Navigate to="/" replace />} />
        {/* Genome Computer sends people back here after ordering or connecting. */}
        <Route
          path="/genome/connect/return"
          element={
            <Layout>
              <GenomeConnectReturn />
            </Layout>
          }
        />
        <Route
          path="/dna"
          element={
            <Layout>
              <DNA />
            </Layout>
          }
        />
        <Route
          path="/biological-age"
          element={
            <Layout>
              <BiologicalAge />
            </Layout>
          }
        />
        {/* Legacy routes redirect to DNA with appropriate tab */}
        <Route
          path="/actions"
          element={
            <Layout>
              <Actions />
            </Layout>
          }
        />
        <Route path="/polygenic-risk" element={<Navigate to="/dna?tab=scores" replace />} />
        <Route path="/genome" element={<Navigate to="/dna" replace />} />
        <Route path="/browser" element={<Navigate to="/dna?tab=browse" replace />} />
        <Route path="/important" element={<Navigate to="/dna?tab=important" replace />} />
        <Route path="/clinical" element={<Navigate to="/dna?tab=clinical" replace />} />
        <Route path="/traits" element={<Navigate to="/dna?tab=traits" replace />} />
        <Route path="/pharmacogenomics" element={<Navigate to="/dna?tab=drugs" replace />} />
        <Route path="/gwas" element={<Navigate to="/dna?tab=gwas" replace />} />
        <Route
          path="/dna/gene/:gene"
          element={
            <Layout>
              <GeneDetail />
            </Layout>
          }
        />
        <Route
          path="/workouts/exercise/:name"
          element={
            <Layout>
              <ExerciseDetail />
            </Layout>
          }
        />
        <Route
          path="/workouts/:source/:id"
          element={
            <Layout>
              <WorkoutDetail />
            </Layout>
          }
        />
        <Route
          path="/clingen"
          element={
            <Layout>
              <ClinGen />
            </Layout>
          }
        />
        <Route
          path="/variant/:rsid"
          element={
            <Layout>
              <VariantDetail />
            </Layout>
          }
        />
        <Route
          path="/search"
          element={
            <Layout>
              <Search />
            </Layout>
          }
        />
        <Route
          path="/blood"
          element={
            <Layout>
              <BloodTests />
            </Layout>
          }
        />
        <Route
          path="/imaging"
          element={
            <Layout>
              <Imaging />
            </Layout>
          }
        />
        {/* Legacy routes redirect */}
        <Route path="/diagnostics" element={<Navigate to="/blood" replace />} />
        <Route path="/lab-tests" element={<Navigate to="/blood" replace />} />
        <Route path="/other-tests" element={<Navigate to="/blood" replace />} />
        <Route
          path="/oura"
          element={
            <Layout>
              <Oura />
            </Layout>
          }
        />
        <Route
          path="/scales"
          element={
            <Layout>
              <Withings />
            </Layout>
          }
        />
        {/* Legacy route redirect */}
        {/* Keeps its query string: a sign-in coming back here carries
            connected=/error= that the Body Comp page needs to see. */}
        <Route path="/withings" element={<NavigateKeepingSearch to="/scales" />} />
        <Route path="/blood-pressure" element={<Navigate to="/oura" replace />} />
        <Route
          path="/upload"
          element={
            <Layout>
              <AddData />
            </Layout>
          }
        />
        <Route path="/profile" element={<Navigate to="/settings" replace />} />
        <Route
          path="/health-history"
          element={
            <Layout>
              <HealthHistory />
            </Layout>
          }
        />
        <Route path="/diary" element={<Navigate to="/mood" replace />} />
        <Route
          path="/food"
          element={
            <Layout>
              <Food />
            </Layout>
          }
        />
        <Route
          path="/glp1"
          element={
            <Layout>
              <Glp1 />
            </Layout>
          }
        />
        <Route
          path="/gratitude"
          element={
            <Layout>
              <Gratitude />
            </Layout>
          }
        />
        <Route path="/newtab" element={<NewTab />} />
        <Route
          path="/recommendations"
          element={
            <Layout>
              <Recommendations />
            </Layout>
          }
        />
        <Route
          path="/books"
          element={
            <Layout>
              <FeatureGate flag="mike_only"><Books /></FeatureGate>
            </Layout>
          }
        />
        <Route
          path="/wallets"
          element={
            <Layout>
              <FeatureGate flag="mike_only"><Wallets /></FeatureGate>
            </Layout>
          }
        />
        {/* Team, Team Goals, and Tooling were removed. */}
        <Route path="/tooling" element={<Navigate to="/" replace />} />
        <Route path="/team" element={<Navigate to="/" replace />} />
        <Route path="/team-goals" element={<Navigate to="/" replace />} />
        <Route
          path="/jobs"
          element={
            <Layout>
              <FeatureGate flag="mike_only"><Jobs /></FeatureGate>
            </Layout>
          }
        />
        {/* Links was merged into the Wiki — bookmarks now land on the
            user's daily-note page as wiki blocks. /links redirects to
            /wiki; /links/add is preserved so existing browser
            bookmarklets keep working. */}
        <Route path="/links" element={<Navigate to="/wiki" replace />} />
        <Route path="/links/add" element={<BookmarkletAdd />} />
        <Route
          path="/wiki"
          element={
            <Layout>
              <WikiToday />
            </Layout>
          }
        />
        {/* Granola transcripts were removed (HUD-564). */}
        <Route path="/transcripts" element={<Navigate to="/" replace />} />
        <Route
          path="/wiki/graph"
          element={
            <Layout>
              <WikiGraph />
            </Layout>
          }
        />
        {/* Team wiki and agent wiki pages were removed. */}
        <Route path="/wiki/team" element={<Navigate to="/wiki" replace />} />
        <Route path="/wiki/team/:title" element={<Navigate to="/wiki" replace />} />
        <Route path="/wiki/agent/:slug/:title" element={<Navigate to="/wiki" replace />} />
        <Route
          path="/wiki/:title"
          element={
            <Layout>
              <Wiki />
            </Layout>
          }
        />
        {/* Support and feedback (HUD-68). /support/drafts/:id is where a
            send_feedback draft from the person's AI is confirmed. */}
        <Route path="/support" element={<Layout><SupportList /></Layout>} />
        <Route path="/support/drafts/:id" element={<Layout><SupportDraftPage /></Layout>} />
        <Route path="/support/:id" element={<Layout><SupportThread /></Layout>} />
        <Route path="/operator/support" element={<Layout><SupportInbox /></Layout>} />
        <Route path="/operator/support/:id" element={<Layout><SupportInboxThread /></Layout>} />
        <Route
          path="/admin/waitlist"
          element={
            WaitlistAdmin
              ? (
                <Layout>
                  <WaitlistAdmin />
                </Layout>
              )
              : <Navigate to="/" replace />
          }
        />
        {/* Cost per user (HUD-38): operators only; the API is a 404 to anyone else. */}
        <Route path="/admin/costs" element={<Layout><CostAdmin /></Layout>} />
        {/* One printable page to take to the doctor (HUD-40). */}
        <Route path="/summary/doctor" element={<Layout><DoctorSummary /></Layout>} />
        <Route
          path="/settings"
          element={
            <Layout>
              <Settings />
            </Layout>
          }
        />
        <Route
          path="/insights"
          element={
            <Layout>
              <Insights />
            </Layout>
          }
        />
        {/* Legacy routes redirect to the consolidated /insights tabs while
            preserving query params and hash (HUD-533). */}
        <Route path="/narrative" element={<RedirectToNarrative />} />
        <Route path="/correlations" element={<RedirectToCorrelations />} />
        {/* The welcome screen is gone (HUD-294): first run is the dashboard's
            "Get set up" module. Old links and emails still land. */}
        <Route path="/welcome" element={<Navigate to="/" replace />} />
        {/* Claude setup (HUD-296): the setup checklist's "Connect your AI". */}
        <Route path="/claude" element={<Layout><ClaudeSetup /></Layout>} />
        {/* Goals live in Settings (HUD-227). The old paths keep working:
            they were linked, bookmarked, and are in shipped iOS builds. */}
        <Route path="/goals" element={<Navigate to={{ pathname: '/settings', hash: '#goals' }} replace />} />
        <Route path="/food-goals" element={<Navigate to={{ pathname: '/settings', hash: '#goals' }} replace />} />
      </Route>
    </Routes>
    </UploadProvider>
    </AppQueryProvider>
  )
}



/** <Navigate> that carries the current query string and hash along. */
function NavigateKeepingSearch({ to }: { to: string }) {
  const { search, hash } = useLocation()
  return <Navigate to={`${to}${search}${hash}`} replace />
}

function RedirectToNarrative() {
  const { search, hash } = useLocation()
  return <Navigate to={buildNarrativeRedirect(search, hash)} replace />
}

function RedirectToCorrelations() {
  const { search, hash } = useLocation()
  return <Navigate to={buildCorrelationsRedirect(search, hash)} replace />
}
