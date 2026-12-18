// Pictures in a wiki outline stay on screen while you type (HUD-465).
// Run through scripts/screenshot.sh, which builds and serves the app signed in:
//
//   SHOT_DRIVER=wiki_images_e2e.mjs scripts/screenshot.sh --signed-in [out-dir]
//
// Builds an outline page with three pasted pictures between two lines of text,
// then clicks the first line and presses Enter twice, typing in between. No
// picture may leave the DOM and none may be fetched again. Exits non-zero if
// one does.
import { createRequire } from 'node:module'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { deflateSync } from 'node:zlib'

const toolDir = process.env.AUTOME_SHOTS_DIR || `${process.env.HOME}/.local/share/autome-shots`
const { chromium } = createRequire(join(toolDir, 'package.json'))('playwright')
const [base, out] = process.argv.slice(2)
const cookie = process.env.SHOT_COOKIE
mkdirSync(out, { recursive: true })

// A solid-color PNG. The color makes each one's content hash, and so its URL, distinct.
function png(r, g, b, w = 240, h = 120) {
  const table = Array.from({ length: 256 }, (_, n) => {
    let c = n
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
    return c >>> 0
  })
  const crc = (buf) => {
    let c = 0xffffffff
    for (const x of buf) c = table[(c ^ x) & 255] ^ (c >>> 8)
    return (c ^ 0xffffffff) >>> 0
  }
  const chunk = (type, data) => {
    const body = Buffer.concat([Buffer.from(type), data])
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length)
    const sum = Buffer.alloc(4); sum.writeUInt32BE(crc(body))
    return Buffer.concat([len, body, sum])
  }
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 2
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(w * 3).map((_, i) => [r, g, b][i % 3])])
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk('IHDR', ihdr),
    chunk('IDAT', deflateSync(Buffer.concat(Array(h).fill(row)))),
    chunk('IEND', Buffer.alloc(0)),
  ])
}

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1280, height: 1400 }, colorScheme: 'light' })
await ctx.addCookies([{ name: 'fulldna_session', value: cookie, url: base, httpOnly: true }])
const page = await ctx.newPage()

const title = `Pictures ${Date.now()}`
const api = `${base}/api/wiki`
const ok = async (r) => { if (!r.ok()) throw new Error(`${r.url()} -> ${r.status()} ${await r.text()}`); return r.json() }
const post = (url, data) => ctx.request.post(url, { data, headers: { Origin: base } })
const pagePath = `${api}/page/${encodeURIComponent(title)}`
const addBlock = async (position, content) =>
  ok(await post(`${pagePath}/blocks`, { position, content, parent_block_id: null }))

const urls = []
for (const [i, rgb] of [[220, 60, 60], [60, 180, 80], [60, 90, 220]].entries()) {
  const r = await ok(await ctx.request.post(`${api}/images`, {
    headers: { Origin: base },
    multipart: { file: { name: `p${i}.png`, mimeType: 'image/png', buffer: png(...rgb) } },
  }))
  urls.push(r.url)
}
await ok(await ctx.request.put(pagePath, { data: { content: '' }, headers: { Origin: base } }))
await ok(await post(`${pagePath}/mode`, { mode: 'outline' }))
await addBlock(0, 'first line')
for (const [i, u] of urls.entries()) await addBlock(i + 1, `![](${u})`)
await addBlock(4, 'last line')

await page.goto(`${base}/wiki/${encodeURIComponent(title)}`, { waitUntil: 'networkidle' })
await page.locator('.prose-body img').nth(2).waitFor({ timeout: 15000 })
const before = await page.locator('.prose-body img').count()
console.log(`  pictures on screen: ${before}`)

// Count every picture that leaves the DOM from here on, and every refetch.
await page.evaluate(() => {
  window.__removed = 0
  new MutationObserver((ms) => {
    for (const m of ms) for (const n of m.removedNodes) {
      if (n.nodeType !== 1) continue
      window.__removed += n.matches('img') ? 1 : n.querySelectorAll('img').length
    }
  }).observe(document.body, { childList: true, subtree: true })
})
let refetched = 0
page.on('request', (q) => { if (q.url().includes('/wiki-images/')) refetched++ })

await page.getByText('first line', { exact: true }).click()
await page.locator('textarea').first().waitFor()
await page.waitForTimeout(400)
await page.keyboard.press('End')
await page.keyboard.press('Enter')
await page.waitForTimeout(800)
await page.keyboard.type('typed on the new line', { delay: 15 })
await page.keyboard.press('Enter')
await page.waitForTimeout(1500)

const removed = await page.evaluate(() => window.__removed)
const after = await page.locator('.prose-body img').count()
await page.screenshot({ path: join(out, 'wiki-images-after-enter.png'), fullPage: true })
await browser.close()

console.log(`  pictures on screen after: ${after}`)
console.log(`  pictures removed from the DOM: ${removed}`)
console.log(`  pictures fetched again: ${refetched}`)
const pass = before === 3 && after === 3 && removed === 0 && refetched === 0
console.log(pass ? 'PASS' : 'FAIL')
process.exit(pass ? 0 : 1)
