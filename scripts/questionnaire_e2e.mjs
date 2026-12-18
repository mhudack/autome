// The questionnaire flow in a real browser against the real backend (HUD-303).
// Run through scripts/screenshot.sh, which builds and serves the app signed in:
//
//   SHOT_DRIVER=questionnaire_e2e.mjs scripts/screenshot.sh --signed-in [out-dir]
//
// Skips two PHQ-9 items, reaches the end, taps Submit (which must jump to the
// first gap and say so), checks the answers survive a reload, fills the gaps,
// submits, and screenshots the mid-way and after-Submit states at 390px and
// desktop width. Exits non-zero on the first thing that is wrong.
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

const browser = await chromium.launch()
for (const [label, width, height] of [['phone', 390, 844], ['desktop', 1280, 800]]) {
  console.log(label)
  const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: 'light' })
  await ctx.addCookies([{ name: 'fulldna_session', value: cookie, url: base, httpOnly: true }])
  const page = await ctx.newPage()
  const open = async () => {
    await page.goto(`${base}/mood`, { waitUntil: 'networkidle' })
    await page.getByRole('button', { name: 'Low mood check', exact: true }).click()
    await page.getByTestId('q-dot-1').waitFor()
  }
  const answered = () => page.locator('[data-testid^="q-dot-"][data-answered="true"]').count()
  const answerCurrent = async (v) => { await page.getByTestId(`q-option-${v}`).click(); await page.waitForTimeout(150) }

  // Discard any draft from an earlier pass (the desktop run starts clean too).
  await open()
  check('one progress indicator: nine dots, no bar or n/9 counter',
    (await page.locator('[data-testid^="q-dot-"]').count()) === 9 && (await page.getByText(/^\d\/9$/).count()) === 0)

  // Answer 1, 2, 4, 6, 7, 8, 9; skip 3 and 5.
  for (const q of [1, 2]) { await page.getByTestId(`q-dot-${q}`).click(); await answerCurrent(1) }
  for (const q of [4, 6, 7, 8, 9]) { await page.getByTestId(`q-dot-${q}`).click(); await answerCurrent(2) }
  check('seven answered, two open', (await answered()) === 7)
  await page.getByTestId('q-dot-3').click()
  await page.screenshot({ path: join(out, `phq9-midway-${width}.png`), fullPage: true })

  // A reload brings every saved answer back, and opens on the first gap.
  await open()
  check('reload keeps all seven answers', (await answered()) === 7)
  check('reload opens on the first unanswered item', (await page.getByText('Question 3 of 9').count()) === 1)

  // Submit with gaps: tappable, jumps to the first gap, says which.
  await page.getByTestId('q-dot-9').click()
  const submit = page.getByTestId('q-submit')
  check('Submit is enabled with gaps', await submit.isEnabled())
  await submit.click()
  check('Submit jumps to the first unanswered item', (await page.getByText('Question 3 of 9').count()) === 1)
  check('message names both gaps', (await page.getByTestId('gap-message').innerText()) === 'Answer questions 3 and 5 to submit')
  await page.screenshot({ path: join(out, `phq9-after-submit-${width}.png`), fullPage: true })

  await answerCurrent(0)
  check('message narrows to the one remaining gap',
    (await page.getByTestId('gap-message').innerText()) === 'Answer question 5 to submit')
  await page.getByTestId('q-dot-5').click()
  await answerCurrent(3)
  check('all nine answered, no message', (await answered()) === 9 && (await page.getByTestId('gap-message').count()) === 0)
  await page.getByTestId('q-dot-9').click()
  await page.getByTestId('q-submit').click()
  await page.getByText('Low mood check complete').waitFor()
  check('submits successfully', true)

  // The draft is gone: reopening starts blank.
  await open()
  check('after submit the next PHQ-9 starts blank', (await answered()) === 0)
  await ctx.close()
}
await browser.close()
if (failed) { console.log(`\n${failed} FAILED`); process.exit(1) }
console.log('\nall passed')
