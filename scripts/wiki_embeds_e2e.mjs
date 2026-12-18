// YouTube and Google Docs links embed in the wiki, and the page's markdown
// survives editing (HUD-562). Run through scripts/screenshot.sh, which builds
// and serves the app signed in:
//
//   SHOT_DRIVER=wiki_embeds_e2e.mjs scripts/screenshot.sh --signed-in [out-dir]
//
// A markdown page with two bare links and one named link must show two
// frames and keep the named one a link. Typing, pasting a link and typing a
// link must save the bare URLs back unchanged. An outline page embeds a bare
// link in a block. Screenshots at 390 and 1280 with no sideways overflow.
// Exits non-zero on the first thing that is wrong.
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

const DOC = '1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-'
const YT = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42'
const GDOC = `https://docs.google.com/document/d/${DOC}/edit`
const SHEET = `https://docs.google.com/spreadsheets/d/${DOC}/edit#gid=7`
const TYPED = 'https://youtu.be/aqz-KE-bpKQ'
const NAMED = '[the talk](https://youtu.be/dQw4w9WgXcQ)'
const INLINE = 'see https://youtu.be/dQw4w9WgXcQ for details'
const GLUED = 'https://youtu.be/M7lc1UVf-VE'

const browser = await chromium.launch(process.env.SHOT_CHROME ? { executablePath: process.env.SHOT_CHROME } : {})
const ctx = await browser.newContext({ viewport: { width: 1280, height: 1400 }, colorScheme: 'light' })
await ctx.addCookies([{ name: 'fulldna_session', value: cookie, url: base, httpOnly: true }])
// Third-party frames aren't what's under test, and the box may be offline.
await ctx.route(/youtube-nocookie\.com|docs\.google\.com/, (r) =>
  r.fulfill({ status: 200, contentType: 'text/html', body: '<body style="background:#ccc"></body>' }))
const page = await ctx.newPage()

const api = `${base}/api/wiki`
const ok = async (r) => { if (!r.ok()) throw new Error(`${r.url()} -> ${r.status()} ${await r.text()}`); return r.json() }
const hdr = { headers: { Origin: base } }
const content = async (title) => (await ok(await ctx.request.get(`${api}/page/${encodeURIComponent(title)}`))).content

// ── Markdown page ──────────────────────────────────────────────
const doc = `Embeds ${Date.now()}`
await ok(await ctx.request.put(`${api}/page/${encodeURIComponent(doc)}`,
  { data: { content: `intro\n\n${YT}\n\n${NAMED}\n\n${INLINE}\n\n${GDOC}\n\nend` }, ...hdr }))
await page.goto(`${base}/wiki/${encodeURIComponent(doc)}`, { waitUntil: 'networkidle' })
const frames = page.locator('.wiki-doc iframe')
await frames.nth(1).waitFor({ timeout: 15000 })
const srcs = await frames.evaluateAll((fs) => fs.map((f) => f.getAttribute('src')))
check('two bare links embed', srcs.length === 2, JSON.stringify(srcs))
check('YouTube plays from the no-cookie host with its start time',
  srcs[0] === 'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?start=42', srcs[0])
check('the Google Doc shows its preview', srcs[1] === `https://docs.google.com/document/d/${DOC}/preview`, srcs[1])
check('a link with its own words stays a link',
  (await page.locator('.wiki-doc a', { hasText: 'the talk' }).count()) === 1)
check('a link inside a sentence stays a link',
  (await page.locator('.wiki-doc a', { hasText: 'https://youtu.be/dQw4w9WgXcQ' }).count()) === 1)

// Type at the end so the page saves, then paste one link and type another.
await page.getByText('end', { exact: true }).click()
await page.keyboard.press('End')
await page.keyboard.type(' more', { delay: 10 })
await page.keyboard.press('Enter')
await page.evaluate((url) => {
  const dt = new DataTransfer()
  dt.setData('text/plain', url)
  document.querySelector('.ProseMirror').dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }))
}, SHEET)
await page.keyboard.press('Enter')
await page.keyboard.type(`${TYPED} `, { delay: 5 })
await page.waitForTimeout(400)
check('a pasted and a typed link embed too', (await frames.count()) === 4, String(await frames.count()))

// Text typed straight after an embed mustn't run into its address.
await page.keyboard.press('Enter')
await page.evaluate((url) => {
  const dt = new DataTransfer()
  dt.setData('text/plain', url)
  document.querySelector('.ProseMirror').dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }))
}, GLUED)
await page.keyboard.type('more', { delay: 10 })

// Pasted over selected words, a link names them instead of embedding.
await page.getByText('intro', { exact: true }).click()
await page.keyboard.press('Home')
await page.keyboard.press('Shift+End')
check('the word is selected', (await page.evaluate(() => String(window.getSelection()))) === 'intro')
await page.waitForTimeout(250) // ProseMirror picks up the selection on selectionchange
await page.evaluate((url) => {
  const dt = new DataTransfer()
  dt.setData('text/plain', url)
  document.querySelector('.ProseMirror').dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }))
}, TYPED)
await page.waitForTimeout(300)
check('pasting over selected words makes a named link', (await frames.count()) === 5, String(await frames.count()))
await page.locator('h1').first().click()
await page.waitForTimeout(1500)
const saved = await content(doc)
for (const want of [`<${YT}>`, `<${GDOC}>`, `<${SHEET}>`, `<${TYPED}>`, `<${GLUED}>more`, NAMED, 'see <https://youtu.be/dQw4w9WgXcQ> for details', 'end more', `[intro](${TYPED})`]) {
  check(`saved markdown keeps ${want.slice(0, 50)}`, saved.includes(want), JSON.stringify(saved))
}

// Reopen: what was saved embeds the same way.
await page.reload({ waitUntil: 'networkidle' })
await frames.nth(3).waitFor({ timeout: 15000 })
check('reopened page shows the four alone on their lines', (await frames.count()) === 4, String(await frames.count()))
check('the one with text after it is a link to the exact address',
  (await page.locator(`.wiki-doc a[href="${GLUED}"]`).count()) === 1)
await page.screenshot({ path: join(out, 'wiki-embeds-doc-1280.png'), fullPage: true })

// ── Outline page ───────────────────────────────────────────────
const outline = `Outline embeds ${Date.now()}`
const op = `${api}/page/${encodeURIComponent(outline)}`
await ok(await ctx.request.put(op, { data: { content: '' }, ...hdr }))
await ok(await ctx.request.post(`${op}/mode`, { data: { mode: 'outline' }, ...hdr }))
for (const [i, c] of ['first line', YT, `watch ${NAMED}`, INLINE].entries()) {
  await ok(await ctx.request.post(`${op}/blocks`, { data: { position: i, content: c, parent_block_id: null }, ...hdr }))
}
await page.goto(`${base}/wiki/${encodeURIComponent(outline)}`, { waitUntil: 'networkidle' })
await page.locator('.prose-body iframe').first().waitFor({ timeout: 15000 })
check('an outline block embeds its bare link', (await page.locator('.prose-body iframe').count()) === 1)
check('and keeps a named link a link', (await page.locator('a', { hasText: 'the talk' }).count()) === 1)
check('and a link inside a sentence a link', (await page.locator('a', { hasText: 'https://youtu.be/dQw4w9WgXcQ' }).count()) === 1)
await page.screenshot({ path: join(out, 'wiki-embeds-outline-1280.png'), fullPage: true })
// The caption row beside the link edits the block.
const row = page.locator('.prose-body iframe').first().locator('xpath=ancestor::span[1]/following-sibling::span[1]')
const box = await row.boundingBox()
await page.mouse.click(box.x + box.width - 10, box.y + box.height / 2)
const ta = page.locator('textarea').first()
await ta.waitFor({ timeout: 5000 }).catch(() => {})
check('clicking beside the caption edits the embed block',
  (await ta.count()) === 1 && (await ta.inputValue()) === YT, (await ta.count()) ? await ta.inputValue() : 'no textarea')
await page.keyboard.press('Escape')

// ── Phone width ────────────────────────────────────────────────
await page.setViewportSize({ width: 390, height: 844 })
for (const [name, t] of [['doc', doc], ['outline', outline]]) {
  await page.goto(`${base}/wiki/${encodeURIComponent(t)}`, { waitUntil: 'networkidle' })
  await page.locator('iframe').first().waitFor({ timeout: 15000 })
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  check(`${name} at 390px has no sideways overflow`, over === 0, `${over}px`)
  await page.screenshot({ path: join(out, `wiki-embeds-${name}-390.png`), fullPage: true })
}

await browser.close()
console.log(failed ? `FAIL (${failed})` : 'PASS')
process.exit(failed ? 1 : 0)
