/**
 * The Autome mark: Direction 4A — Minimal Biometric Contour.
 *
 * Three concentric rounded-cap contour arcs exiting toward lower-left (~7:30),
 * drawn in a 24-unit coordinate box and inheriting `currentColor`. Shared by
 * Layout, Login, DemoLayout, Waitlist, and LoadingSpinner so the mark never
 * drifts across surfaces. Kept free of chart/recharts imports so the signed-out
 * landing page stays inside the first bundle (THEME.md "Mark").
 */
export const AUTOME_MARK_PATHS = [
  'M 2.8 12.2 A 9.2 9.2 0 1 1 13.1 21.14',
  'M 4.1 16.7 C 5.3 15.3, 5.4 13.6, 5.4 12 A 6.6 6.6 0 1 1 16.66 16.66 C 15.2 18.12, 12.3 18.3, 10.5 21.04',
  'M 6.1 19.04 C 7.7 17.2, 8.1 15, 8.1 12 A 3.9 3.9 0 1 1 14.76 14.76 C 13.3 16.22, 9.9 16.5, 8.1 20.3',
] as const

interface AutomeMarkProps {
  className?: string
  strokeWidth?: number
}

export function AutomeMark({ className = 'w-6 h-6', strokeWidth = 1.3 }: AutomeMarkProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {AUTOME_MARK_PATHS.map((d) => (
        <path key={d} d={d} />
      ))}
    </svg>
  )
}

/**
 * Exact Plus Jakarta Sans (wght=400, -0.025em tracking) vector outlines for the
 * lowercase `autome` wordmark, extracted directly from the brand font so the
 * wordmark renders identically with zero webfont payload (~59 KB saved).
 */
export const AUTOME_WORDMARK_PATH =
  'M4.07 15.46Q2.9 15.46 1.98 15.01Q1.06 14.56 0.53 13.78Q0 12.99 0 11.98Q0 11.02 0.41 10.22Q0.83 9.43 1.7 8.88Q2.58 8.33 3.93 8.1L8.76 7.29V8.86L4.35 9.59Q3.01 9.82 2.43 10.44Q1.84 11.06 1.84 11.91Q1.84 12.74 2.5 13.32Q3.15 13.89 4.19 13.89Q5.45 13.89 6.39 13.35Q7.34 12.81 7.87 11.89Q8.39 10.97 8.39 9.84V6.72Q8.39 5.61 7.59 4.92Q6.79 4.23 5.5 4.23Q4.37 4.23 3.52 4.8Q2.67 5.36 2.25 6.26L0.69 5.4Q1.03 4.62 1.78 3.98Q2.53 3.33 3.5 2.96Q4.46 2.58 5.5 2.58Q6.85 2.58 7.9 3.11Q8.95 3.63 9.53 4.57Q10.12 5.5 10.12 6.72V15.18H8.39V12.72L8.65 12.97Q8.33 13.66 7.65 14.23Q6.97 14.79 6.06 15.12Q5.15 15.46 4.07 15.46Z M17.46 15.46Q16.17 15.46 15.11 14.85Q14.05 14.24 13.44 13.14Q12.83 12.05 12.83 10.63V2.85H14.56V10.42Q14.56 11.41 14.96 12.16Q15.36 12.9 16.09 13.32Q16.81 13.73 17.76 13.73Q18.7 13.73 19.43 13.31Q20.17 12.88 20.59 12.09Q21 11.29 21 10.19V2.85H22.72V15.18H21V12.79L21.39 12.88Q20.95 14.08 19.89 14.77Q18.84 15.46 17.46 15.46Z M30.41 15.32Q28.75 15.32 27.85 14.35Q26.96 13.39 26.96 11.59V4.58H24.68V2.85H25.25Q26.04 2.85 26.5 2.33Q26.96 1.82 26.96 1.04V0H28.68V2.85H31.39V4.58H28.68V11.59Q28.68 12.21 28.86 12.68Q29.05 13.16 29.5 13.43Q29.95 13.71 30.7 13.71Q30.89 13.71 31.14 13.68Q31.39 13.66 31.58 13.64V15.18Q31.3 15.25 30.96 15.28Q30.61 15.32 30.41 15.32Z M39.35 15.46Q37.61 15.46 36.18 14.62Q34.75 13.78 33.91 12.32Q33.07 10.86 33.07 8.99Q33.07 7.15 33.9 5.7Q34.73 4.26 36.14 3.42Q37.56 2.58 39.35 2.58Q41.15 2.58 42.56 3.4Q43.98 4.23 44.79 5.68Q45.61 7.13 45.61 8.99Q45.61 10.88 44.76 12.34Q43.91 13.8 42.49 14.63Q41.08 15.46 39.35 15.46ZM39.35 13.73Q40.59 13.73 41.6 13.11Q42.6 12.49 43.18 11.41Q43.77 10.33 43.77 8.99Q43.77 7.66 43.18 6.6Q42.6 5.54 41.6 4.92Q40.59 4.3 39.35 4.3Q38.11 4.3 37.11 4.92Q36.11 5.54 35.51 6.6Q34.91 7.66 34.91 8.99Q34.91 10.33 35.51 11.41Q36.11 12.49 37.11 13.11Q38.11 13.73 39.35 13.73Z M48.07 15.18V2.85H49.8V5.2L49.52 4.85Q50.02 3.77 51.03 3.17Q52.03 2.58 53.22 2.58Q54.65 2.58 55.8 3.38Q56.95 4.19 57.43 5.47L56.95 5.5Q57.41 4.07 58.55 3.32Q59.69 2.58 61.06 2.58Q62.31 2.58 63.35 3.17Q64.4 3.77 65.03 4.82Q65.66 5.87 65.66 7.18V15.18H63.94V7.84Q63.94 6.72 63.54 5.93Q63.13 5.15 62.44 4.73Q61.75 4.3 60.86 4.3Q59.98 4.3 59.27 4.73Q58.56 5.15 58.14 5.95Q57.73 6.74 57.73 7.84V15.18H56V7.84Q56 6.72 55.6 5.93Q55.2 5.15 54.51 4.73Q53.82 4.3 52.92 4.3Q52.03 4.3 51.32 4.73Q50.62 5.15 50.21 5.95Q49.8 6.74 49.8 7.84V15.18Z M73.99 15.46Q72.27 15.46 70.87 14.62Q69.48 13.78 68.68 12.3Q67.87 10.83 67.87 8.97Q67.87 7.11 68.66 5.67Q69.44 4.23 70.78 3.4Q72.13 2.58 73.81 2.58Q75.14 2.58 76.19 3.07Q77.23 3.56 77.97 4.4Q78.71 5.24 79.1 6.29Q79.49 7.34 79.49 8.44Q79.49 8.67 79.47 8.96Q79.44 9.25 79.4 9.54H68.98V7.93H78.41L77.58 8.62Q77.79 7.36 77.29 6.36Q76.8 5.36 75.88 4.77Q74.96 4.19 73.81 4.19Q72.66 4.19 71.68 4.78Q70.7 5.38 70.15 6.45Q69.6 7.52 69.71 8.99Q69.6 10.46 70.18 11.56Q70.77 12.65 71.79 13.25Q72.82 13.85 73.99 13.85Q75.35 13.85 76.27 13.2Q77.19 12.56 77.76 11.59L79.23 12.37Q78.87 13.2 78.11 13.9Q77.35 14.61 76.3 15.03Q75.26 15.46 73.99 15.46Z'

interface AutomeWordmarkProps {
  className?: string
}

/**
 * Primary brand lockup: 4A Biometric Contour mark beside lowercase `autome`
 * rendered as crisp inline SVG paths matching Plus Jakarta Sans (400, -0.025em).
 * Inherits foreground colour.
 */
export function AutomeWordmark({ className = '' }: AutomeWordmarkProps) {
  return (
    <span className={`inline-flex items-center gap-2 text-neutral-900 dark:text-neutral-50 ${className}`}>
      <AutomeMark className="h-5 w-5 sm:h-6 sm:w-6 shrink-0" />
      <svg
        className="h-[14.1px] sm:h-[15.5px] w-auto shrink-0"
        viewBox="0 0 79.49 15.46"
        fill="currentColor"
        aria-hidden="true"
      >
        <path d={AUTOME_WORDMARK_PATH} />
      </svg>
      <span className="sr-only">autome</span>
    </span>
  )
}
