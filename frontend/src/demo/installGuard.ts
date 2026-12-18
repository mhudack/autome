/**
 * Installs the demo's network guard as a side effect of being imported
 * (HUD-30, D-09; security review S2). It is the first import in main.tsx,
 * and ES modules run their imports in order, so on a demo page the guard is
 * in place before any other module of the app has run a line, whatever
 * those modules do when they load.
 *
 * Demo mode is the path this page loaded at, on the web only (D-17), never
 * stored state.
 */
import { IS_NATIVE } from '../lib/config'
import { installDemoFetch, isDemoPath } from './demoFetch'

export const DEMO_PAGE = !IS_NATIVE && isDemoPath(window.location.pathname)

if (DEMO_PAGE) installDemoFetch()
