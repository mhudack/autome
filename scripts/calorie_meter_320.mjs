// The calorie meter's header at the narrowest phone width (HUD-458) and at a
// desktop width (HUD-479), on the
// real app with its built CSS. Run through scripts/screenshot.sh:
//
//   SHOT_DRIVER=calorie_meter_320.mjs scripts/screenshot.sh --signed-in [out-dir]
//
// The seeded person is real; only the figures this header reads are
// replaced, with deliberately wide synthetic ones, so the longest header the
// meter can draw is what gets measured. Exits non-zero on overflow or a
// header that doesn't say what it should.
import { createRequire } from 'node:module'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const toolDir = process.env.AUTOME_SHOTS_DIR || `${process.env.HOME}/.local/share/autome-shots`
const { chromium } = createRequire(join(toolDir, 'package.json'))('playwright')
const [base, out] = process.argv.slice(2)
const cookie = process.env.SHOT_COOKIE
mkdirSync(out, { recursive: true })

let failed = 0
const check = (name, ok, detail = '') => {
  console.log(`  ${ok ? 'ok  ' : 'FAIL'} ${name}${ok ? '' : `  ${detail}`}`)
  if (!ok) failed++
}

// A phone shows the short label on its own line, left aligned under the
// goal; from sm up the long label sits on the goal's line, flush right
// (HUD-479). Alignment is measured on the text itself: the phone frame is
// basis-full, so its box spans the row whatever its text-align.
const VIEWPORTS = [
  { width: 320, want: '12,345 EOD Estimate · 8,888 Active', phone: true },
  { width: 1024, want: '12,345 End of Day Goal Estimate · 8,888 Active', phone: false },
]
const browser = await chromium.launch()
for (const { width, want, phone } of VIEWPORTS) {
  for (const colorScheme of ['light', 'dark']) {
    const ctx = await browser.newContext({ viewport: { width, height: 800 }, colorScheme, deviceScaleFactor: 2 })
    await ctx.addCookies([{ name: 'fulldna_session', value: cookie, url: base, httpOnly: true }])
    const page = await ctx.newPage()
    await page.route('**/energy-balance*', async (route) => {
      const res = await route.fetch()
      const body = await res.json()
      body.goal.end_of_day_goal_estimate = 12345
      body.burn.total_calories = 14567
      body.burn.active_calories = 8888
      await route.fulfill({ response: res, json: body })
    })
    for (const route of ['/', '/food']) {
      await page.goto(base + route, { waitUntil: 'networkidle' })
      const aside = page.locator('[data-meter-aside]').first()
      await aside.waitFor({ timeout: 15000 })
      await page.waitForTimeout(400)
      const text = (await aside.innerText()).replace(/\s+/g, ' ').trim()
      const box = await aside.boundingBox()
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
      const left = await aside.evaluate((el) => el.previousElementSibling.textContent)
      const geo = await aside.evaluate((el) => {
        const range = document.createRange()
        range.selectNodeContents(el)
        return {
          text: range.getBoundingClientRect().toJSON(),
          goal: el.previousElementSibling.getBoundingClientRect().toJSON(),
          row: el.parentElement.getBoundingClientRect().toJSON(),
        }
      })
      const label = `${route} ${width}px ${colorScheme}`
      check(`${label}: the frame reads as specified`, text === want, text)
      check(`${label}: total burn parenthetical on the left`, /\(14,567 Total Burn\)/.test(left), left)
      check(`${label}: no horizontal overflow`, overflow <= 0, `+${overflow}px`)
      check(`${label}: the frame stays on screen`, box.x >= 0 && box.x + box.width <= width, JSON.stringify(box))
      if (phone) {
        check(`${label}: on its own line, under the goal`, geo.text.top >= geo.goal.bottom - 1,
          `${geo.text.top} vs ${geo.goal.bottom}`)
        check(`${label}: text left aligned with the goal`, Math.abs(geo.text.left - geo.goal.left) <= 1,
          `${geo.text.left} vs ${geo.goal.left}`)
      } else {
        check(`${label}: on the goal's line`, geo.text.top < geo.goal.bottom, `${geo.text.top} vs ${geo.goal.bottom}`)
        check(`${label}: text flush right`, Math.abs(geo.text.right - geo.row.right) <= 1,
          `${geo.text.right} vs ${geo.row.right}`)
      }
      await aside.evaluate((el) => el.closest('div').scrollIntoView({ block: 'center' }))
      await page.screenshot({ path: join(out, `meter-${route === '/' ? 'dashboard' : 'food'}-${width}-${colorScheme}.png`) })
    }
    await ctx.close()
  }
}
await browser.close()
if (failed) {
  console.log(`${failed} failed`)
  process.exit(1)
}
console.log('all passed')
