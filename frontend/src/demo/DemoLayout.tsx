import { useEffect, useRef, type ReactNode } from 'react'
import { NavLink, useLocation } from 'react-router-dom'
import { togglePillCls } from '../components/common/controls'
import { AutomeWordmark } from '../components/common/AutomeMark'
import { demoTrack } from './analytics'

/**
 * The demo's frame (HUD-30): the public page's header, a banner that says
 * whose data this is, the demo's screens as pills, and the way in.
 *
 * The banner is part of the frame, not a notice: it can't be dismissed and
 * it is on every screen (D-11). Links that leave the demo are plain anchors,
 * so leaving is a full page load and nothing from the demo comes along
 * (D-09, D-16).
 */

export const BANNER_TEXT = 'Sample data for a made-up person.'

const SCREENS: { to: string; label: string; end?: boolean }[] = [
  { to: '/demo', label: 'Dashboard', end: true },
  { to: '/demo/training', label: 'Workouts' },
  { to: '/demo/labs', label: 'Labs' },
  { to: '/demo/genome', label: 'DNA' },
  { to: '/demo/journal', label: 'Wiki' },
  { to: '/demo/answers', label: 'AI answers' },
]

const INK_PILL =
  'px-3 py-1.5 rounded-full text-[10px] sm:text-[11px] uppercase tracking-[0.14em] font-medium ' +
  'bg-neutral-900 dark:bg-white text-white dark:text-black hover:opacity-80'

/** A way out of the demo. A full navigation that carries nothing: no query,
 *  no state, no prefilled address (D-16). */
export function SignUpLink({ placement, target, className, children }: {
  placement: string; target: '/waitlist' | '/login'; className: string; children: ReactNode
}) {
  return (
    <a href={target} className={className}
      onClick={() => demoTrack('demo_signup_clicked', { placement, target: target.slice(1) }, { beacon: true })}>
      {children}
    </a>
  )
}

export function DemoLayout({ name, firstName, children }: { name: string | null; firstName: string | null; children: ReactNode }) {
  // On a phone the pills scroll sideways and the later screens start off the
  // edge; bring the current one into view so it's clear where you are.
  const { pathname } = useLocation()
  const pills = useRef<HTMLDivElement>(null)
  useEffect(() => {
    // After the webfont lands: the pills' widths change when it does.
    void document.fonts.ready.then(() => {
      pills.current?.querySelector('[aria-current="page"]')
        ?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    })
  }, [pathname])

  return (
    <div className="min-h-screen flex flex-col bg-neutral-50 dark:bg-neutral-950 text-neutral-900 dark:text-neutral-50">
      <div className="sticky top-0 z-20">
        <header className="border-b border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-14 sm:h-16 flex items-center justify-between gap-3">
            <a href="/" className="flex items-center min-w-0">
              <AutomeWordmark />
            </a>
            <div className="flex items-center gap-3 shrink-0">
              <SignUpLink placement="header" target="/login" className={INK_PILL}>
                Get started
              </SignUpLink>
            </div>
          </div>
        </header>
        {/* D-11: on every screen, never dismissible. */}
        <div role="note" data-demo-banner
          className="border-b border-neutral-900 dark:border-white bg-neutral-900 dark:bg-white text-white dark:text-black">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-1.5 flex items-center justify-between gap-3 text-[11px] uppercase tracking-[0.14em]">
            {/* On a phone the name joins the sentence; there's no room for two. */}
            <span className="font-semibold sm:hidden">
              {firstName ? `${BANNER_TEXT.slice(0, -1)}: ${firstName}.` : BANNER_TEXT}
            </span>
            <span className="font-semibold hidden sm:inline">{BANNER_TEXT}</span>
            {name && <span className="hidden sm:inline truncate">{name}</span>}
          </div>
        </div>
      </div>

      <nav className="w-full max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 pt-4">
        <div ref={pills} className="flex items-center gap-2 overflow-x-auto pb-1">
          {SCREENS.map(s => (
            <NavLink key={s.to} to={s.to} end={s.end} className={({ isActive }) => togglePillCls(isActive)}>
              {s.label}
            </NavLink>
          ))}
        </div>
      </nav>

      {/* min-h-screen reserves the vertical scrollbar and keeps the footer below
          the fold while the demo JSON loads, avoiding a ~0.68 CLS jump. */}
      <main className="flex-1 w-full min-h-screen max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-4 sm:py-6">{children}</main>

      <footer className="border-t border-neutral-200 dark:border-neutral-800 bg-white dark:bg-black">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <SignUpLink placement="footer" target="/login" className={INK_PILL}>Get started</SignUpLink>
          </div>
          <span className="flex gap-4 text-xs uppercase tracking-[0.14em] text-neutral-500 dark:text-neutral-400">
            <a href="/privacy" className="hover:opacity-60">Privacy</a>
            <a href="/terms" className="hover:opacity-60">Terms</a>
          </span>
        </div>
      </footer>
    </div>
  )
}
