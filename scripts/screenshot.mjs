// Screenshot routes at phone and desktop width, light and dark (HUD-228).
// Run through scripts/screenshot.sh, which builds and serves the app; this
// file only drives the browser. Playwright lives outside the repo, in
// $AUTOME_SHOTS_DIR (devbox/setup.sh installs it), so nothing is added to
// frontend/node_modules, which every worktree shares.
//
//   node scripts/screenshot.mjs <base-url> <out-dir> [route ...]
import { createRequire } from 'node:module'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const toolDir = process.env.AUTOME_SHOTS_DIR || `${process.env.HOME}/.local/share/autome-shots`
const { chromium } = createRequire(join(toolDir, 'package.json'))('playwright')

const [base, out, ...args] = process.argv.slice(2)
const cookie = process.env.SHOT_COOKIE
const routes = args.length ? args : cookie ? [
  '/', '/habits', '/mood', '/supplements', '/scales', '/food', '/workouts', '/glp1',
  '/oura', '/blood', '/settings', '/actions', '/wiki',
] : [
  '/', '/login', '/waitlist', '/privacy', '/terms',
  '/demo', '/demo/labs', '/demo/genome', '/demo/answers', '/demo/training', '/demo/journal',
]
const viewports = (process.env.SHOT_VIEWPORTS || '375x812,1280x800').split(',')
const schemes = (process.env.SHOT_SCHEMES || 'light,dark').split(',')

mkdirSync(out, { recursive: true })
// SHOT_CHROME=/usr/bin/google-chrome-stable uses an installed Chrome where
// Playwright's own download isn't available (e.g. linux-arm64 laptops).
const browser = await chromium.launch(process.env.SHOT_CHROME ? { executablePath: process.env.SHOT_CHROME } : {})
for (const vp of viewports) {
  const [width, height] = vp.split('x').map(Number)
  for (const colorScheme of schemes) {
    const ctx = await browser.newContext({ viewport: { width, height }, colorScheme, deviceScaleFactor: 1 })
    if (cookie) await ctx.addCookies([{ name: 'fulldna_session', value: cookie, url: base, httpOnly: true }])
    const page = await ctx.newPage()
    for (const route of routes) {
      await page.goto(base + route, { waitUntil: 'networkidle' })
      await page.waitForTimeout(400) // charts animate in
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
      const name = `${cookie ? 'in_' : ''}${route.replace(/^\/$/, 'root').replace(/^\//, '').replace(/\//g, '_')}-${width}-${colorScheme}.png`
      await page.screenshot({ path: join(out, name), fullPage: true })
      console.log(`${name}${overflow > 0 ? `  OVERFLOW +${overflow}px` : ''}`)
    }
    await ctx.close()
  }
}
await browser.close()
