import { Component, type ErrorInfo, type ReactNode } from 'react'

interface Props {
  /** Changing this resets the boundary — pass the route key so navigating
   * away from a broken page clears the error instead of sticking. */
  resetKey?: string
  children: ReactNode
}

interface State {
  error: Error | null
  stack: string | null
}

/**
 * Without a boundary, any error thrown while rendering a page unmounts the
 * whole React tree and leaves a blank white screen — which on a TestFlight
 * build is nearly impossible to diagnose, since there's no console to look
 * at. This catches the error, keeps the surrounding chrome alive so you can
 * navigate away, and prints the message and component stack on screen.
 */
export class PageErrorBoundary extends Component<Props, State> {
  state: State = { error: null, stack: null }

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // Also log it, so it shows up in Safari's Web Inspector when attached.
    console.error('[page error]', error, info.componentStack)
    this.setState({ stack: info.componentStack ?? null })
  }

  componentDidUpdate(prev: Props) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null, stack: null })
    }
  }

  render() {
    const { error, stack } = this.state
    if (!error) return this.props.children

    const detail = [
      `${error.name}: ${error.message}`,
      error.stack ? `\n${error.stack}` : '',
      stack ? `\nComponent stack:${stack}` : '',
    ].join('')

    return (
      <div className="rounded-lg border border-red-300 dark:border-red-800 bg-red-50 dark:bg-red-950/40 p-4">
        <h2 className="text-lg font-semibold text-red-800 dark:text-red-200">
          This page failed to render
        </h2>
        <p className="mt-1 text-sm text-red-700 dark:text-red-300">
          The rest of the app still works — use the nav to go elsewhere.
        </p>
        <pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap break-words rounded bg-white/70 dark:bg-black/30 p-3 text-xs text-red-900 dark:text-red-200">
          {detail}
        </pre>
        <button
          onClick={() => {
            void navigator.clipboard?.writeText(detail).catch(() => {})
          }}
          className="mt-3 rounded border border-red-400 dark:border-red-700 px-3 py-1.5 text-sm text-red-800 dark:text-red-200"
        >
          Copy error
        </button>
      </div>
    )
  }
}
