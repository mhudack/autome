import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { track } from '../lib/analytics'
import { captureFirstTouch } from '../lib/channel'
import { useAuth } from '../contexts/AuthContext'
import { useTheme } from '../contexts/ThemeContext'
import { useVisualViewportTop } from '../hooks/useVisualViewportTop'
import { IS_NATIVE } from '../lib/config'
import { ALERT } from '../components/charts/colors'
import { AutomeMark, AutomeWordmark } from '../components/common/AutomeMark'
import { Frame, GenomeVisual, LabsVisual, TimelineVisual } from './landing/Visuals'
import { DEMO_STORY } from './landing/demoStory'
import './landing/compareTable.css'

/**
 * The signed-out home page (GTMStrategy.md Wedge #1):
 * Narrowed around Raw Genome (30x WGS .vcf.gz + 23andMe/Ancestry) + Blood Labs
 * (Genes vs. Reality) + CPIC Pharmacogenomics + Deterministic MCP into Claude/ChatGPT.
 *
 * Strictly follows THEME.md:
 * - Warm monochrome Alabaster / Matte Obsidian surfaces, zero `gray-*`
 * - Geist Mono for chrome/labels/tables/code; Geist Sans (`.prose-body`, 17/15/13px) for prose
 * - Deep Pine (`bg-pine`) reserved for the primary CTA + brand accents
 * - Semantic verdicts as uppercase text only, never filled capsules
 *
 * Sign-in is open via Google OAuth (`OPEN_SIGNUPS`); `/waitlist` stays live for
 * invite links and when an operator closes public signups.
 */

const SECTION_LABEL = 'text-[11px] uppercase tracking-[0.18em] font-semibold text-neutral-600 dark:text-neutral-400'
const MICRO_LABEL = 'text-[10px] uppercase tracking-[0.16em] text-neutral-500 dark:text-neutral-400'
const S = DEMO_STORY

const JUMP_LINKS = [
  { href: '#reconciliation', label: 'Genes vs. Labs' },
  { href: '#medications', label: 'Medications' },
  { href: '#mcp', label: 'MCP' },
  { href: '#compare', label: 'Compare' },
  { href: '#privacy', label: 'Privacy' },
]

type HeroTab = 'reconcile' | 'meds' | 'mcp'

const HERO_TABS: { id: HeroTab; label: string }[] = [
  { id: 'reconcile', label: '01 · Genes vs. Reality' },
  { id: 'meds', label: '02 · Check a Medication' },
  { id: 'mcp', label: '03 · Ask Claude / ChatGPT' },
]

interface ReconciledRow {
  gene: string
  call: string
  evidence: string
  labLabel: string
  labValue: string
  verdict: string
  tone: 'good' | 'warn' | 'neutral'
  summary: string
}

const RECONCILED_ROWS: ReconciledRow[] = [
  {
    gene: 'UGT1A1',
    call: '*28/*28',
    evidence: 'CPIC · A',
    labLabel: 'Total bilirubin · 4 draws',
    labValue: '2.1 mg/dL (ALT/AST normal)',
    verdict: 'Explains lab',
    tone: 'good',
    summary: "Gilbert's syndrome promoter call accounts for chronically mild bilirubin elevation with normal liver enzymes.",
  },
  {
    gene: 'SLCO1B1',
    call: S.genome.slco1b1.diplotype,
    evidence: 'CPIC · A',
    labLabel: 'LDL-C · 6 draws',
    labValue: '142 → 88 mg/dL',
    verdict: 'Actionable',
    tone: 'warn',
    summary: `${S.genome.slco1b1.phenotype}. Published CPIC guidelines note higher myopathy risk on simvastatin; clinicians often consider rosuvastatin or pravastatin instead.`,
  },
  {
    gene: 'HFE',
    call: 'C282Y het',
    evidence: 'ClinVar · Carrier',
    labLabel: 'Ferritin · 3 draws',
    labValue: '74 ng/mL · TSAT 31%',
    verdict: 'Not expressed',
    tone: 'neutral',
    summary: 'Single-copy carrier only. Iron panel stays squarely in range across three annual draws — no iron overload.',
  },
]

interface MedCheck {
  id: string
  drug: string
  drugClass: string
  gene: string
  call: string
  phenotype: string
  evidence: string
  verdict: string
  tone: 'bad' | 'warn' | 'good'
  guidance: string
  alternatives: string
}

const MED_CHECKS: MedCheck[] = [
  {
    id: 'simvastatin',
    drug: 'Simvastatin',
    drugClass: 'Statin',
    gene: 'SLCO1B1',
    call: S.genome.slco1b1.diplotype,
    phenotype: S.genome.slco1b1.phenotype,
    evidence: 'CPIC · Level A',
    verdict: 'CPIC flag · ask doctor',
    tone: 'bad',
    guidance: 'Published CPIC Level A guidelines note higher risk of statin-associated muscle symptoms at standard doses; clinicians often consider a lower dose or an alternative statin less dependent on SLCO1B1 transport.',
    alternatives: 'Rosuvastatin, pravastatin, or fluvastatin',
  },
  {
    id: 'celecoxib',
    drug: 'Celecoxib',
    drugClass: 'NSAID',
    gene: 'CYP2C9',
    call: S.genome.cyp2c9.diplotype,
    phenotype: S.genome.cyp2c9.phenotype,
    evidence: 'CPIC · Level A',
    verdict: 'CPIC flag · ask doctor',
    tone: 'warn',
    guidance: 'Published CPIC Level A guidelines note slower CYP2C9 clearance can raise drug exposure and GI/cardiovascular side-effect risk; clinicians often consider starting at the lowest recommended dose.',
    alternatives: 'Lowest starting dose, or non-CYP2C9 analgesic',
  },
  {
    id: 'clopidogrel',
    drug: 'Clopidogrel',
    drugClass: 'Antiplatelet',
    gene: 'CYP2C19',
    call: '*1/*1',
    phenotype: 'Normal metabolizer',
    evidence: 'CPIC · Level A',
    verdict: 'CPIC · standard',
    tone: 'good',
    guidance: 'Published CPIC Level A guidelines reflect normal CYP2C19 conversion to the active antiplatelet metabolite. Always confirm dosing with your prescribing physician.',
    alternatives: 'No genotype-driven change noted in CPIC guideline',
  },
  {
    id: 'rosuvastatin',
    drug: 'Rosuvastatin',
    drugClass: 'Statin',
    gene: 'SLCO1B1 · ABCG2',
    call: `${S.genome.slco1b1.diplotype} · rs2231142 G/G`,
    phenotype: `${S.genome.slco1b1.phenotype} (SLCO1B1) · Normal (ABCG2)`,
    evidence: 'CPIC · Level A',
    verdict: 'CPIC · standard (≤20 mg)',
    tone: 'good',
    guidance: 'Published CPIC Level A guidelines note usual starting dosing with higher myopathy risk above 20 mg/day. Often discussed as an alternative to simvastatin for this SLCO1B1 genotype.',
    alternatives: 'Pravastatin (usual start, ≤40 mg/day) if higher intensity is needed',
  },
]

const MCP_TRACE: { call: string; result: string }[] = [
  { call: 'lookup_variants(query="SLCO1B1")', result: `${S.genome.slco1b1.diplotype} · ${S.genome.slco1b1.phenotype}` },
  { call: 'get_pgx(drug="simvastatin")', result: 'CPIC Level A · Higher myopathy risk on simvastatin; alternatives often considered: rosuvastatin / pravastatin' },
  { call: 'get_labs(biomarker="ldl_c", view="trend")', result: '6 panels (3 labs) · 142 → 88 mg/dL (ref <100)' },
]

const MCP_TOOLS = [
  'lookup_variants',
  'get_pgx',
  'get_genetic_risk',
  'get_dna_insights',
  'get_labs',
  'get_medical_documents',
  'get_biometrics',
  'query_sql',
]

const MCP_CLIENTS = ['Claude', 'Claude Code', 'ChatGPT', 'Codex', 'Cursor', 'Any MCP client']

const COMPARISON_ROWS: {
  capability: string
  autome: { text: string; tone: 'good' | 'neutral' }
  promethease: { text: string; tone: 'bad' | 'warn' | 'neutral' }
  aiHealth: { text: string; tone: 'bad' | 'warn' | 'neutral' }
}[] = [
  {
    capability: 'Native 30x WGS (.vcf.gz) without downgrading',
    autome: { text: 'Yes — full VCF + gVCF', tone: 'good' },
    promethease: { text: 'No — requires WGSExtract', tone: 'bad' },
    aiHealth: { text: 'No', tone: 'bad' },
  },
  {
    capability: '23andMe & Ancestry raw files',
    autome: { text: 'Yes', tone: 'good' },
    promethease: { text: 'Yes', tone: 'neutral' },
    aiHealth: { text: 'No', tone: 'bad' },
  },
  {
    capability: 'CPIC star-allele pharmacogenomics',
    autome: { text: 'Yes — PharmCAT + CPIC', tone: 'good' },
    promethease: { text: 'Single-SNP lookups only', tone: 'warn' },
    aiHealth: { text: 'No — LLM guesswork', tone: 'bad' },
  },
  {
    capability: 'Lab PDFs reconciled against DNA (Genes vs. Reality)',
    autome: { text: 'Yes — any lab, unit-converted', tone: 'good' },
    promethease: { text: 'No labs', tone: 'bad' },
    aiHealth: { text: 'US EHRs only, no DNA', tone: 'warn' },
  },
  {
    capability: 'Deterministic MCP into Claude, ChatGPT & Codex',
    autome: { text: 'Yes — OAuth 2.1 + SQL', tone: 'good' },
    promethease: { text: 'No', tone: 'bad' },
    aiHealth: { text: 'Locked inside one vendor', tone: 'warn' },
  },
  {
    capability: 'Privacy & data ownership',
    autome: { text: 'Per-account isolation · self-serve delete', tone: 'good' },
    promethease: { text: 'Local or auto-deleted', tone: 'neutral' },
    aiHealth: { text: 'Vendor-held chat silo', tone: 'warn' },
  },
]

const DAILY_RECORD_ROWS: {
  module: string
  aside: string
  headline: string
  verdict: string
  tone: 'good' | 'neutral'
  detail: string
}[] = [
  {
    module: 'Meals & nutrition',
    aside: 'Photo · text · CSV import',
    headline: 'Sat fat −48% · 162 g protein · 34 g fiber',
    verdict: 'LDL −54 mg/dL',
    tone: 'good',
    detail: 'Log meals by text or photo, or import history from MacroFactor, Cronometer, and MyFitnessPal.',
  },
  {
    module: 'Workouts & wearables',
    aside: 'Oura · Withings · Apple Health · Strong',
    headline: '4 sessions/wk · Zone 2 + strength · HRV 52 ms',
    verdict: 'Synced daily',
    tone: 'neutral',
    detail: 'Sleep, HRV, training load, weight, and blood pressure on one timeline beside your labs.',
  },
  {
    module: 'Active stack & history',
    aside: 'Meds · supplements · diagnoses',
    headline: 'Rosuvastatin 10 mg · Magnesium 400 mg · Vit D',
    verdict: 'CPIC checked',
    tone: 'good',
    detail: 'Every supplement and prescription stays checked against your CPIC pharmacogenes and lab moves.',
  },
]

const DAILY_PILLARS: { title: string; body: string }[] = [
  {
    title: 'Meals & nutrition',
    body: 'Log food by photo or plain text, or bring in MacroFactor, Cronometer, and MyFitnessPal history — see if saturated fat, fiber, or alcohol moved your ApoB, liver enzymes, or HRV.',
  },
  {
    title: 'Workouts & wearables',
    body: 'Connect Oura, Withings scales and blood pressure cuffs, Apple Health, and strength training so your AI sees recovery, body composition, and training load next to blood work.',
  },
  {
    title: 'Supplements, meds & history',
    body: 'Keep your active stack, doses, and diagnoses in one record — automatically cross-checked against CPIC drug genes and biomarker shifts between panels.',
  },
  {
    title: 'Journal, imaging & actions',
    body: 'Daily notes, radiology and imaging reports, and tracked follow-up actions live in the same private record — queryable by Claude or ChatGPT whenever you prepare for a visit.',
  },
]

const PRIVACY_PILLARS: { title: string; body: string }[] = [
  {
    title: 'Strict account isolation',
    body: 'Every API route and MCP tool is scoped strictly to your account, and read-only SQL sessions run under your own Postgres RLS role.',
  },
  {
    title: 'Zero model training',
    body: 'Your genome and lab PDFs are never used to train foundation models, sold to pharma, or shared with data brokers.',
  },
  {
    title: 'No ambushes',
    body: 'Sensitive loci like APOE stay gated behind explicit opt-in, and untested positions are never faked as normal.',
  },
  {
    title: 'Self-serve deletion',
    body: 'Export your normalized record at any time, or permanently delete your genome, uploads, and database rows yourself.',
  },
]

const SUPPORTED_INPUTS: { name: string; format: string; detail: string }[] = [
  {
    name: 'Whole genomes (30x WGS)',
    format: '.vcf.gz · .genome',
    detail: 'Nebula Genomics, Nucleus, Sequencing.com, Dante Labs, genome.computer — ingested natively without downgrading.',
  },
  {
    name: 'Consumer DNA exports',
    format: '.txt · .zip',
    detail: '23andMe and AncestryDNA raw downloads, clearly marked where chip coverage stops.',
  },
  {
    name: 'Blood tests from any lab',
    format: 'PDF · CSV',
    detail: 'Quest, Labcorp, Function, NHS, Medichecks, Randox, or clinic portals — unit-converted onto one timeline.',
  },
  {
    name: 'Wearables (optional)',
    format: 'OAuth · HealthKit',
    detail: 'Connect Oura, Withings, or Apple Health when you want sleep, HRV, and body comp alongside your labs.',
  },
]

const FAQS: { q: string; a: string }[] = [
  {
    q: 'Why hosted instead of a local-only script?',
    a: 'Parsing a 30x whole genome through ClinVar, PharmCAT/CPIC, and polygenic scoring takes dedicated compute and curated reference builds — and connecting live labs plus OAuth 2.1 MCP to Claude or ChatGPT on your laptop and phone requires a server. We enforce strict per-account isolation with Postgres row-level security on read-only SQL, charge by subscription (never data brokering), and support self-serve permanent account deletion.',
  },
  {
    q: 'I have a Nebula Genomics or 23andMe download sitting on my drive. Will it work?',
    a: 'Yes. Drop your Nebula .vcf.gz (or .genome bundle) directly — no WGSExtract conversion required. Legacy 23andMe and Ancestry .zip/.txt exports also upload directly, with explicit coverage markers so an untested gene is never reported as normal.',
  },
  {
    q: 'Does Autome replace a doctor or provide medical advice?',
    a: 'No. We are not doctors and Autome does not provide medical advice, diagnosis, or treatment. It organizes published ClinVar, CPIC, and PGS Catalog reference annotations alongside your own labs so you can prepare for appointments — always consult a qualified physician and confirm actionable genetic findings with clinical-grade testing before making any health or medication decision.',
  },
]

function verdictClass(tone: 'good' | 'warn' | 'bad' | 'neutral'): string {
  switch (tone) {
    case 'good':
      return 'text-green-600 dark:text-green-400'
    case 'warn':
      return 'text-amber-600 dark:text-amber-400'
    case 'bad':
      return 'text-red-600 dark:text-red-400'
    default:
      return 'text-neutral-600 dark:text-neutral-400'
  }
}

export default function Login() {
  const { isAuthenticated, isLoading, login } = useAuth()
  const { theme, toggleTheme } = useTheme()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const error = searchParams.get('error')
  // Back from joining the waitlist in the iOS app's browser sheet (HUD-56).
  const [waitlisted] = useState(() => searchParams.get('waitlisted') === '1')
  const [heroTab, setHeroTab] = useState<HeroTab>('reconcile')
  const [selectedMedId, setSelectedMedId] = useState<string>('simvastatin')
  const tabRefs = useRef<Partial<Record<HeroTab, HTMLButtonElement | null>>>({})

  const activeMed = MED_CHECKS.find((m) => m.id === selectedMedId) ?? MED_CHECKS[0]

  // Shown once: out of the address, so a later reload doesn't repeat it.
  useEffect(() => {
    if (!waitlisted) return
    try { history.replaceState(history.state, '', window.location.pathname) } catch { /* ignore */ }
  }, [waitlisted])

  // The public page carries the product's full name, in the tab too.
  useEffect(() => {
    const prev = document.title
    document.title = 'Autome'
    return () => { document.title = prev }
  }, [])

  // Quick theme flip with "T" when no form field is focused.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.repeat || e.metaKey || e.ctrlKey || e.altKey || e.key.toLowerCase() !== 't') return
      const tag = (e.target as HTMLElement | null)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (e.target as HTMLElement | null)?.isContentEditable) return
      toggleTheme()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [toggleTheme])

  // Redirect to home if already authenticated
  useEffect(() => {
    if (!isLoading && isAuthenticated) {
      navigate('/', { replace: true })
    }
  }, [isAuthenticated, isLoading, navigate])

  // Where this visitor came from, kept for the waitlist form (lib/channel).
  useEffect(() => { captureFirstTouch() }, [])

  const errorMessages: Record<string, string> = {
    unauthorized_email: "That Google account doesn't have access.",
    access_denied: 'Google sign-in was canceled.',
    invalid_state: "That sign-in didn't finish. Sign in again.",
    app_update_required: 'Update the app in TestFlight to sign in.',
    missing_params: 'Sign-in failed. Please try again.',
    auth_failed: 'Sign-in failed. Please try again.',
  }
  const knownError = error && Object.hasOwn(errorMessages, error) ? error : null

  const signIn = (placement: string) => () => {
    track('landing_sign_in_clicked', { placement }, { beacon: true })
    login()
  }

  useEffect(() => {
    if (error) track('landing_sign_in_refused', { reason: knownError ?? 'unknown' })
  }, [error, knownError])

  useEffect(() => {
    const seen = new Set<string>()
    const io = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (!e.isIntersecting) continue
        const el = e.target as HTMLElement
        const name = el.dataset.section || ''
        if (name && !seen.has(name)) {
          seen.add(name)
          track('landing_section_viewed', { section: name, index: Number(el.dataset.index) })
        }
      }
    }, { threshold: 0.1 })
    document.querySelectorAll<HTMLElement>('main > section').forEach((el, i) => {
      el.dataset.index = String(i)
      el.dataset.section ||= (el.querySelector('div')?.textContent || `section ${i}`).trim().slice(0, 60)
      io.observe(el)
    })
    return () => io.disconnect()
  }, [])

  const onTabKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>, idx: number) => {
    let nextIdx: number | null = null
    if (e.key === 'ArrowRight') nextIdx = (idx + 1) % HERO_TABS.length
    else if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + HERO_TABS.length) % HERO_TABS.length
    else if (e.key === 'Home') nextIdx = 0
    else if (e.key === 'End') nextIdx = HERO_TABS.length - 1
    if (nextIdx === null) return
    e.preventDefault()
    const nextId = HERO_TABS[nextIdx].id
    setHeroTab(nextId)
    tabRefs.current[nextId]?.focus()
  }

  const compareVars = {
    '--col-2': '"Autome"',
    '--col-3': '"Promethease / Chip tools"',
    '--col-4': '"ChatGPT / Claude Health"',
    '--compare-border': theme === 'dark' ? '#252826' : '#D8D3C8',
    '--compare-row-border': theme === 'dark' ? '#252826' : '#ECE8DF',
    '--compare-muted': theme === 'dark' ? '#969894' : '#686B68',
  } as CSSProperties

  const vvTop = useVisualViewportTop()

  return (
    <div className="min-h-screen bg-neutral-50 dark:bg-neutral-950 text-neutral-900 dark:text-neutral-50 transition-colors">
      {/* Header */}
      <header
        data-app-header
        className="sticky top-0 z-40 border-b border-neutral-200 dark:border-neutral-800 bg-neutral-50/90 dark:bg-neutral-950/90 backdrop-blur-md pt-[env(safe-area-inset-top,0px)]"
        style={vvTop > 0 ? { transform: `translate3d(0, ${vvTop}px, 0)` } : undefined}
      >
        <div
          aria-hidden="true"
          data-safe-area-top-shield
          className="pointer-events-none absolute inset-x-0 top-0 h-[env(safe-area-inset-top,0px)] bg-neutral-50 dark:bg-neutral-950"
        />
        <div className="max-w-6xl mx-auto px-4 sm:px-6 h-14 sm:h-16 flex items-center justify-between gap-4">
          <div className="flex items-center gap-6 min-w-0">
            <a href="#top" className="flex items-center shrink-0">
              <AutomeWordmark />
            </a>
            <nav aria-label="Page sections" className="hidden lg:flex items-center gap-1">
              {JUMP_LINKS.map((item) => (
                <a
                  key={item.href}
                  href={item.href}
                  className="px-2.5 py-1.5 rounded-full text-xs whitespace-nowrap text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:bg-neutral-100 dark:hover:bg-neutral-900 transition-colors"
                >
                  {item.label}
                </a>
              ))}
            </nav>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={toggleTheme}
              aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
              className="p-2 rounded-full border border-neutral-200 dark:border-neutral-800 text-neutral-500 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-white hover:border-neutral-400 dark:hover:border-neutral-600 transition-colors"
            >
              {theme === 'dark' ? (
                <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <circle cx="12" cy="12" r="4" />
                  <path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.45 1.45M16.95 16.95l1.45 1.45M18.4 5.6l-1.45 1.45M7.05 16.95 5.6 18.4" />
                </svg>
              ) : (
                <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M19.5 14.5A7.5 7.5 0 0 1 9.5 4.5a7.5 7.5 0 1 0 10 10Z" />
                </svg>
              )}
            </button>
            <button
              type="button"
              onClick={signIn('header')}
              className="inline-flex items-center whitespace-nowrap px-3 py-1.5 rounded-full text-[10px] sm:text-[11px] uppercase tracking-[0.14em] font-medium bg-neutral-900 dark:bg-white text-white dark:text-black hover:opacity-80 transition-opacity"
            >
              Sign in
            </button>
          </div>
        </div>
      </header>

      <main>
        {/* Hero */}
        <section
          id="top"
          data-section="Hero"
          className="relative overflow-hidden pt-16 pb-20 sm:pt-24 sm:pb-28"
          style={{
            backgroundImage:
              theme === 'dark'
                ? 'radial-gradient(rgba(242,240,235,0.08) 1px, transparent 1px)'
                : 'radial-gradient(rgba(23,25,24,0.09) 1px, transparent 1px)',
            backgroundSize: '24px 24px',
          }}
        >
          <div className="relative max-w-4xl mx-auto px-4 sm:px-6 flex flex-col items-center text-center">
            <div className="flex items-center justify-center gap-4 sm:gap-5 select-none">
              <AutomeMark strokeWidth={1.25} className="w-11 h-11 sm:w-14 sm:h-14 text-pine dark:text-neutral-50" />
              <span className="font-brand font-normal text-4xl sm:text-6xl tracking-[-0.03em] leading-none text-neutral-900 dark:text-neutral-50">
                autome
              </span>
            </div>

            <div className="mt-8 inline-flex flex-wrap items-center justify-center gap-x-2 gap-y-1 px-3.5 py-1 rounded-full border border-neutral-200 dark:border-neutral-800 bg-white/80 dark:bg-black/80 text-[11px] uppercase tracking-[0.14em] text-neutral-600 dark:text-neutral-400">
              <span>30x WGS (.vcf.gz)</span>
              <span aria-hidden="true">·</span>
              <span>23andMe / Ancestry</span>
              <span aria-hidden="true">·</span>
              <span>Lab PDFs</span>
              <span aria-hidden="true">·</span>
              <span>MCP</span>
            </div>

            <h1 className="mt-6 text-2xl sm:text-4xl lg:text-[42px] font-bold tracking-tight leading-[1.14] max-w-3xl [text-wrap:balance]">
              Turn your raw genome and blood tests into evidence-backed answers.
            </h1>

            <p className="prose-body mt-5 text-[17px] text-neutral-600 dark:text-neutral-300 max-w-2xl">
              Drop a native 30x VCF from Nebula, Nucleus, or Sequencing — or a 23andMe or Ancestry download — alongside any lab PDF. Compare genetic predispositions against real biomarkers, look up published CPIC drug-gene guidelines for your doctor, and wire verified calls into Claude or ChatGPT.
            </p>

            {waitlisted && !error && (
              <p className="mt-6 px-4 py-2 rounded-xl border border-green-600/30 dark:border-green-400/30 bg-white dark:bg-black text-sm text-green-700 dark:text-green-400">
                You&apos;re on the waitlist. We&apos;ll email you when there&apos;s a place.
              </p>
            )}
            {error && (
              <p className="mt-6 text-sm border-l-2 pl-3 text-left text-neutral-700 dark:text-neutral-200 bg-white/80 dark:bg-black/80 py-1.5 pr-3" style={{ borderColor: ALERT }}>
                {knownError ? errorMessages[knownError] : 'Something went wrong. Please try again.'}
              </p>
            )}

            <div className="mt-9 flex flex-col sm:flex-row items-center justify-center gap-3 w-full sm:w-auto">
              <button
                type="button"
                onClick={signIn('hero')}
                className="w-full sm:w-auto inline-flex items-center justify-center px-6 py-3 rounded-full bg-pine hover:bg-pine-hover dark:bg-pine-dark dark:hover:bg-pine-darkHover text-neutral-50 text-sm font-medium transition-colors"
              >
                Get started with Google
              </button>
              {/* The demo (HUD-30) is web-only (D-17): the iOS app bundles this
                  page, and `!IS_NATIVE` hides the link there. A plain anchor, so
                  the demo starts on a fresh page load. */}
              {!IS_NATIVE && (
                <a href="/demo" onClick={() => track('landing_demo_clicked', { placement: 'hero' }, { beacon: true })}
                  className="w-full sm:w-auto inline-flex items-center justify-center px-5 py-3 rounded-full border border-neutral-900 dark:border-white bg-white/80 dark:bg-black/80 text-neutral-900 dark:text-white text-sm font-medium hover:bg-neutral-100 dark:hover:bg-neutral-900 transition-colors"
                >
                  Explore a demo
                </a>
              )}
            </div>

            <div className="mt-4 text-xs text-neutral-500 dark:text-neutral-400">
              Native 30x VCF ingestion — no WGSExtract downgrading.
            </div>

            {/* Interactive 3-tab product preview right in the hero */}
            <div className="mt-14 w-full max-w-4xl text-left">
              <div
                role="tablist"
                aria-label="Product capabilities preview"
                className="flex flex-wrap items-center gap-2 mb-4"
              >
                {HERO_TABS.map((tab, idx) => {
                  const active = heroTab === tab.id
                  return (
                    <button
                      key={tab.id}
                      ref={(el) => { tabRefs.current[tab.id] = el }}
                      type="button"
                      role="tab"
                      id={`hero-tab-${tab.id}`}
                      tabIndex={active ? 0 : -1}
                      aria-selected={active}
                      aria-controls={`hero-panel-${tab.id}`}
                      onClick={() => setHeroTab(tab.id)}
                      onKeyDown={(e) => onTabKeyDown(e, idx)}
                      className={`px-3.5 py-1.5 rounded-full text-xs font-medium border transition-colors ${
                        active
                          ? 'border-neutral-900 dark:border-white bg-neutral-900 dark:bg-white text-white dark:text-black'
                          : 'border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black text-neutral-600 dark:text-neutral-400 hover:border-neutral-400 dark:hover:border-neutral-600 hover:text-neutral-900 dark:hover:text-white'
                      }`}
                    >
                      {tab.label}
                    </button>
                  )
                })}
              </div>

              {heroTab === 'reconcile' && (
                <div role="tabpanel" id="hero-panel-reconcile" aria-labelledby="hero-tab-reconcile" tabIndex={0} className="rounded-2xl">
                  <Frame label="Genes vs. Reality" aside="30x VCF · 6 lab PDFs reconciled">
                    <ul className="divide-y divide-neutral-100 dark:divide-neutral-800 -my-2">
                      {RECONCILED_ROWS.map((row) => (
                        <li key={row.gene} className="py-4 grid grid-cols-1 md:grid-cols-12 gap-3 md:gap-4 items-start">
                          <div className="md:col-span-3">
                            <div className="text-sm font-bold">{row.gene}</div>
                            <div className="text-xs text-neutral-600 dark:text-neutral-400 tabular-nums">{row.call}</div>
                            <div className={`${MICRO_LABEL} mt-1`}>{row.evidence}</div>
                          </div>
                          <div className="md:col-span-3">
                            <div className={MICRO_LABEL}>{row.labLabel}</div>
                            <div className="mt-0.5 text-xs font-medium text-neutral-900 dark:text-neutral-100 tabular-nums">
                              {row.labValue}
                            </div>
                          </div>
                          <div className="md:col-span-6">
                            <div className={`text-xs font-medium uppercase tracking-[0.1em] ${verdictClass(row.tone)}`}>
                              {row.verdict}
                            </div>
                            <p className="prose-body !max-w-none mt-1 text-[15px] text-neutral-700 dark:text-neutral-200">
                              {row.summary}
                            </p>
                          </div>
                        </li>
                      ))}
                    </ul>
                  </Frame>
                </div>
              )}

              {heroTab === 'meds' && (
                <div role="tabpanel" id="hero-panel-meds" aria-labelledby="hero-tab-meds" tabIndex={0} className="rounded-2xl">
                  <Frame label="Check a medication" aside={`PharmCAT · ${S.genome.genes} PGx genes called`}>
                    <div className="flex flex-wrap items-center gap-2 pb-4 border-b border-neutral-100 dark:border-neutral-800" role="group" aria-label="Select a sample medication">
                      {MED_CHECKS.map((med) => {
                        const selected = med.id === activeMed.id
                        return (
                          <button
                            key={med.id}
                            type="button"
                            aria-pressed={selected}
                            onClick={() => setSelectedMedId(med.id)}
                            className={`px-3 py-1.5 rounded-full text-xs border transition-colors ${
                              selected
                                ? 'border-neutral-900 dark:border-white bg-neutral-900 dark:bg-white text-white dark:text-black font-medium'
                                : 'border-neutral-200 dark:border-neutral-800 text-neutral-700 dark:text-neutral-300 hover:border-neutral-400 dark:hover:border-neutral-600'
                            }`}
                          >
                            {med.drug}
                          </button>
                        )
                      })}
                    </div>
                    <div aria-live="polite" className="mt-4 grid grid-cols-1 md:grid-cols-12 gap-6 items-start">
                      <div className="md:col-span-4 space-y-3">
                        <div>
                          <div className={MICRO_LABEL}>Medication</div>
                          <div className="mt-0.5 text-base font-bold">
                            {activeMed.drug}{' '}
                            <span className="text-xs font-normal text-neutral-500 dark:text-neutral-400">· {activeMed.drugClass}</span>
                          </div>
                        </div>
                        <div>
                          <div className={MICRO_LABEL}>Your genotype</div>
                          <div className="mt-0.5 text-xs font-medium tabular-nums">
                            {activeMed.gene} {activeMed.call}
                          </div>
                          <div className="text-xs text-neutral-500 dark:text-neutral-400">{activeMed.phenotype}</div>
                        </div>
                        <div className={MICRO_LABEL}>{activeMed.evidence}</div>
                      </div>
                      <div className="md:col-span-8">
                        <div className={`text-xs font-medium uppercase tracking-[0.1em] ${verdictClass(activeMed.tone)}`}>
                          {activeMed.verdict}
                        </div>
                        <p className="prose-body !max-w-none mt-2 text-[15px] text-neutral-800 dark:text-neutral-100">
                          {activeMed.guidance}
                        </p>
                        <div className="mt-4 pt-3 border-t border-neutral-100 dark:border-neutral-800">
                          <span className={MICRO_LABEL}>Alternatives often discussed with a physician: </span>
                          <span className="text-xs text-neutral-800 dark:text-neutral-200">{activeMed.alternatives}</span>
                        </div>
                      </div>
                    </div>
                  </Frame>
                </div>
              )}

              {heroTab === 'mcp' && (
                <div role="tabpanel" id="hero-panel-mcp" aria-labelledby="hero-tab-mcp" tabIndex={0} className="rounded-2xl">
                  <Frame label="Deterministic MCP · Zero SNP hallucinations" aside="Claude · ChatGPT · Codex">
                    <div className="w-fit ml-auto max-w-[90%] rounded-2xl rounded-br-md bg-neutral-900 dark:bg-white text-white dark:text-black px-4 py-2.5 text-sm">
                      My doctor suggested simvastatin for my LDL. Should I ask for something else given my genome and recent labs?
                    </div>
                    <div className="mt-4 rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 p-3.5">
                      <div className={MICRO_LABEL}>Tool calls executed against your database</div>
                      <ul className="mt-2.5 space-y-2 text-xs">
                        {MCP_TRACE.map((step) => (
                          <li key={step.call} className="flex items-baseline gap-2">
                            <span className="text-pine dark:text-sage-dark shrink-0" aria-hidden="true">→</span>
                            <div className="min-w-0">
                              <code className="font-medium text-neutral-900 dark:text-neutral-100 break-words [overflow-wrap:anywhere]">{step.call}</code>
                              <div className="text-neutral-500 dark:text-neutral-400 tabular-nums">{step.result}</div>
                            </div>
                          </li>
                        ))}
                      </ul>
                    </div>
                    <div className="prose-body !max-w-none mt-4 text-[15px] text-neutral-800 dark:text-neutral-100 space-y-2.5">
                      <p>
                        Yes — worth raising before filling it. Your genome calls <strong>SLCO1B1 {S.genome.slco1b1.diplotype}</strong> ({S.genome.slco1b1.phenotype.toLowerCase()}, CPIC Level A), which carries higher risk of muscle pain on simvastatin.
                      </p>
                      <p>
                        Your LDL-C has already dropped from 142 to 88 mg/dL across six panels. If your physician still wants a statin for ApoB or overall risk, CPIC guidelines point to rosuvastatin or pravastatin instead.
                      </p>
                    </div>
                  </Frame>
                </div>
              )}

              <p className="mt-3 text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400 text-center">
                Informational reference from published CPIC, ClinVar, and PGS Catalog sources — Autome is not a medical provider and does not give medical advice. Always consult your physician before making any health or medication decision.
              </p>
            </div>
          </div>
        </section>

        {/* The Problem */}
        <section id="about" data-section="About" className="scroll-mt-20 border-t border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black py-24 sm:py-28">
          <div className="max-w-2xl mx-auto px-4 sm:px-6">
            <div className={SECTION_LABEL}>Why we built this</div>
            <h2 className="mt-4 text-2xl sm:text-3xl font-bold tracking-tight leading-tight">
              Your sequencing company gave you a file, not a usable health record.
            </h2>
            <div className="prose-body !max-w-none mt-7 space-y-5 text-[17px] text-neutral-700 dark:text-neutral-300">
              <p>
                If you paid for 30x whole-genome sequencing from Nebula, Nucleus, or Sequencing — or downloaded your 23andMe raw file before deleting your account — you know the wall. Promethease dumps hundreds of contradictory red boxes with no connection to your blood tests. Lightweight chip tools cannot open a native <code>.vcf.gz</code> unless you downgrade 99% of your genome first.
              </p>
              <p>
                And while ChatGPT Health and Claude Health now pull Apple Health and US portals, neither can parse a VCF, call CPIC star alleles, or stop hallucinating rsIDs when you paste snippets into a chat box.
              </p>
              <p>
                Autome is the missing reference layer to bring to your physician: deterministic bioinformatics underneath, every lab PDF reconciled on top, and an OAuth 2.1 MCP server so any AI you use reasons over verified calls instead of guesses.
              </p>
            </div>
          </div>
        </section>

        {/* Capability 1: Genes vs. Reality + Normalized Labs */}
        <section id="reconciliation" data-section="Genes vs. Reality" className="scroll-mt-20 border-t border-neutral-200 dark:border-neutral-800 bg-neutral-100/80 dark:bg-neutral-900/70 py-24 sm:py-28">
          <div className="max-w-6xl mx-auto px-4 sm:px-6 grid grid-cols-1 lg:grid-cols-12 gap-12 lg:gap-16 items-center">
            <div className="min-w-0 lg:col-span-5">
              <div className={SECTION_LABEL}>Genes vs. Reality</div>
              <h2 className="mt-4 text-2xl sm:text-3xl font-bold tracking-tight leading-tight">
                DNA without blood work is half the story.
              </h2>
              <p className="prose-body mt-5 text-[17px] text-neutral-600 dark:text-neutral-300">
                A genetic predisposition means very little until you put it beside your actual biomarkers. Autome extracts lab PDFs from any clinic, converts every unit to one canonical scale, and reconciles contradictory genetic findings against what your blood actually shows.
              </p>
              <ul className="mt-8 border-t border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-200/80 dark:divide-neutral-800/80">
                {[
                  'Ingests native 30x VCFs, gVCFs, 23andMe, and Ancestry exports',
                  'Parses lab PDFs from Quest, Labcorp, Function, NHS, or private clinics',
                  'Flags which genetic risks are expressed, explained, or silent in your labs',
                  'Rolls routine blood panels into longitudinal trends and PhenoAge',
                ].map((point) => (
                  <li key={point} className="py-3 flex items-baseline gap-2.5 text-[13px] text-neutral-800 dark:text-neutral-200">
                    <span className="text-pine dark:text-sage-dark font-semibold shrink-0" aria-hidden="true">→</span>
                    <span>{point}</span>
                  </li>
                ))}
              </ul>
            </div>
            <div className="min-w-0 lg:col-span-7">
              <LabsVisual />
            </div>
          </div>
        </section>

        {/* Capability 2: Pharmacogenomics & Doctor Brief */}
        <section id="medications" data-section="Pharmacogenomics" className="scroll-mt-20 border-t border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black py-24 sm:py-28">
          <div className="max-w-6xl mx-auto px-4 sm:px-6 grid grid-cols-1 lg:grid-cols-12 gap-12 lg:gap-16 items-center">
            <div className="min-w-0 lg:col-span-7 lg:order-1 space-y-5">
              <GenomeVisual />
              <Frame label="1-page Doctor Summary" aside="Print / PDF ready">
                <div className="grid sm:grid-cols-3 gap-4 text-xs">
                  <div className="border-t border-neutral-200 dark:border-neutral-800 pt-2.5">
                    <div className={MICRO_LABEL}>CPIC flags</div>
                    <div className="mt-1 font-medium text-neutral-900 dark:text-neutral-100">SLCO1B1 · CYP2C9 · UGT1A1</div>
                  </div>
                  <div className="border-t border-neutral-200 dark:border-neutral-800 pt-2.5">
                    <div className={MICRO_LABEL}>ClinVar grade</div>
                    <div className="mt-1 font-medium text-neutral-900 dark:text-neutral-100">Evidence-filtered, no VUS noise</div>
                  </div>
                  <div className="border-t border-neutral-200 dark:border-neutral-800 pt-2.5">
                    <div className={MICRO_LABEL}>Coverage honesty</div>
                    <div className="mt-1 font-medium text-neutral-900 dark:text-neutral-100">Untested loci never faked as normal</div>
                  </div>
                </div>
              </Frame>
            </div>
            <div className="min-w-0 lg:col-span-5 lg:order-2">
              <div className={SECTION_LABEL}>Pharmacogenomics</div>
              <h2 className="mt-4 text-2xl sm:text-3xl font-bold tracking-tight leading-tight">
                Check a medication before you fill it.
              </h2>
              <p className="prose-body mt-5 text-[17px] text-neutral-600 dark:text-neutral-300">
                Real star-allele calling against CPIC guidelines — not single-SNP guesses or LLM hallucinations. Look up any drug in seconds, inspect the evidence grade, and print a dense one-page brief your physician can read in sixty seconds.
              </p>
              <ul className="mt-8 border-t border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-200/80 dark:divide-neutral-800/80">
                {[
                  'Full PharmCAT star-allele calling on 30x WGS (and honest coverage limits on chips)',
                  'ClinVar, ClinGen, and CPIC evidence grades shown on every call',
                  'APOE and sensitive findings stay behind explicit opt-in gates',
                ].map((point) => (
                  <li key={point} className="py-3 flex items-baseline gap-2.5 text-[13px] text-neutral-800 dark:text-neutral-200">
                    <span className="text-pine dark:text-sage-dark font-semibold shrink-0" aria-hidden="true">→</span>
                    <span>{point}</span>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </section>

        {/* Capability 3: Deterministic MCP */}
        <section id="mcp" data-section="MCP" className="scroll-mt-20 border-t border-neutral-200 dark:border-neutral-800 bg-neutral-100/80 dark:bg-neutral-900/70 py-24 sm:py-28">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <div className="max-w-2xl">
              <div className={SECTION_LABEL}>Portable MCP Server</div>
              <h2 className="mt-4 text-2xl sm:text-3xl font-bold tracking-tight leading-tight">
                Give Claude, ChatGPT, or Codex your real genome — not pasted screenshots.
              </h2>
              <p className="prose-body mt-5 text-[17px] text-neutral-600 dark:text-neutral-300">
                Don&apos;t lock your health record inside a single chat app. Connect any MCP client via OAuth 2.1 and query your verified variants, CPIC guidelines, longitudinal labs, and read-only SQL directly.
              </p>
            </div>
            <div className="mt-10 grid grid-cols-1 lg:grid-cols-12 gap-6">
              <div className="min-w-0 lg:col-span-7">
                <Frame label="Connect in one command" aside="OAuth 2.1 · Zero API keys" className="h-full flex flex-col">
                  <figure>
                    <figcaption id="mcp-cmd-caption" className="sr-only">MCP connection command</figcaption>
                    <pre
                      role="region"
                      aria-labelledby="mcp-cmd-caption"
                      tabIndex={0}
                      className="rounded-xl border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 px-3.5 py-3 text-xs leading-relaxed overflow-x-auto"
                    >
                      <code className="text-neutral-900 dark:text-neutral-100">
                        <span className="text-pine dark:text-sage-dark font-semibold select-none">$ </span>
                        claude mcp add --transport http autome https://your-autome-host.example/api/mcp
                      </code>
                    </pre>
                  </figure>
                  <div className="mt-4 flex flex-wrap gap-1.5">
                    {MCP_CLIENTS.map((client) => (
                      <span
                        key={client}
                        className="rounded-full border border-neutral-200 dark:border-neutral-800 px-2.5 py-1 text-[11px] font-medium text-neutral-700 dark:text-neutral-200"
                      >
                        {client}
                      </span>
                    ))}
                  </div>
                  <p className="prose-body !max-w-none mt-auto pt-5 text-[15px] text-neutral-600 dark:text-neutral-300">
                    Queries run on your own AI subscription. Your genome stays normalized, APOE-gated, and portable as models improve.
                  </p>
                </Frame>
              </div>
              <div className="min-w-0 lg:col-span-5">
                <Frame label="Verified tool surface" aside="Structured tools + SQL" className="h-full flex flex-col">
                  <div className={MICRO_LABEL}>Core health &amp; genomic tools</div>
                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {MCP_TOOLS.map((tool) => (
                      <code
                        key={tool}
                        className="rounded-lg border border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950 px-2.5 py-1 text-[11px] text-neutral-800 dark:text-neutral-200"
                      >
                        {tool}
                      </code>
                    ))}
                  </div>
                  <p className="prose-body !max-w-none mt-auto pt-5 border-t border-neutral-100 dark:border-neutral-800 text-[15px] text-neutral-600 dark:text-neutral-300">
                    Every tool call enforces per-account scoping and APOE consent gates before returning a single byte, with Postgres RLS on read-only SQL.
                  </p>
                </Frame>
              </div>
            </div>
          </div>
        </section>

        {/* Comparison Table */}
        <section id="compare" data-section="Compare" className="scroll-mt-20 border-t border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black py-24 sm:py-28">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <div className="max-w-2xl">
              <div className={SECTION_LABEL}>How it compares</div>
              <h2 className="mt-4 text-2xl sm:text-3xl font-bold tracking-tight leading-tight">
                What neither SNP dumps nor AI chat apps do.
              </h2>
            </div>

            <div
              tabIndex={0}
              role="region"
              aria-labelledby="compare-table-caption"
              style={compareVars}
              className="compare-table-wrap mt-10 rounded-2xl border border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black p-4 sm:p-6"
            >
              <table className="compare-table text-left text-xs">
                <caption id="compare-table-caption" className="sr-only">
                  Comparison of Autome, Promethease and local chip tools, and ChatGPT or Claude Health
                </caption>
                <thead>
                  <tr>
                    <th scope="col" className="py-3 pr-4 bg-white dark:bg-black text-[10px] uppercase tracking-[0.16em] text-neutral-500 dark:text-neutral-400 font-semibold">
                      Capability
                    </th>
                    <th scope="col" className="py-3 px-4 bg-white dark:bg-black text-[10px] uppercase tracking-[0.16em] text-pine dark:text-sage-dark font-semibold">
                      Autome
                    </th>
                    <th scope="col" className="py-3 px-4 bg-white dark:bg-black text-[10px] uppercase tracking-[0.16em] text-neutral-500 dark:text-neutral-400 font-semibold">
                      Promethease / Chip tools
                    </th>
                    <th scope="col" className="py-3 pl-4 bg-white dark:bg-black text-[10px] uppercase tracking-[0.16em] text-neutral-500 dark:text-neutral-400 font-semibold">
                      ChatGPT / Claude Health
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {COMPARISON_ROWS.map((row) => (
                    <tr key={row.capability}>
                      <th
                        scope="row"
                        className="py-3.5 pr-4 bg-white dark:bg-black font-medium text-neutral-900 dark:text-neutral-100 align-top"
                      >
                        {row.capability}
                      </th>
                      <td className={`py-3.5 px-4 font-medium align-top ${verdictClass(row.autome.tone)}`}>
                        {row.autome.text}
                      </td>
                      <td className={`py-3.5 px-4 align-top ${verdictClass(row.promethease.tone)}`}>
                        {row.promethease.text}
                      </td>
                      <td className={`py-3.5 pl-4 align-top ${verdictClass(row.aiHealth.tone)}`}>
                        {row.aiHealth.text}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>

        {/* Between Blood Tests — the daily retention loop */}
        <section id="daily" data-section="Between blood tests" className="scroll-mt-20 border-t border-neutral-200 dark:border-neutral-800 bg-neutral-100/80 dark:bg-neutral-900/70 py-24 sm:py-28">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <div className="max-w-2xl">
              <div className={SECTION_LABEL}>Between blood tests</div>
              <h2 className="mt-4 text-2xl sm:text-3xl font-bold tracking-tight leading-tight">
                Your genes set the baseline. Daily tracking tells you what actually moves the numbers.
              </h2>
              <p className="prose-body mt-5 text-[17px] text-neutral-600 dark:text-neutral-300">
                Blood panels happen a few times a year. Autome keeps nutrition, workouts, wearables, supplements, and daily notes in the same private record — so when the next lab PDF lands, you and your AI know which intervention worked.
              </p>
            </div>

            <div className="mt-10 grid grid-cols-1 lg:grid-cols-12 gap-6 items-stretch">
              <div className="min-w-0 lg:col-span-6">
                <TimelineVisual />
              </div>
              <div className="min-w-0 lg:col-span-6">
                <Frame label="Daily record · Same platform" aside="Queryable via MCP" className="h-full flex flex-col">
                  <ul className="divide-y divide-neutral-100 dark:divide-neutral-800 -my-2 flex-1 flex flex-col justify-center">
                    {DAILY_RECORD_ROWS.map((row) => (
                      <li key={row.module} className="py-3.5 first:pt-2 last:pb-2">
                        <div className="flex flex-wrap items-baseline justify-between gap-2">
                          <div className="flex flex-wrap items-baseline gap-2 min-w-0">
                            <span className="text-xs font-bold text-neutral-900 dark:text-white">{row.module}</span>
                            <span className="text-[10px] uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
                              {row.aside}
                            </span>
                          </div>
                          <span className={`text-xs font-medium uppercase tracking-[0.1em] shrink-0 ${verdictClass(row.tone)}`}>
                            {row.verdict}
                          </span>
                        </div>
                        <div className="mt-1 text-xs font-medium tabular-nums text-neutral-800 dark:text-neutral-200">
                          {row.headline}
                        </div>
                        <p className="prose-body !max-w-none mt-1.5 text-[15px] text-neutral-600 dark:text-neutral-300">
                          {row.detail}
                        </p>
                      </li>
                    ))}
                  </ul>
                </Frame>
              </div>
            </div>

            <div className="mt-12 grid sm:grid-cols-2 lg:grid-cols-4 gap-8 lg:gap-10">
              {DAILY_PILLARS.map((item) => (
                <div key={item.title} className="border-t border-neutral-300/80 dark:border-neutral-700/80 pt-5">
                  <div className="text-[11px] uppercase tracking-[0.18em] font-semibold text-pine dark:text-sage-dark">
                    {item.title}
                  </div>
                  <p className="prose-body mt-3 text-[15px] text-neutral-700 dark:text-neutral-300">
                    {item.body}
                  </p>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* Privacy & Trust */}
        <section id="privacy" data-section="Privacy" className="scroll-mt-20 border-t border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black py-24 sm:py-28">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <div className="max-w-2xl">
              <div className={SECTION_LABEL}>Privacy &amp; Ownership</div>
              <h2 className="mt-4 text-2xl sm:text-3xl font-bold tracking-tight leading-tight">
                Built for people who deleted their 23andMe account.
              </h2>
              <p className="prose-body mt-5 text-[17px] text-neutral-600 dark:text-neutral-300">
                Your DNA is not a monetization strategy. Paid by subscription, strictly scoped per account, and permanently deletable when you choose.
              </p>
            </div>

            <div className="mt-12 grid sm:grid-cols-2 lg:grid-cols-4 gap-8 lg:gap-10">
              {PRIVACY_PILLARS.map((item) => (
                <div key={item.title} className="border-t border-neutral-200 dark:border-neutral-800 pt-5">
                  <div className="text-[11px] uppercase tracking-[0.18em] font-semibold text-pine dark:text-sage-dark">
                    {item.title}
                  </div>
                  <p className="prose-body mt-3 text-[15px] text-neutral-700 dark:text-neutral-300">
                    {item.body}
                  </p>
                </div>
              ))}
            </div>

            {/* Native exclusive <details> FAQ */}
            <section aria-label="Frequently asked questions" className="gtm-faq mt-16 max-w-3xl border-t border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-200 dark:divide-neutral-800">
              {FAQS.map((item) => (
                <details key={item.q} name="gtm-faq" className="py-4">
                  <summary className="cursor-pointer flex items-baseline justify-between gap-4 text-sm font-semibold text-neutral-900 dark:text-neutral-100">
                    <span>{item.q}</span>
                  </summary>
                  <p className="prose-body !max-w-none mt-3 text-[15px] text-neutral-600 dark:text-neutral-300">
                    {item.a}
                  </p>
                </details>
              ))}
            </section>
          </div>
        </section>

        {/* Supported files */}
        <section data-section="Supported inputs" className="border-t border-neutral-200 dark:border-neutral-800 bg-neutral-100/80 dark:bg-neutral-900/70 py-24 sm:py-28">
          <div className="max-w-6xl mx-auto px-4 sm:px-6">
            <div className={SECTION_LABEL}>Supported files &amp; sync</div>
            <h2 className="mt-4 text-2xl sm:text-3xl font-bold tracking-tight leading-tight max-w-2xl">
              Bring the files already sitting on your hard drive.
            </h2>
            <div className="mt-10 grid sm:grid-cols-2 lg:grid-cols-4 gap-px bg-neutral-200 dark:bg-neutral-800 rounded-2xl overflow-hidden border border-neutral-200 dark:border-neutral-800">
              {SUPPORTED_INPUTS.map((item) => (
                <div key={item.name} className="bg-white dark:bg-black p-6 flex flex-col">
                  <div className="text-sm font-bold leading-tight">{item.name}</div>
                  <div className={`${MICRO_LABEL} mt-1.5`}>{item.format}</div>
                  <p className="prose-body mt-4 text-[15px] text-neutral-600 dark:text-neutral-300">
                    {item.detail}
                  </p>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* Closing CTA */}
        <section data-section="Get started" className="border-t border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black py-24 sm:py-28">
          <div className="max-w-3xl mx-auto px-4 sm:px-6 text-center flex flex-col items-center">
            <AutomeMark strokeWidth={1.3} className="w-10 h-10 text-pine dark:text-neutral-50" />
            <h2 className="mt-6 text-2xl sm:text-3xl font-bold tracking-tight [text-wrap:balance]">
              Your genome deserves better than a 2008 SNP dump.
            </h2>
            <p className="prose-body mt-4 text-[17px] text-neutral-600 dark:text-neutral-300">
              Bring your VCF or 23andMe export and your last few lab PDFs. Keep your full health record, and wire it into any AI.
            </p>
            <div className="mt-8 flex flex-col sm:flex-row items-center justify-center gap-3 w-full sm:w-auto">
              <button
                type="button"
                onClick={signIn('footer')}
                className="w-full sm:w-auto inline-flex items-center justify-center px-6 py-3 rounded-full bg-pine hover:bg-pine-hover dark:bg-pine-dark dark:hover:bg-pine-darkHover text-neutral-50 text-sm font-medium transition-colors"
              >
                Get started with Google
              </button>
              {!IS_NATIVE && (
                <a href="/demo" onClick={() => track('landing_demo_clicked', { placement: 'footer' }, { beacon: true })}
                  className="w-full sm:w-auto inline-flex items-center justify-center px-5 py-3 rounded-full border border-neutral-900 dark:border-white bg-white/80 dark:bg-black/80 text-neutral-900 dark:text-white text-sm font-medium hover:bg-neutral-100 dark:hover:bg-neutral-900 transition-colors"
                >
                  Explore a demo
                </a>
              )}
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-neutral-200 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-950">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 py-6 flex flex-col gap-3">
          <p className="text-[11px] leading-relaxed text-neutral-500 dark:text-neutral-400 text-center sm:text-left">
            Autome is not a medical provider and does not provide medical advice, diagnosis, or treatment. Always consult a qualified physician before making any health or medication decision.
          </p>
          <div className="flex flex-row items-center justify-center sm:justify-between gap-2 sm:gap-3 text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            <span>Autome</span>
            <span className="sm:hidden text-neutral-400 dark:text-neutral-600" aria-hidden="true">·</span>
            <div className="flex items-center gap-5">
              <button
                type="button"
                onClick={toggleTheme}
                className="hidden sm:inline-flex items-center gap-1.5 hover:text-neutral-900 dark:hover:text-white transition-colors"
              >
                <span>Theme: {theme}</span>
                <kbd className="px-1.5 py-0.5 rounded border border-neutral-200 dark:border-neutral-800 text-[10px]">T</kbd>
              </button>
              <Link to="/privacy" className="hover:opacity-60">Privacy</Link>
              <Link to="/terms" className="hover:opacity-60">Terms</Link>
            </div>
          </div>
        </div>
      </footer>
    </div>
  )
}
